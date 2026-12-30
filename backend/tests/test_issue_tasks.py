from chengtai import code_tasks
from chengtai.inbox import Incoming, ingest
from test_projects import ProjectCase


class IssueTaskTest(ProjectCase):
    def receive_event(self, key, body, *, direction="in", chat="acme/repo#12"):
        event = Incoming(source="github", account_id="tester", chat_id=chat, external_id=key, sender="reporter",
                         chat_name="订单校验", content=body, direction=direction,
                         reply_to=None if key.startswith("issue:") else "issue:123")
        return ingest(self.path, event, batch=True, threaded=True)

    def test_issue_project_thread_and_status_are_independent_of_body_links(self):
        project = self.add("demo", ("origin", "git@github.com:acme/repo.git"))
        self.add("other", ("origin", "https://github.com/acme/other.git"))
        issue = self.receive_event("issue:123", "复现时参考 https://github.com/acme/other")
        self.receive_event("comment:321", "复现步骤")
        self.receive_event("closed:123:1", "已关闭", direction="system")
        self.receive_event("issue:124", "另一个问题", chat="acme/repo#13")
        url = self.convert(issue, "task")
        item = self.client.get(url).json()
        self.assertEqual(len(item["messages"]), 3)
        self.assertEqual(item["project"]["current"]["id"], project["id"])
        self.assertEqual(code_tasks.suggested_branch(self.path, {"id": "run", "item_id": item["id"]}), "fix/issue-12")
        self.assertEqual(item["issue"], {"key": "acme/repo#12", "message_id": issue["id"], "title": "订单校验", "closed": True})
        self.assertNotEqual(item["status"], "done")
        self.receive_event("reopened:123:1", "重新打开", direction="system")
        self.receive_event("comment:456", "仍可复现，请再检查")
        self.assertTrue(self.receive_event("comment:456", "仍可复现，请再检查")["replayed"])
        current = self.client.get(url).json()
        self.assertFalse(current["issue"]["closed"])
        self.assertEqual(len(current["messages"]), 5)
        self.assertEqual(current["status"], item["status"])
