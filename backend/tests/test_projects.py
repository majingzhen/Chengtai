from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from chengtai import git_info, projects
from chengtai.inbox import Incoming, ingest
from run_helpers import git
from test_links import LinkCase


URL = "/api/settings/projects"


class RemoteTest(TestCase):
    def test_https_and_ssh_forms_are_the_same_repository_without_credentials(self):
        for url in ("https://github.com/Acme/Order.git", "https://github.com/acme/order/", "git@github.com:acme/order.git",
                    "ssh://git@github.com:22/acme/order.git", "https://user:token@github.com/acme/order"):
            self.assertEqual(git_info.normalize_remote(url), "github.com/acme/order", url)
        for url in ("D:/code/order", "D:\\code\\order", "../order", "/srv/order.git", "", "https://github.com/"):
            self.assertIsNone(git_info.normalize_remote(url), url)

    def test_links_and_names_match_whole_words_only(self):
        remote = "github.com/acme/order"
        for text in ("https://github.com/acme/order/issues/1", "看github.com/acme/order打不开", "github.com/acme/order.",
                     "https://www.github.com/acme/order.git", "git@github.com/acme/order.git"):
            self.assertTrue(projects._links(text, remote), text)
        for text in ("https://github.com/acme/order-api", "https://github.com/acme/order.js", "github.com/acme/orders",
                     "https://evil.example/github.com/acme/order", "https://notgithub.com/acme/order"):
            self.assertFalse(projects._links(text, remote), text)
        self.assertTrue(projects._named("请看api的问题", "API"))
        self.assertFalse(projects._named("rapid", "api"))


class ProjectCase(LinkCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(TemporaryDirectory(ignore_cleanup_errors=True))).resolve()

    def repo(self, name, *remotes):
        path = self.root / name
        path.mkdir(parents=True)
        git(path, "init", "-q", "-b", "main")
        for label, url in remotes:
            git(path, "remote", "add", label, url)
        return path

    def add(self, name, *remotes, **changes):
        response = self.client.post(URL, json={"path": str(self.repo(name, *remotes))})
        self.assertEqual(response.status_code, 201, response.text)
        return self.edit(response.json(), **changes) if changes else response.json()

    def edit(self, project, status=200, **changes):
        fields = {key: project[key] for key in ("version", "name", "aliases", "default_branch", "setup_command",
                                                "test_command", "enabled")}
        response = self.client.put(URL + "/" + project["id"], json={**fields, **changes})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def mail(self, content, sender="lin@acme.example", chat=None, **options):
        return ingest(self.path, Incoming(source="mail", account_id="me", chat_id=chat or str(uuid4()), sender="林岚",
                                          external_id=str(uuid4()), sender_id=sender, content=content, **options), batch=True)

    def detail(self, url):
        return self.client.get(url).json()["project"]

    def choose(self, url, project_id, **fields):
        return self.client.post(url + "/actions", json={
            "version": self.client.get(url).json()["version"], "action": "set_project", "project_id": project_id, **fields})


class RegisterTest(ProjectCase):
    def test_scan_then_register_reads_all_remotes_and_never_keeps_tokens(self):
        self.repo("order", ("origin", "https://me:secret-token@github.com/me/order.git"),
                  ("upstream", "git@github.com:acme/order.git"))
        (self.root / "notes").mkdir()
        found = self.client.post(URL + "/scan", json={"path": str(self.root)}).json()
        row, = found["repositories"]
        self.assertEqual((row["name"], row["remotes"], row["added"]),
                         ("order", ["github.com/me/order", "github.com/acme/order"], False))
        saved = self.client.post(URL, json={"path": row["path"]})
        self.assertNotIn("secret-token", saved.text)
        self.assertEqual((saved.json()["default_branch"], saved.json()["git"], saved.json()["available"]), ("main", True, True))
        self.assertTrue(self.client.post(URL + "/scan", json={"path": str(self.root)}).json()["repositories"][0]["added"])
        self.assertEqual(self.client.post(URL, json={"path": row["path"]}).json()["code"], "project_exists")
        plain = self.client.post(URL, json={"path": str(self.root / "notes")}).json()
        self.assertEqual((plain["git"], plain["remotes"]), (False, []))
        for bad in ("", "relative", str(self.root / "missing")):
            self.assertEqual(self.client.post(URL, json={"path": bad}).json()["code"], "project_path_invalid")

    def test_second_clone_needs_an_explicit_default_and_removal_hands_it_over(self):
        remote = ("origin", "https://github.com/acme/order.git")
        first, second = self.add("one", remote), self.add("two", remote)
        self.assertEqual([p["remotes"][0]["is_default"] for p in (first, second)], [True, False])
        url = self.convert(self.mail("请看 https://github.com/acme/order/issues/3"))
        self.assertEqual(self.detail(url)["current"]["id"], first["id"])
        self.edit(second, primary=True)
        self.assertEqual(self.detail(url)["current"]["id"], second["id"])
        self.client.delete(URL + "/" + second["id"]).raise_for_status()
        self.assertEqual(self.detail(url)["current"]["id"], first["id"])

    def test_missing_directory_disabled_and_in_use(self):
        project = self.add("order", aliases=["订单"])
        url = self.convert(self.mail("订单导出报错，请看"))
        self.choose(url, project["id"]).raise_for_status()
        self.assertEqual(self.client.delete(URL + "/" + project["id"]).json()["code"], "project_in_use")
        Path(project["path"]).rename(self.root / "moved")
        self.assertFalse(self.detail(url)["current"]["available"])
        stopped = self.edit(project, enabled=False)
        self.assertEqual(self.detail(url)["current"]["id"], project["id"])
        other = self.convert(self.mail("订单又报错了，请看"))
        self.assertEqual(self.detail(other)["candidates"], [])
        self.assertEqual(self.choose(other, project["id"]).json()["code"], "project_disabled")
        self.assertEqual(self.edit(project, 409)["code"], "stale_version")
        self.assertEqual(self.edit(stopped, 422, aliases=["单"])["code"], "project_alias_invalid")


class AttributionTest(ProjectCase):
    def test_name_only_recommends_then_remembered_sender_is_automatic(self):
        order = self.add("order", aliases=["订单"])
        self.add("billing", aliases=["发票"])
        url = self.convert(self.mail("订单导出报错，请看"))
        state = self.detail(url)
        self.assertIsNone(state["current"])
        self.assertEqual([(c["id"], c["basis"]) for c in state["candidates"]], [(order["id"], "命中名称：订单")])
        self.assertEqual([clue["kind"] for clue in state["remember"]], ["sender", "domain"])
        waiting = self.convert(self.mail("另一处页面打不开，请看"))
        self.assertEqual(self.client.get("/api/items", params={"project": "unassigned"}).json()["total"], 2)
        self.choose(url, order["id"], remember="sender").raise_for_status()
        # 记住发件人后，尚未确认的旧事项和之后的来信都自动归属。
        later = self.convert(self.mail("页面打不开，请看"))
        for item in (waiting, later):
            self.assertEqual((self.detail(item)["current"]["id"], self.detail(item)["origin"], self.detail(item)["basis"]),
                             (order["id"], "auto", "已记住发件人：林岚"))
        listed = self.client.get("/api/items", params={"project": order["id"]}).json()
        self.assertEqual((listed["total"], listed["items"][0]["project_name"]), (3, "order"))
        stranger = self.convert(self.mail("页面打不开，请看", sender="wang@acme.example"))
        self.assertIsNone(self.detail(stranger)["current"])
        binding, = self.client.get(URL).json()["projects"][1]["bindings"]
        self.client.delete(URL + "/bindings/" + binding["id"]).raise_for_status()
        self.assertIsNone(self.detail(later)["current"])
        self.assertEqual(self.detail(url)["origin"], "user")

    def test_summary_counts_open_items_only(self):
        self.assertEqual(self.client.get("/api/projects/summary").json(), {"projects": [], "unassigned": 0})
        order, empty = self.add("order", aliases=["订单"]), self.add("zeta")
        for content in ("请看一", "请看二"):
            url = self.convert(self.mail(content))
            self.choose(url, order["id"]).raise_for_status()
        self.client.post(url + "/actions", json={"version": self.client.get(url).json()["version"],
                                                 "action": "complete"}).raise_for_status()
        self.convert(self.mail("请看三", sender="new@other.example"))
        self.choose(self.convert(self.mail("请看四")), None).raise_for_status()
        self.assertEqual(self.client.get("/api/projects/summary").json(), {"projects": [
            {"id": order["id"], "name": "order", "open": 1, "review": 0, "overdue": 0},
            {"id": empty["id"], "name": "zeta", "open": 0, "review": 0, "overdue": 0}], "unassigned": 1})
        found = self.client.get("/api/items", params={"project": order["id"], "status": "open"}).json()
        self.assertEqual((found["total"], found["items"][0]["title"]), (1, "请看一"))
        mails = self.client.get("/api/messages", params={"project": order["id"]}).json()
        self.assertEqual((mails["total"], {row["summary"] for row in mails["items"]}), (2, {"请看一", "请看二"}))

    def test_several_matches_never_pick_one(self):
        first = self.add("one", ("origin", "https://github.com/acme/one"), aliases=["共享"])
        second = self.add("two", ("origin", "https://github.com/acme/two"), aliases=["共享"])
        for content in ("请看 github.com/acme/one 和 github.com/acme/two", "共享组件坏了，请看"):
            state = self.detail(self.convert(self.mail(content)))
            self.assertIsNone(state["current"])
            self.assertCountEqual([c["id"] for c in state["candidates"]], [first["id"], second["id"]])
        for project in (first, second):
            self.choose(self.convert(self.mail("请看")), project["id"], remember="domain").raise_for_status()
        state = self.detail(self.convert(self.mail("请看", sender="new@acme.example")))
        self.assertIsNone(state["current"])
        self.assertEqual(len(state["candidates"]), 2)

    def test_stronger_clue_wins_and_same_thread_follows_the_user(self):
        one = self.add("one", ("origin", "git@github.com:acme/one.git"))
        two = self.add("two", aliases=["订单"])
        url = self.convert(self.mail("订单 https://github.com/acme/one/issues/2 请看", chat="thread"))
        self.assertEqual(self.detail(url)["current"]["id"], one["id"])
        self.choose(url, two["id"]).raise_for_status()
        again = self.convert(self.mail("https://github.com/acme/one 请看", chat="thread"))
        self.assertEqual((self.detail(again)["current"]["id"], self.detail(again)["basis"]),
                         (two["id"], "同一会话已归到这个项目"))

    def test_user_choice_of_no_project_is_kept(self):
        self.add("order", ("origin", "https://github.com/acme/order"))
        url = self.convert(self.mail("https://github.com/acme/order 请看"))
        self.choose(url, None).raise_for_status()
        self.add("other")
        state = self.detail(url)
        self.assertEqual((state["current"], state["origin"], state["candidates"]), (None, "user", []))
        self.assertEqual(self.client.get("/api/items", params={"project": "unassigned"}).json()["total"], 0)
        self.assertEqual(self.choose(url, None, remember="sender").status_code, 422)
        self.assertEqual(self.choose(url, str(uuid4())).status_code, 404)

    def test_public_domain_cannot_be_remembered(self):
        project = self.add("order")
        url = self.convert(self.mail("请看", sender="someone@qq.com"))
        self.assertEqual([clue["kind"] for clue in self.detail(url)["remember"]], ["sender"])
        self.assertEqual(self.choose(url, project["id"], remember="domain").status_code, 422)
        self.assertEqual(self.client.get(URL).json()["projects"][0]["bindings"], [])

    def test_merging_two_projects_asks_the_user(self):
        one, two = self.add("one", aliases=["甲方"]), self.add("two")
        target = self.convert(self.mail("请看清单"))
        letter = self.mail("请看合同")
        other = self.convert(letter)
        self.choose(target, one["id"]).raise_for_status()
        self.choose(other, two["id"]).raise_for_status()
        self.assertEqual(self.link(target, letter, confirm_merge=True).status_code, 200)
        self.assertEqual((self.detail(target)["current"], self.detail(target)["origin"]), (None, "conflict"))
        self.choose(target, two["id"]).raise_for_status()
        self.assertEqual(self.detail(target)["current"]["id"], two["id"])

    def test_manual_paste_does_not_leak_between_messages_and_sensitive_uses_no_model(self):
        project = self.add("order", aliases=["订单"])
        first = self.convert(self.receive("请看清单", source="manual", chat_id="paste"))
        self.choose(first, project["id"]).raise_for_status()
        second = self.convert(self.receive("请看合同", source="manual", chat_id="paste", sender="王敏"))
        self.assertIsNone(self.detail(second)["current"])
        secret = self.convert(self.mail("订单薪酬资料，请看", sensitive=True))
        self.assertEqual(self.detail(secret)["candidates"][0]["id"], project["id"])
        row = next(r for r in self.client.get("/api/items").json()["items"] if r["id"] == secret.split("/")[-1])
        self.assertIsNone(row["project_name"])
        self.assertEqual(len(self.model.calls), 0)
