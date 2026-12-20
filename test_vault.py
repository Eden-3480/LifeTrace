import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from activity import Store
from vault import Vault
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
