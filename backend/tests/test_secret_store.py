import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import fake_plugin
from chengtai import secret_store
from chengtai.app import create_app
from chengtai.db import MIGRATIONS, _migrate, connect, initialize
from chengtai.plugins import registry
from run_helpers import panel


URL = "/api/settings/sources"
PLAIN = "old-plain-secret-0123456789"


@skipUnless(os.name == "nt", "系统加密只在 Windows 可用")
class SecretStoreTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CHENGTAI_LOCAL_MODEL=""))
        self.enterContext(patch.object(registry, "ROOT", Path(__file__).parent))
        self.enterContext(patch.object(registry, "PACKAGE", ""))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        fake_plugin.instances.clear()

    def open(self):
        return panel(create_app(self.path), base_url="http://127.0.0.1")

    def add(self, client):
        response = client.post(URL, json={"plugin": "fake_plugin", "account_id": "A", "config": {"account": "A"},
                                          "secret": PLAIN})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_round_trip_and_legacy_values(self):
        sealed = secret_store.protect("授权码 abc")
        self.assertTrue(sealed.startswith(secret_store.PREFIX))
        self.assertNotIn("abc", sealed)
        self.assertEqual(secret_store.reveal(sealed), "授权码 abc")
        for value in (None, "", PLAIN):
            self.assertEqual(secret_store.reveal(value), value)
        for broken in ("dpapi:AAAA", "dpapi:不是编码"):
            with self.assertRaises(secret_store.SecretUnreadable):
                secret_store.reveal(broken)

    def test_startup_encrypts_plaintext_and_leaves_no_trace(self):
        with connect(self.path) as db:
            _migrate(db, self.path, sorted(MIGRATIONS.glob("*.sql"))[:11])
            db.execute("""INSERT INTO sources (id,plugin,account_id,config,secret,enabled,generation,created_at)
                          VALUES ('s','fake_plugin','A','{"account":"A","period":90}',?,0,1,'2026-12-25')""", (PLAIN,))
            db.execute("""INSERT INTO model_endpoints (id,name,base_url,model,api_key,external)
                          VALUES ('m','本机','http://127.0.0.1:1/v1','x',?,0)""", (PLAIN,))
        initialize(self.path)
        with connect(self.path) as db:
            values = [db.execute("SELECT secret FROM sources").fetchone()[0],
                      db.execute("SELECT api_key FROM model_endpoints").fetchone()[0]]
        self.assertEqual([secret_store.reveal(value) for value in values], [PLAIN, PLAIN])
        # 迁移副本、主库和日志文件里都不应再出现明文。
        files = [file for file in self.path.parent.iterdir() if file.is_file()]
        self.assertTrue(any("_v11_" in file.name for file in files))
        for file in files:
            self.assertNotIn(PLAIN.encode(), file.read_bytes(), file.name)

    def test_unreadable_secret_can_be_disabled_and_replaced(self):
        with self.open() as client:
            source = self.add(client)
        with connect(self.path) as db:
            db.execute("UPDATE sources SET secret='dpapi:AAAA'")
        with self.open() as client:
            row, = client.get(URL).json()["sources"]
            self.assertEqual(row["failure"]["code"], "source_unauthorized")
            self.assertEqual(client.post(URL + "/test", json={"id": source["id"]}).json()["code"], "source_unauthorized")
            url = URL + "/" + source["id"]
            stopped = client.put(url, json={"version": row["version"], "enabled": False})
            self.assertEqual((stopped.status_code, stopped.json()["state"]), (200, "stopped"))
            blocked = client.put(url, json={"version": stopped.json()["version"], "enabled": True})
            self.assertEqual(blocked.json()["code"], "source_unauthorized")
            fixed = client.put(url, json={"version": stopped.json()["version"], "enabled": True, "secret": "new-secret"})
            self.assertEqual((fixed.status_code, fixed.json()["state"]), (200, "running"), fixed.text)
