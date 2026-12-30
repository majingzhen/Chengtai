from uuid import uuid4

from chengtai import attachments
from chengtai.inbox import Incoming, ingest
from test_agent_codex import AgentCase, DELIVERABLES, FILE_ACCEPTANCE
from test_briefs import create_task
from test_executor import ModelCase, answer
from test_runs import prepare


class InputTest(AgentCase):
    def mail(self, content=b"first"):
        receipt = ingest(self.path, Incoming(source="mail", account_id="me", chat_id=str(uuid4()),
                         external_id=str(uuid4()), sender="测试", content="清单已发",
                         attachments=[{"filename": "清单.csv", "data": content}]), batch=True)
        message = "/api/messages/" + receipt["id"]
        version = self.client.get(message).json()["version"]
        self.client.post(message + "/classify", json={"version": version, "category": "action", "as_task": True}).raise_for_status()
        row = self.client.get(message).json()
        return "/api/items/" + row["item"]["id"], {"kind": "attachment", "id": row["attachments"][0]["id"]}

    def upload(self, url, data=b"second"):
        return self.client.post(url + "/inputs", params={"filename": "清单.csv"}, content=data,
                                headers={"Content-Type": "application/octet-stream"})

    def save(self, url, inputs, **fields):
        return self.client.put(url + "/brief", json={
            "version": self.client.get(url).json()["version"], "goal": "核对清单", "inputs": inputs,
            "deliverables": DELIVERABLES, "acceptance": FILE_ACCEPTANCE, "permissions": ["agent.codex"], **fields,
        })

    def test_uploaded_and_message_files_are_scoped_and_copied_without_overwriting(self):
        url, ref = self.mail()
        uploaded = self.upload(url)
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        other = create_task(self.client)
        self.assertEqual(self.save(other, [ref]).json()["code"], "invalid_brief")
        self.assertEqual(self.save(other, [uploaded.json()]).json()["code"], "input_unavailable")
        self.assertEqual(self.save(url, [ref], permissions=["model"]).json()["code"], "permission_unavailable")
        self.save(url, [ref, uploaded.json()]).raise_for_status()
        self.scenario(self.valid_last())
        run = self.wait_run(self.start(url))
        self.assertEqual(run["state"], "succeeded")
        root = self.folder / "runs" / run["id"] / "inputs" / "files"
        self.assertEqual((root / "清单.csv").read_bytes(), b"first")
        self.assertEqual((root / "清单-2.csv").read_bytes(), b"second")

    def test_changed_upload_and_sensitive_attachment_are_refused_before_launch(self):
        url, ref = self.mail("机密内容".encode("utf-16"))
        other = create_task(self.client)
        upload = self.upload(other).json()
        self.save(other, [upload]).raise_for_status()
        attachments.input_path(self.path, other.split("/")[-1], upload["sha256"]).write_bytes(b"changed")
        self.assertEqual(self.wait_run(self.start(other))["error_code"], "input_unavailable")
        self.save(url, [ref]).raise_for_status()
        self.client.put("/api/settings", json={"version": 1, "sensitive_keywords": ["机密"]}).raise_for_status()
        self.assertEqual(self.upload(url, "机密".encode()).json()["code"], "protected")
        self.assertEqual(self.upload(url, "机密".encode("utf-16")).json()["code"], "protected")
        self.assertEqual(self.wait_run(self.start(url))["error_code"], "protected")
        self.assertEqual(self.calls(), [])

    def test_output_budget_uses_unicode_characters_and_bytes_separately(self):
        self.scenario(self.valid_last(text="完成", file_content="表"))
        for limit, expected in [(3, "succeeded"), (2, "failed")]:
            url, _ = self.make_task(constraints={"max_output_chars": 2, "max_file_bytes": limit})
            run = self.wait_run(self.start(url))
            self.assertEqual(run["state"], expected)
            self.assertEqual((run["usage"]["output_chars"], run["usage"]["file_bytes"]), (2, 3))
            if limit == 2:
                self.assertEqual((run["error_code"], run["artifacts"]), ("budget_exceeded", []))


class ModelBudgetTest(ModelCase):
    def test_steps_tokens_and_text_limits_apply_to_direct_model_and_retry(self):
        self.configure(False)
        for budget, response in [({"max_output_chars": 2}, answer(False)), ({"max_tokens": 27}, answer(False)),
                                 ({"max_steps": 1}, answer(False, ""))]:
            with self.subTest(budget=budget):
                url = prepare(self.client, constraints=budget)
                result = self.run_task(url, response)
                self.assertEqual((result["state"], result["error_code"]), ("failed", "budget_exceeded"))
                self.assertEqual((result["usage"]["steps"], result["artifacts"]), (1, []))
        url = prepare(self.client, constraints={"max_tokens": 28, "max_steps": 1, "max_output_chars": 2})
        self.assertEqual(self.run_task(url, answer(False, "通过"))["state"], "succeeded")
