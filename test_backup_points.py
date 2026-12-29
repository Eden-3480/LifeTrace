"""Independent point acceptance with synthetic files and temporary encrypted Vaults."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import unittest

from PySide6.QtWidgets import QApplication, QMessageBox
from activity import Store
from vault import Vault
import archive_page as archive
import backup_points as points
import memory_tasks as tasks
from test_memory_migration_v22 import seed, OPTIONS, PASSWORD, DAY


class PointTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.disk=self.root/"disk"
        self.disk.mkdir()
        self.identity=points.identify(self.disk)
        self.src=Store(":memory:")
        self.target=Store(":memory:")
        self.addCleanup(self.src.db.close)
        self.addCleanup(self.target.db.close)
        self.t,self.d,self.report,self.projects=seed(self.src)

    def create(self,**kw):
        return points.create(self.src,self.disk,PASSWORD,expected=self.identity,memory_options=OPTIONS,**kw)

    def rehearsal(self,p,target=None):
        return points.rehearse(target or self.target,self.disk,p,PASSWORD,expected=self.identity)

    def apply(self,p,target=None):
        t=target or self.target
        plan=self.rehearsal(p,t).preview
        return points.restore(t,self.disk,p,PASSWORD,expected=self.identity,confirmed=plan)

    def test_three_independent_points_latest_damaged(self):
        archive.backup(self.src,self.disk,PASSWORD)
        legacy=(self.disk/archive.filename()).read_bytes()
        p1=self.create()
        second=tasks.transition(self.src,self.t.uid,2,"open")
        p2=self.create()
        tasks.transition(self.src,self.t.uid,3,"done")
        p3=self.create()
        self.assertEqual(len(points.list_points(self.disk,expected=self.identity)),3)
        self.assertEqual((self.disk/archive.filename()).read_bytes(),legacy)
        copies=[(self.disk/p.name).read_bytes() for p in (p1,p2)]
        (self.disk/p3.name).write_bytes(b"damaged")
        damaged=next(p for p in points.list_points(self.disk,expected=self.identity) if p.id==p3.id)
        before=self.target.db.serialize()
        with self.assertRaises(Exception): self.rehearsal(damaged)
        self.assertEqual(self.target.db.serialize(),before)
        for point,task in ((p1,self.t),(p2,second)):
            self.assertTrue(self.rehearsal(point).ready)
            other=Store(":memory:")
            try:
                self.assertGreater(self.apply(point,other),0)
                self.assertEqual(tasks.load(other.db,task.uid).task,task)
                self.assertEqual(self.apply(point,other),0)
            finally: other.db.close()
        self.assertEqual(self.target.db.serialize(),before)
        self.assertEqual([(self.disk/p.name).read_bytes() for p in (p1,p2)],copies)

    def test_failure_injection_preserves_previous_point(self):
        p=self.create()
        old=(self.disk/p.name).read_bytes()
        for target in ("archive_page._write","backup_points._publish","backup_points.os.fsync"):
            with self.subTest(target=target),patch(target,side_effect=OSError("simulated removal")):
                with self.assertRaises(OSError): self.create()
            self.assertEqual((self.disk/p.name).read_bytes(),old)
            self.assertEqual(len(points.list_points(self.disk,expected=self.identity)),1)
        self.assertFalse(list(self.disk.glob("*.pending")))
        with patch("backup_points.shutil.disk_usage",return_value=Mock(free=0)):
            with self.assertRaises(OSError): self.create()
        self.assertTrue(self.rehearsal(p).ready)

    def test_mid_write_and_replaced_directory_preserve_old_point(self):
        p=self.create()
        saved=(self.disk/p.name).read_bytes()
        original=archive.seal
        counter=0
        def interrupted(*args):
            nonlocal counter
            counter+=1
            if counter==3:
                raise OSError("interrupted inside encrypted row writes")
            return original(*args)
        with patch("archive_page.seal",side_effect=interrupted):
            with self.assertRaises(OSError): self.create()
        self.assertEqual((self.disk/p.name).read_bytes(),saved)
        self.assertFalse(list(self.disk.glob("*.pending")))
        detached=self.root/"detached"
        reconstruct=points._reconstruct
        def unplugged(*args,**kwargs):
            result=reconstruct(*args,**kwargs)
            self.disk.rename(detached)
            self.disk.mkdir()
            return result
        with patch("backup_points._reconstruct",side_effect=unplugged):
            with self.assertRaises(OSError): self.create()
        self.assertEqual((detached/p.name).read_bytes(),saved)
        self.assertFalse(list(self.disk.glob("*.lta")))
        with self.assertRaises(OSError): points.list_points(self.disk,expected=self.identity)

    def test_wrong_disk_or_point_identity_and_password(self):
        p=self.create()
        old=self.target.db.serialize()
        with self.assertRaises(Exception):
            points.rehearse(self.target,self.disk,p,"wrong-synthetic-password",expected=self.identity)
        with self.assertRaises(OSError):
            points.create(self.src,self.disk,PASSWORD,expected=replace(self.identity,inode=-1))
        with self.assertRaises(OSError):
            points.rehearse(self.target,self.disk,replace(p,stamp=()),PASSWORD,expected=self.identity)
        renamed=p.name.replace(p.id,"a"*32)
        (self.disk/p.name).rename(self.disk/renamed)
        r=points.list_points(self.disk,expected=self.identity)[0]
        with self.assertRaises(Exception): self.rehearsal(r)
        self.assertEqual(self.target.db.serialize(),old)

    def test_fork_conflict_and_explicit_deletion(self):
        p1=self.create()
        tasks.transition(self.src,self.t.uid,2,"open")
        p2=self.create()
        self.apply(p2)
        before=self.target.db.serialize()
        plan=self.rehearsal(p1).preview
        self.assertFalse(plan.ready)
        self.assertEqual(plan.protected_notes,1)
        with self.assertRaises(ValueError):
            points.restore(self.target,self.disk,p1,PASSWORD,expected=self.identity,confirmed=plan)
        self.assertEqual(self.target.db.serialize(),before)
        with self.assertRaises(PermissionError):
            points.delete(self.disk,p1,expected=self.identity)
        points.delete(self.disk,p1,expected=self.identity,confirmed=True)
        self.assertEqual([x.id for x in points.list_points(self.disk,expected=self.identity)],[p2.id])

    def test_rehearsal_readonly_and_atomic_restore_with_credential_reset(self):
        p=self.create()
        root=self.root/"vault"
        root.mkdir()
        target=Vault(root)
        self.addCleanup(target.db.close)
        target.set(sync_devices={"synthetic":"hidden"},auto_start=True,capture_open=True)
        target.flush()
        disk=target.path.read_bytes()
        before=target.db.serialize()
        preview=self.rehearsal(p,target).preview
        self.assertEqual(target.path.read_bytes(),disk)
        self.assertEqual(target.db.serialize(),before)
        with patch.object(target,"flush",side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):
                points.restore(target,self.disk,p,PASSWORD,expected=self.identity,confirmed=preview)
        self.assertEqual(target.path.read_bytes(),disk)
        self.assertEqual(target.db.serialize(),before)
        self.assertGreater(self.apply(p,target),0)
        self.assertEqual(target.get("sync_devices",{}),{})
        self.assertFalse(target.get("auto_start",False))
        self.assertEqual(self.apply(p,target),0)

    def test_plain_point_also_clears_sync_and_does_not_store_privacy(self):
        self.src.set(sync_devices={"source-secret":"hidden"},auto_start=True)
        self.target.set(sync_devices={"target-secret":"hidden"},capture_open=True,auto_start=True)
        p=points.create(self.src,self.disk,PASSWORD,expected=self.identity)
        self.assertGreater(self.apply(p),0)
        self.assertEqual(self.target.get("sync_devices",{}),{})
        self.assertFalse(self.target.get("capture_open",False))
        self.assertFalse(self.target.get("auto_start",False))
        self.assertEqual(self.apply(p),0)

    @patch("windows.unlocked",return_value=True)
    def test_segment_relation_dependency_notice_and_partial_confirmation(self,_unlocked):
        app=QApplication.instance() or QApplication([])
        root=self.root/"source-ui"
        root.mkdir()
        store=Vault(root)
        self.addCleanup(store.db.close)
        host=Mock(store=store)
        page=archive.ArchivePage(host)
        self.addCleanup(page.close)
        page.resize(900,640)
        page.show()
        page.path.setText(str(self.disk))
        page.secret.setText(PASSWORD)
        self.assertFalse(page.segment_project_hint.isVisible())
        page.memory_checks["segment_projects"].setChecked(True)
        app.processEvents()
        self.assertEqual(page.memory_options(),{"segment_projects"})
        self.assertTrue(page.segment_project_hint.isVisible())
        warning=page.segment_project_hint.text()
        for name in ("无线录音原件","已确认项目关系","已校对录音片段","无法恢复"):
            self.assertIn(name,warning)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No) as ask:
            page.point_create()
            self.assertIn("无法恢复",ask.call_args.args[2])
        self.assertEqual(page.points.count(),0)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No) as ask:
            page.save()
            self.assertIn("无法恢复",ask.call_args.args[2])
        self.assertFalse(page.busy())
        self.assertFalse((self.disk/archive.filename(memory_options={"segment_projects"})).exists())
        for k in ("projects","segments"):
            page.memory_checks[k].setChecked(True)
        self.assertIn("无线录音原件",page.segment_project_hint.text())
        page.media.setChecked(True)
        self.assertIn("三项依赖均已选择",page.segment_project_hint.text())
        page.memory_checks["segment_projects"].setChecked(False)
        self.assertFalse(page.segment_project_hint.isVisible())

    @patch("windows.unlocked",return_value=True)
    def test_point_verification_and_conflict_are_distinct(self,_unlocked):
        app=QApplication.instance() or QApplication([])
        p=self.create()
        self.apply(p)
        tasks.transition(self.target,self.t.uid,2,"open")
        host=Mock(store=self.target)
        page=archive.ArchivePage(host)
        self.addCleanup(page.close)
        page.path.setText(str(self.disk))
        page.secret.setText(PASSWORD)
        self.assertEqual(page.points.currentData().name,p.name)
        before=self.target.db.serialize()
        page.point_check()
        self.assertIn("回验通过",page.points.currentText())
        self.assertIn("隔离演练通过",page.point_status.text())
        self.assertIn("禁止合并",page.point_status.text())
        self.assertEqual(self.target.db.serialize(),before)
        page.secret.setText("different-synthetic-password")
        self.assertIn("待核验",page.points.currentText())
        self.assertNotIn("禁止合并",page.point_status.text())
        self.assertIn("重新演练",page.point_status.text())

    @patch("windows.unlocked",return_value=True)
    def test_actual_archive_page_actions(self,_unlocked):
        app=QApplication.instance() or QApplication([])
        host=Mock(store=self.src,sync_page=Mock(),mcp_access=Mock(),auto_start=Mock())
        page=archive.ArchivePage(host)
        self.addCleanup(page.close)
        page.resize(900,640)
        page.show()
        app.processEvents()
        page.path.setText(str(self.disk))
        page.secret.setText(PASSWORD)
        for k in OPTIONS: page.memory_checks[k].setChecked(True)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No):
            page.point_create()
        self.assertEqual(page.points.count(),0)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            page.point_create()
        self.assertEqual(page.points.count(),1)
        self.assertIn("回验",page.points.currentText())
        page.secret.setText("different-synthetic-password")
        self.assertIn("待核验",page.points.currentText())
        page.secret.setText(PASSWORD)
        host.store=self.target
        page.point_check()
        self.assertIn("演练通过",page.point_status.text())
        before=self.target.db.serialize()
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No):
            page.point_restore()
        self.assertEqual(self.target.db.serialize(),before)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            page.point_restore()
        self.assertEqual(tasks.load(self.target.db,self.t.uid).task,self.t)
        host.sync_page.reset_after_restore.assert_called_once()
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No):
            page.point_delete()
        self.assertEqual(page.points.count(),1)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            page.point_delete()
        self.assertEqual(page.points.count(),0)
        page.lock()
        self.assertFalse(page.secret.text())

class LinkedAudioPoints(unittest.TestCase):
    def setUp(self):
        import audio_segments as audio
        import project_relations as relations
        from test_memory_migration_v22 import PortableRecording
        f=self.fixture=PortableRecording()
        self.addCleanup(f.doCleanups)
        f.setUp()
        seed(f.a)
        self.project=relations.choices(f.a.db)[0][0]
        self.src=audio.source(f.a.db,(f.uid,))
        doc=audio.get(f.a.db,self.src)
        self.ref=audio.SegmentRef((f.uid,),self.src.revision,doc.revision,0,1000)
        self.assertTrue(relations.associate(f.a,self.project,self.ref))
        self.identity=points.identify(f.root)

    def test_real_checked_project_relation_survives_independent_point(self):
        import audio_segments as audio
        import project_relations as relations
        from media_sync import Media
        f=self.fixture
        options=OPTIONS|{"segments","segment_projects"}
        # The source has both a reviewed and an unchecked cue. The portable
        # relation must name the reviewed-only transcript revision.
        p=points.create(f.a,f.root,PASSWORD,expected=self.identity,include_audio=True,memory_options=options)
        self.assertIn("Memory-v2",archive.filename(True,memory_options=options))
        plan=points.rehearse(f.b,f.root,p,PASSWORD,expected=self.identity).preview
        self.assertTrue(plan.ready)
        self.assertEqual(plan.memory_unavailable,0)
        self.assertGreater(points.restore(f.b,f.root,p,PASSWORD,expected=self.identity,confirmed=plan),0)
        self.assertEqual(Media(f.b).read(f.digest),f.raw)
        src=audio.source(f.b.db,(f.uid,))
        doc=audio.get(f.b.db,src)
        self.assertEqual(len(doc.segments),1)
        self.assertNotEqual(doc.revision,self.ref.transcript_revision)
        fresh=audio.SegmentRef((f.uid,),src.revision,doc.revision,0,1000)
        self.assertEqual(relations.associations(f.b.db,fresh),(self.project,))
        self.assertEqual(relations.associations(f.b.db,self.ref),())
        repeat=points.rehearse(f.b,f.root,p,PASSWORD,expected=self.identity).preview
        self.assertEqual(points.restore(f.b,f.root,p,PASSWORD,expected=self.identity,confirmed=repeat),0)
        # No original clip in a second point: never rebind a target-only lookalike.
        q=points.create(f.a,f.root,PASSWORD,expected=self.identity,memory_options=options)
        no_media=points.rehearse(f.b,f.root,q,PASSWORD,expected=self.identity).preview
        self.assertGreaterEqual(no_media.memory_unavailable,2)
