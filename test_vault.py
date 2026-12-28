from contextlib import closing
from datetime import date
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from activity import Store
import hub
from vault import Vault, protect
from memory import note


class VaultTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def test_migrate_roundtrip(self):
        old=Store(self.root/"activity.sqlite3")
        note(old.db,"secret","synthetic-private-data")
        old.db.close()
        before=(self.root/"activity.sqlite3").read_bytes()
        vault=Vault(self.root)
        self.assertEqual(vault.device,old.device)
        self.assertTrue(vault.migrated)
        vault.set(days=31)
        vault.flush()
        self.assertNotIn(b"synthetic-private-data",vault.path.read_bytes())
        vault.db.close()
        self.assertEqual((self.root/"activity.sqlite3").read_bytes(),before)
        other=Vault(self.root)
        self.assertFalse(other.migrated)
        self.assertEqual(other.get("days",0),31)
        self.assertEqual(other.db.execute("SELECT body FROM notes").fetchone()[0],"synthetic-private-data")
        other.db.close()

    def historical_database(self, root, version, encrypted=True):
        path = root / "activity.sqlite3"
        with closing(Store(":memory:").db) as db:
            # v1.1 (d7126a1) had neither receipt nor media tables; v1.2 (0dc1fb0) added receipts.
            db.executescript("DROP TRIGGER media_cleanup; DROP TABLE media_links;")
            if version == "1.1":
                db.executescript("DROP TRIGGER sync_cleanup; DROP TABLE sync_receipts;")
            with db:
                db.execute("UPDATE settings SET v='\"historical-device\"' WHERE k='device'")
                db.executemany("INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)", (
                    ("old", "2024-01-01", "sample.exe", 1704067200, 1704067210, 0),
                    ("kept", "2024-02-01", "sample.exe", 1706745600, 1706745610, 0),
                ))
                db.execute("INSERT INTO tags VALUES('old','work','sample')")
                db.execute("INSERT INTO notes VALUES('note','2024-02-01','10:00','example','synthetic')")
                if version == "1.2":
                    event = hub.validate(hub.demo(date(2024, 2, 1))[0])
                    db.execute("INSERT INTO hub_events VALUES(?,?,?,?,?,?)", event)
                    db.execute("INSERT INTO sync_receipts VALUES(?,'sample-owner')", event[:1])
            if encrypted:
                path = root / "activity.ltdata"
                path.write_bytes(protect(db.serialize()))
            else:
                with closing(sqlite3.connect(path)) as old:
                    db.backup(old)
        return path

    def test_historical_schema_is_saved_on_open_and_reopening_is_idempotent(self):
        for version in ("1.1", "1.2"):
            with self.subTest(version=version):
                root = self.root / version
                root.mkdir()
                path = self.historical_database(root, version)
                with closing(Vault(root).db) as db:
                    self.assertIn("media_links", self.schema_objects(db))
                with closing(sqlite3.connect(":memory:")) as saved:
                    saved.deserialize(protect(path.read_bytes(), decrypt=True))
                    self.assertTrue({"sync_receipts", "sync_cleanup", "media_links", "media_cleanup"}
                                    <= self.schema_objects(saved))
                    if version == "1.2":
                        self.assertEqual(saved.execute("SELECT owner FROM sync_receipts").fetchone()[0],
                                         "sample-owner")
                with patch("vault.atomic_write") as write:
                    vault = Vault(root)
                    with closing(vault.db):
                        self.assertEqual(vault.device, "historical-device")
                        vault.flush()
                    write.assert_not_called()

    def schema_objects(self, db):
        return {row[0] for row in db.execute("SELECT name FROM sqlite_schema")}

    def test_failed_historical_upgrade_preserves_both_source_formats_for_retry(self):
        for encrypted in (True, False):
            with self.subTest(encrypted=encrypted):
                root = self.root / ("encrypted" if encrypted else "plaintext")
                root.mkdir()
                source = self.historical_database(root, "1.1", encrypted)
                before = source.read_bytes()
                target = root / "activity.ltdata"
                with patch("vault.os.replace", side_effect=OSError("synthetic write failure")):
                    with self.assertRaisesRegex(OSError, "synthetic write failure"):
                        Vault(root)
                self.assertEqual(source.read_bytes(), before)
                self.assertEqual(target.exists(), encrypted)
                self.assertEqual(list(root.glob("lt-*.tmp")), [])
                vault = Vault(root)
                with closing(vault.db):
                    self.assertEqual(vault.device, "historical-device")
                    self.assertEqual(vault.migrated, not encrypted)
                    self.assertEqual(len(vault.rows("2024-02-01")), 1)
                if not encrypted:
                    self.assertEqual(source.read_bytes(), before)

    def test_upgraded_database_retention_and_archive_roundtrip(self):
        from archive_page import backup, snapshot

        self.historical_database(self.root, "1.1")
        today = date(2024, 2, 1)
        vault = Vault(self.root)
        with closing(vault.db):
            vault.prune(today, 30)
            self.assertFalse(vault.rows("2024-01-01"))
            self.assertIsNone(vault.db.execute("SELECT id FROM tags WHERE id='old'").fetchone())
            vault.flush()
        reloaded = Vault(self.root)
        with closing(reloaded.db):
            rows = snapshot(reloaded.db)
            self.assertEqual(set(rows), {("activity_intervals", "kept"), ("notes", "note")})
            password = "synthetic-password"
            self.assertEqual(backup(reloaded, self.root, password)[0], 2)
        target = Store(":memory:")
        with closing(target.db):
            target.set(days=0)
            self.assertEqual(backup(target, self.root, password, restore=True)[0], 2)
            self.assertEqual(snapshot(target.db), rows)
            self.assertEqual(backup(target, self.root, password, restore=True)[0], 0)

    def test_failed_write_then_retry(self):
        s=Vault(self.root)
        before=s.path.read_bytes()
        s.set(active=True)
        with patch("vault.os.replace",side_effect=OSError):
            with self.assertRaises(OSError):
                s.flush()
        self.assertEqual(s.path.read_bytes(),before)
        s.flush()
        s.db.close()
        other=Vault(self.root)
        self.assertTrue(other.get("active",False))
        other.db.close()

    def test_no_fallback(self):
        s=Vault(self.root)
        s.db.close()
        s.path.write_bytes(b"broken")
        with self.assertRaises(OSError):
            Vault(self.root)
        self.assertEqual(s.path.read_bytes(),b"broken")
