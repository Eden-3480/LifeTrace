from contextlib import closing
from datetime import date, timedelta
import errno
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from activity import Store
import hub
from vault import Vault, VaultUnreadable, protect
from memory import note


class VaultTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def rc1_snapshot(self):
        with closing(Store(":memory:").db) as db:
            db.execute("INSERT INTO notes VALUES('recent',?,'10:00','example','synthetic-private-data')",
                       (date.today().isoformat(),))
            path = self.root / "activity.ltdata"
            path.write_bytes(protect(db.serialize()))
        return path

    def test_first_rc1_open_verifies_backup_and_does_not_repeat(self):
        path = self.rc1_snapshot()
        before = path.read_bytes()
        with closing(Vault(self.root).db) as db:
            self.assertEqual(db.execute("SELECT body FROM notes").fetchone()[0], "synthetic-private-data")
        backup = self.root / "activity.pre-2.0.ltdata"
        self.assertEqual(backup.read_bytes(), before)
        self.assertNotIn(b"synthetic-private-data", before)
        self.assertNotEqual(path.read_bytes(), before)
        with patch("vault.atomic_write") as write, closing(Vault(self.root).db):
            write.assert_not_called()

    def test_upgrade_space_and_backup_failure_preserve_rc1_for_retry(self):
        path = self.rc1_snapshot()
        before = path.read_bytes()
        disk = SimpleNamespace(free=0)
        failures = (patch("vault.shutil.disk_usage", return_value=disk),
                    patch("vault.os.rename", side_effect=OSError(errno.EACCES, "synthetic backup failure")))
        for failure in failures:
            with failure, self.assertRaises(OSError):
                Vault(self.root)
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse((self.root / "activity.pre-2.0.ltdata").exists())
            self.assertEqual(list(self.root.glob("lt-*.tmp")), [])
        with closing(Vault(self.root).db):
            self.assertTrue((self.root / "activity.pre-2.0.ltdata").exists())

    def test_upgrade_rejects_a_mismatched_backup(self):
        path = self.rc1_snapshot()
        before = path.read_bytes()
        backup = self.root / "activity.pre-2.0.ltdata"
        backup.write_bytes(b"unverified")
        with self.assertRaises(OSError):
            Vault(self.root)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(backup.read_bytes(), b"unverified")

    def test_recovery_preserves_broken_bytes_and_applies_newer_privacy_choices(self):
        from vault import preview_recovery, recover

        path = self.rc1_snapshot()
        with closing(sqlite3.connect(":memory:")) as old:
            old.deserialize(protect(path.read_bytes(), True))
            yesterday = (date.today()-timedelta(days=1)).isoformat()
            old.execute("INSERT INTO notes VALUES('expired',?,'10:00','example','now-expired')", (yesterday,))
            old.execute("INSERT INTO sync_receipts VALUES('event','already-revoked')")
            old.executemany("INSERT INTO settings VALUES(?,?)", (
                ("sync_devices", '{"revoked": {}}'), ("sync_tls", '{"key": "synthetic"}'),
                ("auto_start", "true"), ("started_once", "true")))
            old.commit()
            path.write_bytes(protect(old.serialize()))
        opened = Vault(self.root)
        with closing(opened.db):
            opened.set(retention={"notes": 1}, sync_devices={})
            opened.flush()
        path.write_bytes(b"broken")
        with self.assertRaises(VaultUnreadable) as failure:
            Vault(self.root)
        plan = preview_recovery(self.root, failure.exception)
        self.assertEqual(path.read_bytes(), b"broken")
        self.assertFalse(list(self.root.glob("activity.unreadable-*.ltdata")))
        quarantine = recover(self.root, plan)
        self.assertEqual(quarantine.read_bytes(), b"broken")
        self.assertEqual(list(self.root.glob("lt-*.tmp")), [])
        opened = Vault(self.root)
        with closing(opened.db):
            self.assertEqual([r[0] for r in opened.db.execute("SELECT id FROM notes")], ["recent"])
            self.assertEqual(opened.db.execute("SELECT count(*) FROM sync_receipts").fetchone()[0], 0)
            self.assertFalse(opened.get("sync_devices", {}))
            self.assertIsNone(opened.get("sync_tls", None))
            self.assertFalse(opened.get("auto_start", True))

    def test_recovery_commits_stricter_policy_before_replacement(self):
        from vault import POLICY, atomic_write, preview_recovery, recover
        path = self.rc1_snapshot()
        with closing(sqlite3.connect(":memory:")) as old:
            old.deserialize(protect(path.read_bytes(), True))
            old.execute("INSERT OR REPLACE INTO settings VALUES('days','0')")
            old.commit()
            path.write_bytes(protect(old.serialize()))
        with closing(Vault(self.root).db):
            pass
        path.write_bytes(b"broken")
        with self.assertRaises(VaultUnreadable) as failure:
            Vault(self.root)
        plan = preview_recovery(self.root, failure.exception)

        def reject_policy(file, *args, **kwargs):
            if file.name == POLICY:
                raise PermissionError("policy busy")
            atomic_write(file, *args, **kwargs)

        with patch("vault.atomic_write", side_effect=reject_policy), self.assertRaises(PermissionError):
            recover(self.root, plan)
        self.assertEqual(path.read_bytes(), b"broken")
        recover(self.root, plan)
        with patch("vault.atomic_write", side_effect=reject_policy), closing(Vault(self.root).db):
            pass

    def test_recovery_refuses_changed_source_or_failed_replacement(self):
        from vault import preview_recovery, recover

        path = self.rc1_snapshot()
        with closing(Vault(self.root).db):
            pass
        path.write_bytes(b"broken")
        with self.assertRaises(VaultUnreadable) as failure:
            Vault(self.root)
        plan = preview_recovery(self.root, failure.exception)
        path.write_bytes(b"concurrent-change")
        with self.assertRaises(OSError):
            recover(self.root, plan)
        self.assertEqual(path.read_bytes(), b"concurrent-change")
        path.write_bytes(b"broken")
        with patch("vault.os.replace", side_effect=OSError("synthetic recovery failure")):
            with self.assertRaises(OSError):
                recover(self.root, plan)
        self.assertEqual(path.read_bytes(), b"broken")
        self.assertEqual([p.read_bytes() for p in self.root.glob("activity.unreadable-*.ltdata")], [b"broken"])

    def test_recovery_requires_verified_backup_and_retention_record(self):
        from vault import BACKUP, POLICY, preview_recovery

        path = self.rc1_snapshot()
        with closing(Vault(self.root).db):
            pass
        damaged = protect(b"this payload decrypts but is not SQLite")
        path.write_bytes(damaged)
        with self.assertRaisesRegex(VaultUnreadable, "数据库结构或完整性") as failure:
            Vault(self.root)
        preview_recovery(self.root, failure.exception)
        for name in (POLICY, BACKUP):
            candidate = self.root / name
            before = candidate.read_bytes()
            candidate.write_bytes(b"damaged")
            with self.assertRaises(OSError):
                preview_recovery(self.root, failure.exception)
            self.assertEqual(path.read_bytes(), damaged)
            candidate.write_bytes(before)
        (self.root / POLICY).unlink()
        with self.assertRaises(FileNotFoundError):
            preview_recovery(self.root, failure.exception)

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
