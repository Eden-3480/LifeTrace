import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.exceptions import InvalidTag
from activity import Store
from archive_page import backup, NAME, snapshot


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / NAME
        self.a, self.b = Store(":memory:"), Store(":memory:")
        for store in (self.a, self.b):
            self.addCleanup(store.db.close)
        self.a.save("a", "synthetic.exe", 100, 104, 0)
        with self.a.db as db:
            db.execute("INSERT INTO tags VALUES('a','工作','测试')")
            db.execute("INSERT INTO notes VALUES('n','1970-01-01','10:00','example','PRIVATE_NOTE')")
            db.execute("INSERT INTO archive VALUES('x','z','1970-01-01','sample.exe',1,3,0)")
        self.password = "test-passphrase"
        count, self.identity = backup(self.a, self.folder, self.password)
        self.assertEqual(count, 4)

    def test_global_retention_filters_before_merge(self):
        self.assertEqual(backup(self.b,self.folder,self.password,restore=True)[0],0)
        self.assertEqual(snapshot(self.b.db),{})

    def test_incremental_merge(self):
        self.b.set(days=0)  # preserve synthetic records from 1970
        self.assertNotIn(b"PRIVATE_NOTE", self.path.read_bytes())
        self.assertEqual(backup(self.a, self.folder, self.password)[0], 0)
        self.assertEqual(backup(self.b, self.folder, self.password, restore=True)[0], 4)
        self.assertEqual(snapshot(self.a.db), snapshot(self.b.db))
        self.a.save("a", "synthetic.exe", 100, 108, 0)
        self.assertEqual(backup(self.a, self.folder, self.password, self.identity)[0], 1)
        self.assertEqual(backup(self.b, self.folder, self.password, restore=True)[0], 1)
        self.assertEqual(snapshot(self.a.db), snapshot(self.b.db))
        self.assertEqual(backup(self.b, self.folder, self.password, restore=True)[0], 0)
        self.a.delete()
        self.assertEqual(backup(self.a, self.folder, self.password)[0], 4)

    def test_fail_closed(self):
        with self.assertRaises(PermissionError):
            backup(self.b, self.folder, self.password)
        with self.assertRaises(InvalidTag):
            backup(self.a, self.folder, "wrong-password")
        db = sqlite3.connect(self.path)
        with db:
            db.execute("DELETE FROM blocks WHERE i=1")
        db.close()
        with self.assertRaises(InvalidTag):
            backup(self.b, self.folder, self.password, restore=True)
        self.assertFalse(snapshot(self.b.db))
        self.path.rename(self.folder / "disconnected")
        with self.assertRaises(sqlite3.OperationalError):
            backup(self.a, self.folder, self.password, self.identity)
        self.assertFalse(self.path.exists())
