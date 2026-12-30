import os
from pathlib import Path
from urllib.parse import quote

from chengtai import effects
from chengtai.db import connect
from test_agent_codex import AgentCase, FILE_ACCEPTANCE, DELIVERABLES


class AgentDeliveryTest(AgentCase):
    def delivered(self):
        self.scenario(self.valid_last())
        url, _ = self.make_task()
        run = self.wait_run(self.start(url))
        self.assertEqual(run["state"], "succeeded", run)
        item = self.client.get(url).json()
        file_artifact = next(a for a in item["artifacts"] if a["kind"] == "file")
        return url, run, item, file_artifact

    def test_file_deliverable_preview_stays_inside_run_directory(self):
        url, run, item, artifact = self.delivered()
        base = f"/api/runs/{run['id']}/files/"
        ok = self.client.get(base + quote(artifact["path"]))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.text, "| 项 | 结论 |\n| 回滚 | 已确认 |\n")
        self.assertIn("inline", ok.headers.get("content-disposition", ""))
        self.assertGreater(len(ok.content), 0)
        run_dir = (self.path.parent / "runs" / run["id"]).resolve()
        outside_file = self.folder / "外部.txt"
        outside_file.write_text("目录外", encoding="utf-8")
        outside_dir = self.folder / "外部目录"
        outside_dir.mkdir()
        (outside_dir / "外部.txt").write_text("目录外", encoding="utf-8")
        try:
            os.symlink(outside_file, run_dir / "链接.txt")
            link_path = "链接.txt"
        except OSError:
            if os.name != "nt":
                raise
            import _winapi
            _winapi.CreateJunction(str(outside_dir), str(run_dir / "链接目录"))
            link_path = "链接目录/外部.txt"
        for bad in ["../brief.md", "../../agent.db", quote("../brief.md"), "..%2F..%2Fagent.db",
                    quote(link_path), "不存在.txt", "events"]:
            with self.subTest(bad=bad):
                response = self.client.get(base + bad)
                self.assertEqual((response.status_code, response.json().get("code")), (404, "not_found"))

    def test_file_deliverable_can_be_accepted_and_file_check_is_recorded(self):
        url, run, item, artifact = self.delivered()
        proposed = self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": item["id"],
            "params": {
                "action": "accept", "artifact_id": artifact["id"], "run_id": run["id"],
                "closed": True, "checklist": ["a"],
            },
        })
        self.assertEqual(proposed.status_code, 201, proposed.text)
        operation = proposed.json()
        confirmed = self.client.post(f"/api/operations/{operation['id']}/confirm")
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["status"], "done", confirmed.text)
        detail = self.client.get(url).json()
        self.assertEqual(detail["status"], "done")
        self.assertEqual((detail["final"]["id"], detail["final"]["kind"], detail["final"]["path"], detail["final"]["body"]),
                         (artifact["id"], "file", "核对表.md", None))
        checklist = detail["verdicts"][-1]["checklist"]
        file_check = next(entry for entry in checklist if entry["id"] == "c")
        self.assertEqual((file_check["passed"], file_check["reason"]), (True, "文件非空"))
        with connect(self.path) as db:
            db.execute("BEGIN")
            self.assertFalse(effects.missed(db, operation))
            db.execute("UPDATE artifacts SET sha256='tampered' WHERE id=?", (artifact["id"],))
            self.assertTrue(effects.missed(db, operation))

    def test_file_deliverable_cannot_be_edited_and_tampering_is_detected(self):
        url, run, item, artifact = self.delivered()
        edited = self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": item["id"],
            "params": {
                "action": "accept_with_edits", "artifact_id": artifact["id"], "run_id": run["id"],
                "closed": False, "checklist": ["a"], "body": "改过的内容",
            },
        })
        self.assertEqual((edited.status_code, edited.json()["code"]), (422, "invalid_input"))
        target = self.path.parent / "runs" / run["id"] / artifact["path"]
        target.write_text("被改动的内容", encoding="utf-8")
        tampered = self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": item["id"],
            "params": {
                "action": "accept", "artifact_id": artifact["id"], "run_id": run["id"],
                "closed": True, "checklist": ["a"],
            },
        })
        self.assertEqual((tampered.status_code, tampered.json()["code"]), (409, "artifact_changed"))
        self.assertEqual(self.client.get(url).json()["status"], "review")
