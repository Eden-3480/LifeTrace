from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from cryptography.exceptions import InvalidTag

import audio_archive
from archive_page import backup, NAME
from media_sync import Media
from vault import Vault, protect
import hub
from test_media import synthetic


class AudioArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory=Path(tmp.name)
        self.path=self.directory/audio_archive.NAME
        self.a=self.vault("a")
        self.b=self.vault("b")
        self.password="synthetic test 2026"
        self.raw=synthetic(2000)
        self.digest=hashlib.sha256(self.raw).hexdigest()
        self.clip=Media(self.a).clip(self.digest)
        self.clip.parent.mkdir()
        self.clip.write_bytes(protect(self.raw))
        self.add_event("watch")

    def vault(self,name):
        root=self.directory/name
        root.mkdir()
        v=Vault(root)
        self.addCleanup(v.db.close)
        return v

    def add_event(self,device,day=None):
        event=dict(hub.demo(day or date.today())[6],id=self.digest,device=device)
        event["data"]["duration_ms"]=250
        event["end"]=(datetime.fromisoformat(event["start"])+timedelta(milliseconds=250)).isoformat()
        row=hub.validate(event)
        hub.commit(self.a.db,[row])
        with self.a.db as db:
            db.execute("INSERT INTO media_links VALUES(?,?,?)",(row[0],self.digest,".wav"))

    def write(self):
        return backup(self.a,self.directory,self.password,include_audio=True)[0]

    def restore(self):
        return backup(self.b,self.directory,self.password,restore=True,include_audio=True)[0]

    def test_dedup_incremental_restore_and_legacy(self):
        backup(self.a,self.directory,self.password)
        self.assertTrue((self.directory/NAME).exists())
        self.add_event("phone")
        self.assertEqual(self.write(),4)
        for data in [self.digest.encode(),self.raw,self.clip.read_bytes()]:
            self.assertNotIn(data,self.path.read_bytes())
        with closing(sqlite3.connect(self.path)) as db:
            clips=db.execute("SELECT data FROM clips").fetchall()
            self.assertEqual(len(clips),1)
            self.assertEqual(self.write(),0)
            self.assertEqual(db.execute("SELECT data FROM clips").fetchall(),clips)
        self.assertEqual(self.restore(),4)
        self.assertEqual(self.restore(),0)
        self.assertEqual(Media(self.b).read(self.digest),self.raw)
        self.assertEqual(self.b.db.execute("SELECT COUNT(*) FROM media_links").fetchone()[0],2)
        self.a.delete()
        self.write()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM clips").fetchone()[0],0)

    def test_rollback_and_low_disk(self):
        self.write()
        with patch("audio_archive.atomic_write",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.restore()
        self.assertEqual(self.b.db.execute("SELECT COUNT(*) FROM hub_events").fetchone()[0],0)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE clips SET data=zeroblob(length(data))")
        with self.assertRaises(InvalidTag):
            self.restore()
        self.assertFalse(Media(self.b).clip(self.digest).exists())
        self.assertFalse(self.b.db.execute("SELECT * FROM media_links").fetchall())

    def test_missing_first_clip_and_retention(self):
        self.clip.unlink()
        with self.assertRaises(FileNotFoundError):
            self.write()
        self.assertFalse(self.path.exists())
        self.clip.write_bytes(protect(self.raw))
        self.a.delete()
        self.add_event("watch",date.today()-timedelta(days=80))
        self.write()
        self.assertEqual(self.restore(),0)
        self.assertFalse(Media(self.b).clip(self.digest).exists())
