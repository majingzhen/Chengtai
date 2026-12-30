from concurrent.futures import ThreadPoolExecutor

from chengtai.db import connect, initialize
from test_agent_codex import AgentCase, DELIVERABLES, FILE_ACCEPTANCE


class BatchReviewTest(AgentCase):
    def setUp(self):
        super().setUp()
        scenario = self.valid_last()
        scenario["files"]["结论.txt"] = "还需要确认"
        scenario["last"]["artifacts"].append({"name": "结论", "path": "结论.txt"})
        self.scenario(scenario)
        self.url, _ = self.make_task(
            deliverables=[*DELIVERABLES, {"kind": "text", "name": "结论"}],
            acceptance=[*FILE_ACCEPTANCE, {"id": "d", "text": "包含时间", "type": "auto",
                                          "target": "结论", "check": "contains", "value": "周五"}],
        )
        run = self.wait_run(self.start(self.url))
        self.assertEqual(run["state"], "succeeded", run)
        self.card, = self.client.get("/api/review").json()["items"]
        self.entries = [{"artifact_id": entry["id"], "version": entry["version"], "sha256": entry["sha256"]}
                        for entry in self.card["artifacts"]]
        self.file = self.path.parent / "runs" / run["id"] / "核对表.md"

    def propose(self, **params):
        return self.client.post("/api/operations", json={
            "kind": "verdict.decide", "target_kind": "item", "target_id": self.card["id"],
            "params": {"action": "accept", "run_id": self.card["run"]["id"], "closed": True,
                       "artifact_id": self.entries[0]["artifact_id"], "checklist": ["a", "d"], **params},
        })

    def confirm_url(self, **params):
        response = self.propose(**params)
        self.assertEqual(response.status_code, 201, response.text)
        return f"/api/operations/{response.json()['id']}/confirm"

    def test_edits_to_multiple_texts_are_checked_and_saved_together_with_the_selected_file(self):
        reply, table, conclusion = self.entries
        params = {"action": "accept_with_edits", "artifact_id": table["artifact_id"],
                  "artifacts": self.entries, "checklist": ["a"]}
        reply["body"] = "请核对回复。"
        self.assertEqual(self.propose(**params).status_code, 422)
        conclusion["body"] = "周五确认。"
        url = self.confirm_url(**params)
        proposal = self.client.get(url.removesuffix("/confirm")).json()
        self.assertEqual(proposal["preview"]["artifacts"], [
            {"name": "回复", "version": 1, "edited": True}, {"name": "核对表.md", "version": 1, "edited": False},
            {"name": "结论", "version": 1, "edited": True},
        ])
        with ThreadPoolExecutor(2) as pool:
            results = [r.json() for r in pool.map(self.client.post, [url, url])]
        self.assertCountEqual([r["duplicate"] for r in results], [False, True])
        self.assertEqual(results[0]["receipt"], results[1]["receipt"])
        initialize(self.path)
        self.assertEqual(self.client.post(url).json()["receipt"], results[0]["receipt"])
        item = self.client.get(self.url).json()
        self.assertEqual(item["status"], "done")
        self.assertEqual(item["final"]["id"], table["artifact_id"])
        self.assertEqual(len(item["artifacts"]), 5)
        self.assertEqual([(a["name"], a["body"], a["version"]) for a in item["finals"]], [
            ("回复", reply["body"], 2), ("核对表.md", None, 1), ("结论", conclusion["body"], 2),
        ])
        verdict, = item["verdicts"]
        self.assertEqual(verdict["artifact_ids"], [a["id"] for a in item["finals"]])
        self.assertEqual(verdict["artifact_ids"], results[0]["receipt"]["artifact_ids"])
        self.assertTrue(all(c["passed"] for c in verdict["checklist"] if "passed" in c))

    def test_legacy_request_also_checks_unselected_files_and_preserves_all_final_versions(self):
        params = {"action": "accept_with_edits", "body": "我已核对。"}
        url = self.confirm_url(**params)
        original = self.file.read_bytes()
        self.file.write_bytes(b"changed")
        self.assertEqual(self.propose(**params).json()["code"], "artifact_changed")
        self.assertEqual(self.client.post(url).json()["code"], "artifact_changed")
        self.assertEqual(self.client.get(self.url).json()["finals"], [])
        self.file.write_bytes(original)
        self.assertEqual(self.client.post(url).json()["status"], "done")
        item = self.client.get(self.url).json()
        self.assertEqual(item["final"]["body"], params["body"])
        self.assertEqual([a["version"] for a in item["finals"]], [2, 1, 1])

    def test_manifest_requires_every_id_version_and_digest_and_only_text_edits(self):
        reply, table, conclusion = self.entries
        for entries in [[], [reply, conclusion], [reply, reply, conclusion], [reply, table, {**conclusion, "version": 2}],
                        [reply, {**table, "sha256": "stale"}, conclusion]]:
            self.assertEqual(self.propose(artifacts=entries).json()["code"], "artifact_changed")
        for entry, body in [(reply, " "), (table, "编辑文件"), (conclusion, "薪酬明细")]:
            entry["body"] = body
            response = self.propose(artifacts=self.entries, action="accept_with_edits")
            self.assertEqual(response.json()["code"], "protected" if entry is conclusion else "invalid_input")
            del entry["body"]
        self.assertEqual(self.client.get(self.url).json()["verdicts"], [])

    def test_effect_check_rolls_back_all_edits_when_an_unselected_draft_is_corrupted(self):
        self.entries[-1]["body"] = "周五核对。"
        url = self.confirm_url(artifacts=self.entries, action="accept_with_edits")
        with connect(self.path) as db:
            db.execute("""CREATE TRIGGER corrupt AFTER INSERT ON verdicts BEGIN
                          UPDATE artifacts SET body='有变' WHERE name='结论' AND author='user'; END""")
        self.assertEqual(self.client.post(url).json()["receipt"]["code"], "effect_missed")
        item = self.client.get(self.url).json()
        self.assertEqual((item["status"], len(item["artifacts"]), item["verdicts"]), ("review", 3, []))
        with connect(self.path) as db:
            db.execute("DROP TRIGGER corrupt")
        self.assertEqual(self.client.post(url).json()["status"], "done")
        self.assertEqual(len(self.client.get(self.url).json()["finals"]), 3)

    def test_old_proposal_with_only_one_pin_requires_a_new_review_but_old_final_stays_single(self):
        url = self.confirm_url()
        with connect(self.path) as db:
            db.execute("UPDATE operations SET pins=json_remove(pins, '$.artifacts', '$.checklist')")
        self.assertEqual(self.client.post(url).json()["code"], "artifact_changed")
        self.assertEqual(self.client.post(self.confirm_url()).json()["status"], "done")
        with connect(self.path) as db:
            db.execute("UPDATE operations SET receipt=json_remove(receipt, '$.artifact_ids') WHERE status='done'")
        item = self.client.get(self.url).json()
        self.assertEqual(item["finals"], [item["final"]])

    def test_rejection_records_the_whole_run_without_creating_finals(self):
        url = self.confirm_url(action="reject", reason="请给出结论", closed=False, checklist=[], artifacts=self.entries)
        self.assertEqual(self.client.post(url).json()["status"], "done")
        item = self.client.get(self.url).json()
        self.assertEqual((item["status"], item["final"], item["finals"]), ("rejected", None, []))
        self.assertEqual(item["verdicts"][0]["artifact_ids"], [a["artifact_id"] for a in self.entries])
