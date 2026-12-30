from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from chengtai.db import connect, initialize


class StorageTest(TestCase):
    def test_start_twice(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "local.db"
            initialize(path)
            initialize(path)
            with connect(path) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 13)
                self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_newer_database(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "newer.db"
            with connect(path) as db:
                db.execute("PRAGMA user_version = 99")
            with self.assertRaisesRegex(RuntimeError, "newer"):
                initialize(path)
            with connect(path) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)

    def test_database_directory_and_wal(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / ".chengtai" / "chengtai.db"
            initialize(path)
            with connect(path) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
