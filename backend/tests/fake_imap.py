import imaplib
from email.utils import parsedate_to_datetime
from threading import Event

from test_mail_parse import sample


class FakeConnection:
    def __init__(self):
        self.commands = []
        self.messages = {1: sample("plain"), 2: sample("reply")}
        self.received_dates = {}
        self.capabilities = ("IMAP4REV1", "ID")
        self.validity = 10
        self.block = False
        self.connecting = Event()
        self.allow_connection = Event()
        self.allow_connection.set()
        self.started = Event()
        self.disconnected = Event()
        self.sock = self
        self.seen = set()
        self.oversized = set()
        self.denied = False
        self.offline = False
        self.context = None
        self.timeout = None
        self.debug = 4
        self.logged_login = False

    def _log(self, line):
        self.logged_login = True

    def connect(self, host, port, *, ssl_context, timeout):
        self.commands.append(("CONNECT", host, port))
        self.connecting.set()
        if not self.allow_connection.wait(8):
            raise TimeoutError()
        self.context = ssl_context
        self.timeout = timeout
        if self.offline:
            raise TimeoutError()
        return self

    def login(self, account, password):
        self.commands.append(("LOGIN", account))
        if self.debug >= 4:
            self.logged_login = True
        else:
            self._log("LOGIN")
        if self.denied:
            raise imaplib.IMAP4.error("denied")
        return "OK", []

    def xatom(self, name, *args):
        self.commands.append((name, *args))
        return "OK", []

    def select(self, folder, readonly=False):
        self.commands.append(("EXAMINE" if readonly else "SELECT", folder))
        return "OK", [b"2"]

    def response(self, name):
        self.commands.append(("RESPONSE", name))
        if name == "UIDNEXT":
            return name, [str(max(self.messages, default=0) + 1).encode()]
        return name, [str(self.validity).encode()]

    def uid(self, command, *args):
        self.commands.append(("UID", command, *args))
        if command == "SEARCH":
            self.started.set()
            if self.block:
                self.disconnected.wait(10)
                raise OSError()
            _, criterion, value = args
            if criterion == "SINCE":
                since = parsedate_to_datetime(value.replace("-", " ") + " 00:00:00 +0000").date()
                matches = [uid for uid in self.messages if self.received_dates.get(uid, since) >= since]
            elif criterion == "UID":
                first = int(value.split(":")[0])
                matches = [uid for uid in self.messages if uid >= first]
            else:
                raise AssertionError(criterion)
            return "OK", [b" ".join(str(n).encode() for n in matches)]
        if command != "FETCH":
            raise AssertionError(command)
        uid, fields = int(args[0]), args[1]
        raw = self.messages[uid]
        if "RFC822.SIZE" in fields:
            size = 11000000 if uid in self.oversized else len(raw)
            info = f'1 (UID {uid} RFC822.SIZE {size} INTERNALDATE "18-Dec-2026 11:10:00 +0800")'
            return "OK", [info.encode()]
        if "PEEK" not in fields:
            self.seen.add(uid)
        return "OK", [(b"1 (BODY[]", raw), b")"]

    def logout(self):
        self.commands.append(("LOGOUT",))
        self.disconnected.set()

    def shutdown(self, how=None):
        self.commands.append(("SHUTDOWN",))
        self.disconnected.set()

    def close(self):
        self.commands.append(("CLOSE_SOCKET",))
