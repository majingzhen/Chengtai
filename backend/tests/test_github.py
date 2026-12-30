import json
import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from chengtai.app import create_app
from chengtai.db import connect
from chengtai.plugins.github import client, create, probe
from run_helpers import panel, wait_for


URL = "/api/settings/sources"
CONFIG = dict(username="Reader", repos="Org/Repo", scope="all", days=7, interval=5)
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def stamp(hours=0):
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def response(data=None, status=200, **headers):
    reply = Mock(status=status)
    reply.getheader.side_effect = headers.get
    reply.read.return_value = json.dumps(data).encode()
    return reply


def account():
    return response({"login": "READER"})


def issue(number=7, **changes):
    row = dict(id=100 + number, number=number, title="导出出错", body="导出时出现空白页",
               state="open", created_at=stamp(8), updated_at=stamp(6), labels=[{"name": "bug"}],
               user={"id": 19, "login": "writer"})
    return {**row, **changes}


def comment(number=7, **changes):
    row = dict(id=200 + number, issue_url=f"https://api.github.com/repos/Org/Repo/issues/{number}",
               body="补充说明", created_at=stamp(5), updated_at=stamp(5), user={"id": 23, "login": "Reader"})
    return {**row, **changes}


class Progress:
    data = "{}"

    def get(self):
        return json.loads(self.data)

    def put(self, value):
        self.data = json.dumps(value)


class GitHubTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.http = self.enterContext(patch.object(client.http.client, "HTTPSConnection"))
        self.connection = self.http.return_value
        self.replies = []
        self.connection.getresponse.side_effect = lambda: self.replies.pop(0)
        self.secret = uuid4().hex
        self.progress = Progress()
        self.channel = create(CONFIG, self.secret, self.progress)
        self.received = []

    def emit(self, message):
        self.received.append(message)
        return {"id": str(len(self.received))}

    def requests(self):
        return self.connection.request.call_args_list

    def test_probe_verifies_identity_and_all_repositories_with_read_only_requests(self):
        config = dict(CONFIG, repos=" Org/Repo,ORG/REPO\r\nx/y.z ")
        self.replies.extend([account(), response([]), response([])])
        self.assertEqual(probe(config, self.secret), {"ok": True})
        self.assertEqual([call.args[1] for call in self.requests()], [
            "/user", "/repos/org/repo/issues?state=all&per_page=1", "/repos/x/y.z/issues?state=all&per_page=1"])
        self.replies.extend([response({"login": "other"}), account(), response([]), response(status=404)])
        for _ in range(2):
            self.assertEqual(probe(config, self.secret), {"code": "source_unauthorized"})
        self.assertFalse(self.replies)
        self.assertEqual(self.connection.close.call_count, 7)
        for call in self.http.call_args_list:
            self.assertEqual(call.args, ("api.github.com",))
            self.assertGreater(call.kwargs["timeout"], 0)
        for call in self.requests():
            self.assertEqual(call.args[0], "GET")
            self.assertNotIn(self.secret, call.args[1])
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer " + self.secret)

    def test_pagination_scope_and_pr_comments(self):
        channel = create(dict(CONFIG, scope="label", label="Bug"), self.secret, self.progress)
        more = '<https://other.invalid/page2>; rel="next"'
        self.replies.extend([
            account(), response([issue(), issue(8, pull_request={})], Link=more),
            response([issue(9, labels=[]), issue(10, updated_at=stamp(4))]),
            response([comment(), comment(8), comment(9)], Link=more),
            response([comment(11), comment(12, user={"type": "Bot", "login": "build"}),
                      comment(13, issue_url="https://other.invalid/repos/org/repo/issues/13")]),
            response(issue(11, pull_request={})), response(issue(12, updated_at=stamp(300))),
        ])
        channel.collect(self.emit, NOW)
        self.assertEqual([row["external_id"] for row in self.received],
                         ["issue:107", "issue:110", "comment:207", "issue:112", "comment:212"])
        self.assertTrue(self.received[-1]["bulk"])
        self.assertEqual(self.received[2]["direction"], "out")
        self.assertEqual(self.received[2]["reply_to"], "issue:107")
        self.assertEqual(self.received[0]["sender_id"], "19")
        self.assertIn("https://github.com/org/repo/issues/7", self.received[0]["content"])
        self.assertIn("标签：bug", self.received[0]["content"])
        paths = [urlsplit(call.args[1]) for call in self.requests()]
        self.assertTrue(all(not path.netloc for path in paths))
        self.assertEqual([path.path for path in paths[5:]], ["/repos/org/repo/issues/11", "/repos/org/repo/issues/12"])
        queries = [parse_qs(path.query) for path in paths[1:5]]
        self.assertEqual([query["page"] for query in queries], [["1"], ["2"], ["1"], ["2"]])
        self.assertEqual(queries[0]["since"], [stamp(168)])
        self.assertEqual(queries[0]["labels"], ["Bug"])
        self.assertNotIn("labels", queries[2])
        self.replies.extend([response([]), response([])])
        channel.collect(self.emit, NOW)
        since = parse_qs(urlsplit(self.requests()[-2].args[1]).query)["since"]
        self.assertEqual(since, [(NOW - timedelta(hours=4, seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")])

    def test_assigned_only_and_conditional_requests_on_restart(self):
        config = dict(CONFIG, scope="assigned")
        self.replies.extend([account(), response([issue(), issue(9, assignees=[{"login": "Reader"}])], ETag='"a"'),
                             response([comment()], ETag='"b"'), account(), response(status=304), response(status=304)])
        for _ in range(2):
            create(config, self.secret, self.progress).collect(self.emit, NOW)
        self.assertEqual([row["external_id"] for row in self.received], ["issue:109"])
        self.assertIn("assignee=reader", self.requests()[1].args[1])
        for index, tag in ((1, '"a"'), (2, '"b"')):
            self.assertEqual(self.requests()[index].args, self.requests()[index + 3].args)
            self.assertEqual(self.requests()[index + 3].kwargs["headers"]["If-None-Match"], tag)
        self.assertNotIn(self.secret, self.progress.data)
        self.assertNotIn(issue()["title"], str(self.progress.get()))

    def test_full_first_page_does_not_hide_a_later_page_behind_etag(self):
        full = [issue(number) for number in range(1, 51)]
        self.replies.extend([account(), response(full, ETag='"same"'), response([]),
                             response(full, ETag='"same"', Link='rel="next"'), response([issue(51)]), response([])])
        self.channel.collect(self.emit, NOW)
        self.channel.collect(self.emit, NOW)
        self.assertNotIn("If-None-Match", self.requests()[3].kwargs["headers"])
        self.assertEqual(self.received[-1]["external_id"], "issue:151")

    def test_lost_access_to_one_repository_does_not_stop_the_other(self):
        channel = create(dict(CONFIG, repos="org/removed, org/repo"), self.secret, self.progress)
        self.replies.extend([account(), response(status=404), response([issue()]), response([comment()])])
        with patch.object(channel.stopping, "wait", return_value=True) as wait:
            channel.start(self.emit)
            channel.thread.join(2)
        self.assertEqual(channel.health()["error_code"], "source_unauthorized")
        self.assertEqual([row["chat_id"] for row in self.received], ["org/repo#7", "org/repo#7"])
        wait.assert_called_once_with(300)

    def test_retry_does_not_skip_an_uncommitted_page_or_comment(self):
        self.replies.extend([account(), response([issue()], Link='rel="next"'), response(status=503),
                             response([issue()], ETag='"a"'), response([comment()]),
                             response(status=304), response([comment()]), response(issue())])
        with self.assertRaisesRegex(client.Failure, "source_unavailable"):
            self.channel.collect(self.emit, NOW)
        self.assertEqual(self.progress.get(), {})
        emit = Mock(side_effect=[{"id": "one", "replayed": True}, {"code": "storage_busy"}])
        with self.assertRaisesRegex(client.Failure, "source_failed"):
            self.channel.collect(emit, NOW)
        self.assertEqual(list(self.progress.get()["feeds"]), ["/repos/org/repo/issues"])
        self.channel.collect(self.emit, NOW)
        self.assertEqual(self.received[-1]["external_id"], "comment:207")

    def test_missing_parent_and_oversized_text_do_not_block_later_comments(self):
        self.replies.extend([account(), response([issue(body="长" * 22000)]),
                             response([comment(10), comment(11), comment()]), response(status=404), response(status=410)])
        self.channel.collect(self.emit, NOW)
        self.assertEqual([row["external_id"] for row in self.received], ["issue:107", "comment:207"])
        self.assertEqual(len(self.received[0]["content"]), 20000)
        self.assertTrue(self.received[0]["sensitive"])

    def test_stop_between_conflict_and_retry(self):
        self.replies.extend([account(), response([issue()])])

        def conflict(message):
            self.received.append(message)
            self.channel.stop()
            return {"code": "identity_conflict"}

        with self.assertRaisesRegex(client.Failure, "endpoint_disabled"):
            self.channel.collect(conflict, NOW)
        self.assertEqual(len(self.received), 1)
        self.assertFalse(self.progress.get())

    def test_progress_size_is_bounded_and_keeps_cursors_and_recent_closures(self):
        closed = {str(1000000000 + number): stamp(number) for number in range(2000)}
        self.progress.put({"feeds": {}, "closed": closed})
        self.replies.extend([account(), response([], ETag='"a"'), response([])])
        self.channel.collect(self.emit, NOW)
        saved = self.progress.get()
        self.assertLessEqual(len(self.progress.data.encode()), 65536)
        self.assertEqual(len(saved["feeds"]), 2)
        self.assertTrue("1000000000" in saved["closed"])
        self.assertFalse("1000001999" in saved["closed"])

    def test_limit_headers_backoff_recovery_and_authorization_failure(self):
        self.replies.extend([response(status=503), response(status=503), response(status=429, **{"Retry-After": "75"}),
                             account(), response([], **{"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1500"}),
                             response([]), response([]), response(status=401)])
        delays = []
        clock = self.enterContext(patch.object(client, "time", return_value=1000))

        def wait(delay):
            delays.append((delay, self.channel.health()["error_code"]))
            clock.return_value += delay
            return len(delays) > 5

        with patch.object(self.channel.stopping, "wait", side_effect=wait):
            self.channel.start(self.emit)
            self.channel.thread.join(2)
        self.assertFalse(self.channel.thread.is_alive())
        self.assertEqual(delays, [(60, "source_unavailable"), (120, "source_unavailable"),
                                  (75, "source_rate_limited"), (245, "source_rate_limited"), (300, None)])
        self.assertEqual(self.channel.health()["error_code"], "source_unauthorized")
        self.assertTrue(self.channel.health()["last_ok_at"])
        self.replies.extend([response({"message": "secondary rate limit"}, status=403), response(status=403)])
        self.assertEqual(probe(CONFIG, self.secret), {"code": "source_rate_limited"})
        self.assertEqual(probe(CONFIG, self.secret), {"code": "source_unauthorized"})
        self.connection.connect.side_effect = TimeoutError(self.secret)
        self.assertEqual(probe(CONFIG, self.secret), {"code": "source_unavailable"})

    def test_stop_interrupts_blocked_read_and_drops_late_records(self):
        reading, released = Event(), Event()

        def read(size):
            reading.set()
            released.wait(5)
            return json.dumps([issue()]).encode()

        blocked = response()
        blocked.read.side_effect = read
        self.connection.sock.shutdown.side_effect = lambda how: released.set()
        self.replies.extend([account(), blocked])
        self.channel.start(self.emit)
        try:
            self.assertTrue(reading.wait(2))
            self.channel.stop()
            self.assertTrue(released.is_set())
            self.assertFalse(self.channel.thread.is_alive())
            self.assertEqual(self.channel.health()["state"], "stopped")
            self.assertFalse(self.received)
            self.assertFalse(self.progress.get())
        finally:
            released.set()

    def test_registry_replays_edits_closes_and_reopens_without_model_calls(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        model = Mock()
        edited = issue(body="导出两次后出现空白页", updated_at=stamp(3))
        closed = dict(edited, state="closed", closed_at=stamp(3))
        revised = comment(body="更新说明", updated_at=stamp(2))
        for index, (root, reply) in enumerate(((issue(), comment()), (closed, revised), (closed, revised),
                                               (dict(edited, updated_at=stamp(1)), revised))):
            self.replies.extend([account(), response([root]), response([reply])])
            with panel(create_app(path, model)) as api:
                if index == 0:
                    body = dict(plugin="github", account_id="Reader", config=CONFIG, secret=self.secret)
                    for changes in (dict(repos="org/.."), dict(repos="https://other.invalid/repo"),
                                    dict(scope="label"), dict(scope="invalid"), dict(days=0)):
                        result = api.post(URL, json=dict(body, config={**CONFIG, **changes}))
                        self.assertEqual(result.json()["code"], "invalid_input")
                    source = api.post(URL, json=body)
                    self.assertEqual(source.status_code, 201)
                    source_id = source.json()["id"]
                channel = api.app.state.sources.channels[source_id]
                wait_for(lambda: channel.health()["last_ok_at"] or channel.health()["error_code"])
                self.assertIsNone(channel.health()["error_code"])
                self.assertNotIn(self.secret, api.get(URL).text)
                if index == 3:
                    result = api.put(URL + "/" + source_id, json={"enabled": False, "version": 1})
                    self.assertEqual(result.json()["state"], "stopped")
                    self.assertFalse(channel.thread.is_alive())
        with panel(create_app(path, model)) as api:
            self.assertFalse(api.app.state.sources.channels)
        self.assertEqual(len(self.requests()), 12)
        with connect(path) as db:
            rows = db.execute("SELECT * FROM messages ORDER BY rowid").fetchall()
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
        self.assertEqual(len(rows), 6)
        self.assertEqual({(row["source"], row["account_id"], row["chat_id"], row["chat_name"]) for row in rows},
                         {("github", "reader", "org/repo#7", issue()["title"])})
        self.assertIn(issue()["body"], rows[0]["content"])
        self.assertIn(edited["body"], rows[2]["content"])
        for index, original in ((2, "issue:107"), (4, "comment:207")):
            digest = sha256(rows[index]["content"].encode()).hexdigest()
            self.assertEqual(rows[index]["external_id"], original + ":edit:" + digest)
        self.assertEqual([row["reply_to"] for row in rows[1:]], ["issue:107"] * 5)
        self.assertEqual([row["external_id"] for row in rows if row["direction"] == "system"],
                         [f"closed:107:{stamp(3)}", f"reopened:107:{stamp(3)}"])
        model.suggest.assert_not_called()
