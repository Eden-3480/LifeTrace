"""Source-specific retention, recovery rehearsal and anonymous receiver telemetry."""
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import os
import sqlite3
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox
from activity import Store
import archive_page as archive
import hub
import memory
from sync_server import SyncCore
from vault import Vault
import retention
from storage_page import StoragePage, volumes
from sync_page import SyncPage
from media_sync import Media
from hub_page import ImportJob


class Lifecycle(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.store=Store(":memory:")
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.today=date.today()
        self.older=self.today-timedelta(days=3)
        self.old=hub.demo(self.older)
        self.password="Synthetic-archive-17"

    def seed(self):
        hub.commit(self.db,[hub.validate(e) for e in self.old],owner="test")
        memory.note(self.db,"test","body",datetime.combine(self.older,datetime.min.time()))
        self.db.execute("INSERT INTO media_links VALUES(?,?,?)",(hub.validate(self.old[6])[0],"a"*64,".wav"))
        self.db.commit()

    def test_integrated_permanent_matrix(self):
        for days,override,expected in ((30,0,30),(30,90,30),(30,7,7),(0,0,0),(0,7,7)):
            self.store.set(days=days,retention={"audio":override} if override else {})
            policy=retention.limits(self.store)
            self.assertEqual((policy["audio"],policy["notes"]),(expected,days))
            start=self.today-timedelta(days=(expected or 9000)-1)
            media=Media(self.store)
            self.assertTrue(media.valid_day(datetime.combine(start,datetime.min.time())))
            self.assertEqual(media.valid_day(datetime.combine(start-timedelta(days=1),datetime.min.time())),not expected)
            self.assertFalse(media.valid_day(datetime.now()+timedelta(days=1)))
        self.seed()
        self.store.set(days=0,retention={"audio":1})
        self.store.prune(self.today,0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0],1)
        self.assertIsNone(self.db.execute("SELECT 1 FROM hub_events WHERE kind='audio'").fetchone())

    def test_source_cutoff_and_triggers(self):
        self.seed()
        self.store.set(retention={"health":3,"phone":4,"notes":1,"audio":2})
        self.store.prune(self.today,30)
        self.assertEqual({r[0] for r in self.db.execute("SELECT kind FROM hub_events")},{"bill","phone"})
        self.assertEqual(self.db.execute("SELECT count(*) FROM sync_receipts").fetchone()[0],4)
        self.assertFalse(self.db.execute("SELECT * FROM media_links").fetchall())
        self.assertFalse(self.db.execute("SELECT * FROM notes").fetchall())
        self.store.prune(self.today,1)
        self.assertFalse(self.db.execute("SELECT * FROM hub_events").fetchall())

    def test_sync_cutoff_and_retries(self):
        core=SyncCore(self.store)
        self.store.set(retention={"health":1})
        _,reply=core.dispatch("POST","/api/v1/devices/pair","",dict(device="private",name="secret",code=core.issue()))
        auth="Bearer "+reply["token"]
        health,phone=[dict(self.old[i],device="private") for i in (1,7)]
        data=dict(device="private",events=[health,health,phone])
        def send():
            return core.dispatch("POST","/api/v1/sync/events",auth,data)
        with patch.object(self.store,"flush",side_effect=OSError()):
            self.assertEqual(send()[0],503)
        status,reply=send()
        self.assertEqual(status,200)
        self.assertEqual(reply,dict(ok=True,inserted=0,duplicates=1,expired=2))
        self.assertEqual(len(core.history),2)
        self.assertTrue(core.history[-1].retry)
        self.assertNotIn("private",str(core.history))
        self.assertNotIn(auth,str(core.history))
        core.revoke("private")
        for _ in range(60):
            self.assertEqual(send()[0],401)
        self.assertEqual(len(core.history),50)
        page=SimpleNamespace(core=core,listener=None)
        self.assertNotIn("private",SyncPage.diagnostic_report(page))
        self.assertNotIn("secret",SyncPage.diagnostic_report(page))
        self.assertIn("认证失效",SyncPage.diagnostic_report(page))

    def test_old_library_to_vault_and_rollback(self):
        old=Store(self.root/"activity.sqlite3")
        memory.note(old.db,"legacy","test",datetime.combine(self.older,datetime.min.time()))
        old.db.close()
        target=Vault(self.root)
        self.assertTrue(target.migrated)
        with closing(target.db) as db:
            self.assertEqual(retention.limits(target)["notes"],30)
            db.execute("CREATE TEMP TRIGGER simulate BEFORE DELETE ON notes BEGIN SELECT RAISE(ABORT,'test'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                retention.apply(target,{"notes":1},self.today)
            self.assertEqual(target.get("retention",{}),{})
            self.assertTrue(db.execute("SELECT 1 FROM notes").fetchone())
            db.execute("DROP TRIGGER simulate")
            retention.apply(target,{"notes":1},self.today)
        reopened=Vault(self.root)
        with closing(reopened.db) as db:
            self.assertEqual(retention.limits(reopened)["notes"],1)
            self.assertFalse(db.execute("SELECT * FROM notes").fetchall())

    def test_rehearsal_and_restore(self):
        self.seed()
        archive.backup(self.store,self.root,self.password)
        path=self.root/archive.NAME
        before=path.read_bytes()
        self.assertEqual(archive.rehearse(self.root,self.password)[0],12)
        self.assertEqual(path.read_bytes(),before)
        other=Store(":memory:")
        self.addCleanup(other.db.close)
        other.set(retention={"audio":1,"notes":1,"bill":1})
        self.assertEqual(archive.backup(other,self.root,self.password,restore=True)[0],8)
        self.assertEqual({r[0] for r in other.db.execute("SELECT kind FROM hub_events")},{"health","phone"})
        self.assertFalse(other.db.execute("SELECT 1 FROM notes").fetchall())
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("DELETE FROM blocks WHERE i=1")
        from cryptography.exceptions import InvalidTag
        with self.assertRaises(InvalidTag):
            archive.rehearse(self.root,self.password)

    def test_separate_cutoffs_import_and_media(self):
        self.store.set(days=10,retention={"audio":2,"health":2,"notes":5,"bill":300})
        self.assertEqual(retention.limits(self.store)["bill"],10)
        stamp=datetime.combine(self.older,datetime.min.time())
        self.assertFalse(Media(self.store).valid_day(stamp))
        self.assertTrue(Media(self.store).valid_day(stamp,"notes"))
        from PySide6.QtCore import QObject
        parent=QObject()
        parent.w=SimpleNamespace(store=self.store)
        job=ImportJob(parent,None)
        with patch("hub.load_file",return_value=self.old):
            job.run()
        self.assertEqual(job.expired,7)
        self.assertEqual(len(job.rows),4)
        self.assertFalse(job.error)

    def test_media_rehearsal_checks_bytes_without_restoring(self):
        from test_media import synthetic
        import hashlib
        from vault import protect
        a,b = (self.root/name for name in ("a","b"))
        a.mkdir()
        b.mkdir()
        source,target = Vault(a),Vault(b)
        self.addCleanup(source.db.close)
        self.addCleanup(target.db.close)
        raw=synthetic(2000)
        digest=hashlib.sha256(raw).hexdigest()
        event=dict(self.old[6],id=digest)
        event["data"]["duration_ms"]=250
        event["end"]=(datetime.fromisoformat(event["start"])+timedelta(milliseconds=250)).isoformat()
        row=hub.validate(event)
        hub.commit(source.db,[row])
        with source.db:
            source.db.execute("INSERT INTO media_links VALUES(?,?,?)",(row[0],digest,".wav"))
        clip=Media(source).clip(digest)
        clip.parent.mkdir()
        clip.write_bytes(protect(raw))
        archive.backup(source,self.root,self.password,include_audio=True)
        with patch("audio_archive.atomic_write",side_effect=AssertionError):
            self.assertEqual(archive.rehearse(self.root,self.password,include_audio=True)[0],2)
            target.set(retention={"audio":1})
            self.assertEqual(archive.backup(target,self.root,self.password,restore=True,include_audio=True)[0],0)
        self.assertFalse(Media(target).clip(digest).exists())
        self.assertFalse(target.db.execute("SELECT * FROM media_links").fetchall())

    def test_hundred_thousand_records(self):
        def day(i):
            return (self.today-timedelta(days=i%14)).isoformat()
        self.db.executemany("INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)",
                            ((str(i),day(i),"test.exe",i*10,i*10+7,0) for i in range(100000)))
        total,older,newer=volumes(self.db,self.today)["local"]
        self.assertEqual(total,100000)
        self.assertEqual(older+newer,total)
        retention.apply(self.store,{"local":7},self.today)
        self.assertEqual(volumes(self.db,self.today)["local"],(newer,0,newer))


class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        store=Vault(self.root)
        self.addCleanup(store.db.close)
        self.w=Mock(store=store,sync_page=SimpleNamespace(core=SyncCore(store)))
        self.w.hub.busy.return_value=False
        self.a=self.w.archive_page=archive.ArchivePage(self.w)
        self.addCleanup(self.a.deleteLater)
        self.a.path.setText(str(self.root))
        self.a.secret.setText("synthetic-archive-17")
        self.p=StoragePage(self.w)
        self.addCleanup(self.p.deleteLater)

    def wait(self):
        end=time.monotonic()+20
        while self.a.busy() and time.monotonic()<end:
            self.app.processEvents()
            time.sleep(.01)
        self.assertFalse(self.a.busy())

    def test_confirmation_and_recheck(self):
        store=self.w.store
        day=datetime.now()-timedelta(days=3)
        memory.note(store.db,"old","test",day)
        self.p.reload()
        self.p.spins["notes"].setValue(1)
        self.w.confirm.return_value=False
        self.p.save()
        self.assertTrue(store.db.execute("SELECT 1 FROM notes").fetchall())
        self.assertFalse(store.get("retention",{}))
        self.w.confirm.return_value=True
        self.p.save()
        self.assertFalse(store.db.execute("SELECT 1 FROM notes").fetchall())
        self.assertEqual(store.get("retention",{}),{"notes":1})
        self.assertIn("已保存",self.p.notice.text())

    def test_automatic_rehearsal_and_read_only_check(self):
        memory.note(self.w.store.db,"sample","test")
        self.a.auto.setChecked(True)
        self.wait()
        self.assertIn("演练通过",self.a.status.text())
        self.a.auto.setChecked(False)
        self.w.store.delete()
        self.a.check()
        self.wait()
        self.assertIn("只读恢复演练通过",self.a.status.text())
        self.assertFalse(self.w.store.db.execute("SELECT 1 FROM notes").fetchall())
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No):
            self.a.restore()
        self.assertFalse(self.w.store.db.execute("SELECT 1 FROM notes").fetchall())
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            self.a.restore()
        self.assertTrue(self.w.store.db.execute("SELECT 1 FROM notes").fetchall())
        with patch.object(archive,"rehearse",side_effect=ValueError()):
            self.a.auto.setChecked(True)
            self.wait()
        self.assertFalse(self.a.auto.isChecked())
        self.assertIn("失败",self.a.status.text())
