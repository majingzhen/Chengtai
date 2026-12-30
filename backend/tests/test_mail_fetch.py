import ast
import os
import ssl
import time
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from chengtai.app import create_app
from chengtai.db import connect
from chengtai.plugins.mail import create, fetch, probe
from fake_imap import FakeConnection
from test_mail_parse import ADDRESS, sample
from run_helpers import panel


CONFIG = dict(host="store.sample.invalid", port=993, address=ADDRESS, folder="INBOX", poll_seconds=120, lookback_days=7)
URL = "/api/settings/sources"


class Progress:
    def __init__(self):
        self.changes = []

    def get(self):
        return self.changes[-1] if self.changes else {}

    def put(self, value):
        self.changes.append(value)


class FetchTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.secret = uuid4().hex
        self.progress = Progress()
        self.fake = FakeConnection()
        self.enterContext(patch.object(fetch.imaplib, "IMAP4_SSL", self.fake.connect))
        self.channel = create(CONFIG.copy(), self.secret, self.progress)
        self.received = []

    def emit(self, message):
        self.received.append(message)
        return {"id": "test", "replayed": False}

    def test_only_encrypted_read_only_commands_and_restart(self):
        self.assertEqual(probe(CONFIG, self.secret), {"ok": True})
        self.assertFalse(self.fake.logged_login)
        self.assertFalse(any(cmd[0] == "UID" for cmd in self.fake.commands))
        self.channel.collect(self.emit, date(2026, 12, 21))
        self.assertEqual(len(self.received), 2)
        self.assertEqual(self.progress.get(), {"uidvalidity": 10, "last_uid": 2})
        self.assertIn(("UID", "SEARCH", None, "SINCE", "14-Dec-2026"), self.fake.commands)
        self.assertTrue(self.fake.context.check_hostname)
        self.assertEqual(self.fake.context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(self.fake.timeout, 30)
        restarted = create(CONFIG.copy(), self.secret, self.progress)
        restarted.collect(self.emit)
        self.assertEqual(len(self.received), 2)
        self.assertIn(("UID", "SEARCH", None, "UID", "3:*"), self.fake.commands)
        self.fake.validity = 11
        self.fake.oversized.add(2)
        restarted.collect(self.emit)
        self.assertEqual(len(self.received), 4)
        self.assertIn("邮件过大，仅收录主题", self.received[-1]["content"])
        self.assertEqual(self.fake.commands[-2][-1], "(BODY.PEEK[HEADER])")
        self.assertTrue(any(cmd[-1] == "(BODY.PEEK[])" for cmd in self.fake.commands))
        self.assertIn(("EXAMINE", "INBOX"), self.fake.commands)
        self.assertEqual(sum(cmd[0] == "ID" for cmd in self.fake.commands), 4)
        for cmd in self.fake.commands:
            self.assertIn(cmd[0], {"CONNECT", "LOGIN", "ID", "EXAMINE", "RESPONSE", "UID", "LOGOUT"})
            if cmd[0] == "UID":
                self.assertIn(cmd[1], ("SEARCH", "FETCH"))
                if cmd[1] == "FETCH":
                    self.assertIn(cmd[-1], ("(RFC822.SIZE INTERNALDATE)", "(BODY.PEEK[])", "(BODY.PEEK[HEADER])"))
        self.assertFalse(self.fake.seen)

    def test_progress_follows_commit_busy_conflict_and_limit(self):
        self.fake.capabilities = ()
        self.fake.messages = {n: sample("plain") for n in range(1, 204)}
        calls = []

        def emit(message):
            calls.append(len(self.progress.changes))
            return [{"id": "1", "replayed": True}, {"code": "identity_conflict"}, {"code": "storage_busy"}][len(calls)-1]

        self.channel.collect(emit)
        self.assertEqual(calls, [0, 1, 2])
        self.assertEqual(self.progress.get()["last_uid"], 2)
        self.assertEqual(self.channel.conflicts, 1)
        self.channel.collect(self.emit)
        self.assertEqual(len(self.received), 200)
        self.assertEqual(self.progress.get()["last_uid"], 202)
        self.assertFalse(any(cmd[0] == "ID" for cmd in self.fake.commands))

    def test_initial_search_excludes_older_messages_and_resumes_at_new_uid(self):
        self.fake.received_dates = {1: date(2026, 12, 13), 2: date(2026, 12, 14)}
        self.channel.collect(self.emit, date(2026, 12, 21))
        self.assertEqual(len(self.received), 1)
        self.assertEqual(self.progress.get()["last_uid"], 2)
        self.fake.messages[3] = sample("html")
        self.channel.collect(self.emit)
        self.assertEqual(len(self.received), 2)
        self.assertEqual(self.progress.get()["last_uid"], 3)

    def test_auth_terminates_and_network_retries_recover(self):
        with patch.object(self.fake, "login", side_effect=RuntimeError(self.secret)):
            with self.assertRaises(Exception) as error:
                self.channel.collect(self.emit)
            self.assertFalse(self.secret in str(error.exception))
        self.fake.denied = True
        result = probe(CONFIG, self.secret)
        self.assertFalse(self.secret in str(result))
        self.assertEqual(result["code"], "source_unauthorized")
        self.channel.start(self.emit)
        self.channel.thread.join(2)
        self.assertFalse(self.channel.thread.is_alive())
        self.assertEqual(self.channel.health()["error_code"], "source_unauthorized")
        self.fake.denied = False
        self.fake.offline = True
        attempts = []

        def wait(delay):
            attempts.append((delay, channel.health()["error_code"]))
            if len(attempts) == 7:
                self.fake.offline = False
            return len(attempts) == 8

        channel = create(CONFIG, self.secret, self.progress)
        with patch.object(channel.stopping, "wait", side_effect=wait):
            channel.start(self.emit)
            channel.thread.join(3)
        self.assertEqual(attempts[:-1], [(n, "source_unavailable") for n in (60, 120, 240, 480, 960, 1800, 1800)])
        self.assertEqual(attempts[-1], (120, None))
        self.assertTrue(channel.health()["last_ok_at"])

    def test_stop_interrupts_blocked_read(self):
        self.fake.block = True
        self.channel.start(self.emit)
        self.assertTrue(self.fake.started.wait(2))
        start = time.monotonic()
        self.channel.stop()
        self.assertLess(time.monotonic() - start, 5)
        self.assertTrue(self.fake.disconnected.is_set())
        self.assertFalse(self.channel.thread.is_alive())

    def test_stop_during_connection_setup_drops_late_socket_without_login(self):
        self.fake.allow_connection.clear()
        self.channel.start(self.emit)
        try:
            self.assertTrue(self.fake.connecting.wait(2))
            start = time.monotonic()
            self.channel.stop()
            self.assertLess(time.monotonic() - start, 5)
            self.assertFalse(self.channel.thread.is_alive())
        finally:
            self.fake.allow_connection.set()
            self.channel.thread.join(2)
        self.assertTrue(self.fake.disconnected.wait(2))
        self.assertFalse(any(cmd[0] == "LOGIN" for cmd in self.fake.commands))
        self.assertFalse(self.progress.changes)
        self.assertFalse(self.received)

    def test_stop_interrupts_handshake_before_login(self):
        def connecting(host, port, *, ssl_context, timeout):
            self.fake.connect(host, port, ssl_context=ssl_context, timeout=timeout)
            ssl_context.wrap_socket(self.fake, server_hostname=host)
            return self.fake

        def blocking_handshake():
            self.fake.started.set()
            self.fake.disconnected.wait(7)
            raise OSError()

        def wrap(context, sock, *, server_hostname, do_handshake_on_connect=True):
            if do_handshake_on_connect:
                blocking_handshake()
            return self.fake

        with (patch.object(fetch.imaplib, "IMAP4_SSL", connecting),
              patch.object(ssl.SSLContext, "wrap_socket", wrap),
              patch.object(self.fake, "do_handshake", blocking_handshake, create=True)):
            self.channel.start(self.emit)
            try:
                self.assertTrue(self.fake.started.wait(2))
                start = time.monotonic()
                self.channel.stop()
                self.assertLess(time.monotonic() - start, 5)
                self.assertFalse(self.channel.thread.is_alive())
                self.assertFalse(any(cmd[0] == "LOGIN" for cmd in self.fake.commands))
            finally:
                self.fake.disconnected.set()
                self.channel.thread.join(2)

    def test_registry_restart_and_rebuilt_folder_deduplicate_with_zero_calls(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        model = Mock()
        self.fake.messages = {1: sample("notification"), 2: sample("plain").replace(b"Schedule", "薪酬".encode())}
        body = dict(plugin="mail", account_id=ADDRESS.upper(), config={"host":CONFIG["host"], "address":ADDRESS.upper()},
                    secret=self.secret)
        for cycle in range(3):
            self.fake.disconnected.clear()
            if cycle == 2:
                self.fake.validity += 1
            with panel(create_app(path, model), base_url="http://127.0.0.1") as client:
                if not cycle:
                    for key in ("ssl", "verify"):
                        result = client.post(URL, json=dict(body, config={**body["config"], key:False}))
                        self.assertEqual(result.json()["code"], "invalid_input")
                    result = client.post(URL, json=body)
                    self.assertEqual(result.status_code, 201)
                    self.assertEqual(result.json()["config"], CONFIG)
                self.assertTrue(self.fake.disconnected.wait(3))
                self.assertFalse(self.secret in client.get(URL).text)
                with connect(path) as db:
                    rows = db.execute("SELECT source,account_id,bulk,sensitive FROM messages ORDER BY rowid")
                    self.assertEqual([tuple(row) for row in rows], [("mail", ADDRESS, 1, 0), ("mail", ADDRESS, 0, 1)])
        self.assertEqual(model.suggest.call_count, 0)

    def test_no_delivery_import(self):
        for file in Path(fetch.__file__).parent.glob("*.py"):
            modules = [node.module for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
                       if isinstance(node, ast.ImportFrom)]
            modules.extend(alias.name for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
                           if isinstance(node, ast.Import) for alias in node.names)
            self.assertNotIn("smtplib", modules)

    def test_empty_window_still_remembers_uid_validity(self):
        self.fake.messages.clear()
        self.channel.collect(self.emit)
        self.assertEqual(self.progress.get(), {"uidvalidity": 10, "last_uid": 0})
        self.channel.collect(self.emit)
        self.assertIn(("UID", "SEARCH", None, "UID", "1:*"), self.fake.commands)
