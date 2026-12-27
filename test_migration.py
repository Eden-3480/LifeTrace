"""Synthetic cross-profile migration checks. Never open the user's storage."""
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import sqlite3

from cryptography.exceptions import InvalidTag

import archive_page as archive
import entities
import knowledge
import memory
from vault import Vault


class Migration(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        def profile(name):
            directory = self.root/name
            directory.mkdir()
            store = Vault(directory)
            self.addCleanup(store.db.close)
            return store
        self.a, self.b = profile("source"), profile("target")
        self.key = "synthetic-password"
        today = date.today().isoformat()
        memory.note(self.a.db,"project","synthetic contents")
        self.item = next(knowledge.records(self.a.db,"notes",(today,today)))
        entities.save(self.a.db,self.item,"项目","测试","示例归一名")

    def save(self):
        archive.backup(self.a,self.root,self.key,include_links=True)

    def restore(self, **kwargs):
        return archive.backup(self.b,self.root,self.key,restore=True,include_links=True,**kwargs)[0]

    def preview(self):
        return archive.preview(self.b,self.root,self.key,include_links=True)

    def test_independent_files_and_restore(self):
        archive.backup(self.a,self.root,self.key)
        self.save()
        self.assertEqual(archive.rehearse(self.root,self.key)[0],1)
        self.assertEqual(archive.rehearse(self.root,self.key,include_links=True)[0],2)
        self.assertNotIn("示例归一名".encode(), (self.root/"LifeTrace-Links.lta").read_bytes())
        self.assertEqual(self.preview().links,1)
        self.assertFalse(entities.exists(self.b.db))
        self.assertEqual(self.restore(),2)
        self.assertEqual(self.restore(),0)
        self.assertEqual(entities.index(self.a.db),entities.index(self.b.db))
        with closing(Vault(self.b.path.parent).db) as reopened:
            self.assertEqual(entities.index(self.a.db),entities.index(reopened))
        self.b.delete()
        self.assertFalse(entities.index(self.b.db))

    def test_expiration_conflict_and_change(self):
        old=datetime.now()-timedelta(days=50)
        memory.note(self.a.db,"old","old",old)
        day=old.date().isoformat()
        entities.save(self.a.db,next(knowledge.records(self.a.db,"notes",(day,day))),"人物","测试","测试")
        self.save()
        p=self.preview()
        self.assertEqual((p.expired,p.links),(2,1))
        self.b.set(days=0)
        with self.assertRaises(ValueError):
            self.restore(confirmed=p)
        self.assertFalse(archive.snapshot(self.b.db))
        self.assertEqual(self.restore(),4)
        entities.save(self.b.db,self.item,"项目","测试","其他名称")
        self.assertEqual(self.preview().overwrites,1)
        self.assertEqual(self.restore(),1)
        self.assertEqual(entities.index(self.a.db),entities.index(self.b.db))

    def test_conflicts_block_before_any_write(self):
        self.a.save("match","one.exe",100,102,0)
        self.b.save("match","two.exe",100,102,0)
        self.b.set(days=0)
        self.save()
        p=self.preview()
        self.assertFalse(p.ready)
        self.assertEqual(p.conflicts,1)
        with self.assertRaises(ValueError):
            self.restore()
        self.assertIsNone(self.b.db.execute("SELECT 1 FROM notes").fetchone())

    def test_combined_media_and_links_rollback(self):
        import hashlib
        import audio_archive
        import hub
        from media_sync import Media
        from test_media import synthetic
        from vault import protect
        raw=synthetic(2000)
        digest=hashlib.sha256(raw).hexdigest()
        event=dict(hub.demo(date.today())[6],id=digest)
        event["data"]["duration_ms"]=250
        event["end"]=(datetime.fromisoformat(event["start"])+timedelta(milliseconds=250)).isoformat()
        row=hub.validate(event)
        hub.commit(self.a.db,[row])
        with self.a.db:
            self.a.db.execute("INSERT INTO media_links VALUES(?,?,?)",(row[0],digest,".wav"))
        clip=Media(self.a).clip(digest)
        clip.parent.mkdir()
        clip.write_bytes(protect(raw))
        self.save()
        self.assertEqual(self.preview().without_audio,1)
        archive.backup(self.a,self.root,self.key,include_links=True,include_audio=True)
        p=archive.preview(self.b,self.root,self.key,include_links=True,include_audio=True)
        self.assertEqual(p.without_audio,0)
        before=self.b.path.read_bytes()
        with patch.object(self.b,"flush",side_effect=OSError("synthetic full disk")):
            with self.assertRaises(OSError):
                self.restore(include_audio=True,confirmed=p)
        self.assertFalse(Media(self.b).clip(digest).exists())
        self.assertEqual(self.b.path.read_bytes(),before)
        self.assertFalse(archive.snapshot(self.b.db,True,True))
        self.assertEqual(self.restore(include_audio=True),4)
        self.assertEqual(self.restore(include_audio=True),0)
        self.assertEqual(Media(self.b).read(digest),raw)
        path=self.root/"LifeTrace-Media-Links.lta"
        with closing(sqlite3.connect(path)) as conn,conn:
            conn.execute("DELETE FROM clips")
        with self.assertRaises(audio_archive.MissingRecording):
            archive.preview(self.b,self.root,self.key,include_links=True,include_audio=True)

    def test_failure_never_changes_target(self):
        self.save()
        before=self.b.path.read_bytes()
        with patch("migration.shutil.disk_usage") as space:
            space.return_value.free=0
            self.assertFalse(self.preview().ready)
            with self.assertRaises(OSError):
                self.restore()
        with patch.object(self.b,"flush",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.restore()
        with self.assertRaises(InvalidTag):
            archive.preview(self.b,self.root,"wrong-password",include_links=True)
        with closing(sqlite3.connect(self.root/"LifeTrace-Links.lta")) as conn,conn:
            conn.execute("DELETE FROM blocks")
        with self.assertRaises(InvalidTag):
            self.restore()
        self.assertEqual(self.b.path.read_bytes(),before)
        self.assertFalse(archive.snapshot(self.b.db))
        self.assertFalse(entities.exists(self.b.db))
