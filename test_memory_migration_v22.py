"""Complete portable memory, only temporary synthetic libraries and offscreen UI."""
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sqlite3
import unittest
from unittest.mock import Mock, patch

from cryptography.exceptions import InvalidTag
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from activity import Store
import archive_page as archive
import cross_review
import entity_trends as projects
import evidence_report as report
import evidence_report_sources as report_index
import memory_migration as portable
import memory_tasks as tasks
import review_sources
from vault import Vault


OPTIONS = frozenset({"tasks","projects","reports"})
PASSWORD = "synthetic-archive-v22"
NOW = datetime.now().astimezone()
TODAY = date.today()
DAY = TODAY.isoformat()
SCOPE = report.Scope(TODAY,TODAY,frozenset({"notes"}),frozenset())


def reference(store,uid,kind="notes"):
    item,_=cross_review.source_row(store.db,kind,(uid,))
    return review_sources.Reference(kind,(uid,),item.revision.hex(),item.end)


def seed(store):
    with store.db as db:
        for uid,title,body in (("source-1","synthetic first","待办：确认测试。"),("source-2","synthetic second","决定：只使用合成记录。")):
            db.execute("INSERT INTO notes VALUES (?,?,?,?,?)",(uid,DAY,"12:00",title,body))
    scope=projects.Scope(TODAY,TODAY,frozenset({"notes"}))
    ids=[]
    for i,ref in enumerate(projects.refs(store.db,scope)):
        ids.append(projects.decide(store,scope,projects.manual(store.db,scope,ref,"项目","同名"),"同名"))
        if i==0:
            projects.decide(store,scope,projects.manual(store.db,scope,ref,"项目","rejected-label-test-sentinel"))
    original=reference(store,"source-1")
    todo,created=tasks.create_report_task(store,original,"待办：确认测试。")
    assert created
    todo=tasks.transition(store,todo.uid,1,"done")
    decision=tasks.create(store,"decision",tasks.Draft("先核对",refs=(reference(store,"source-2"),)))
    decision=tasks.revise(store,decision.uid,1,tasks.Draft("已复核",refs=decision.draft.refs))
    decision=tasks.transition(store,decision.uid,2,"superseded")
    r=report.build(store.db,SCOPE)
    uid=report_index.save(store,r,SCOPE,r.text())
    return todo,decision,uid,set(ids)


class CompletePortable(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.a,self.b=Store(":memory:"),Store(":memory:")
        for store in (self.a,self.b):
            self.addCleanup(store.db.close)
        self.t,self.d,self.report,self.projects=seed(self.a)

    def save(self,options=OPTIONS,**kw):
        return archive.backup(self.a,self.root,PASSWORD,memory_options=options,**kw)

    def preview(self,options=OPTIONS):
        return archive.preview(self.b,self.root,PASSWORD,memory_options=options)

    def restore(self,options=OPTIONS,confirmed=None):
        return archive.backup(self.b,self.root,PASSWORD,restore=True,memory_options=options,confirmed=confirmed)[0]

    def test_explicit_suffix_and_legacy_ordinary_compatible(self):
        archive.backup(self.a,self.root,PASSWORD)
        self.save()
        self.assertEqual(archive.filename(),"LifeTrace.lta")
        self.assertEqual(archive.filename(memory_options=OPTIONS),"LifeTrace-Memory-v1.lta")
        archive.backup(self.b,self.root,PASSWORD,restore=True)
        self.assertIsNone(tasks.load(self.b.db,self.t.uid).task)
        self.assertFalse(projects.exists(self.b.db))
        self.assertEqual(report_index.refs(self.b.db,self.report,SCOPE),())
        self.assertTrue(self.preview().ready)
        self.assertGreater(self.restore(),0)
        self.assertEqual(tasks.load(self.b.db,self.t.uid).task.state,"done")

    def test_readonly_progress_and_idempotence(self):
        self.a.set(sync_devices={"source-credential":"source-credential"},sync_tls={"credentials":"hidden"},
                   mcp_grant="source-grant",auto_start=True)
        self.b.set(sync_devices={"target-credential":"target-credential"},auto_start=True,capture_open=True,
                   sync_tls={"this_target":"safe"},mcp_grant="not imported")
        self.save()
        before=self.b.db.serialize(); changes=self.b.db.total_changes
        records=archive.snapshot(self.a.db,memory_options=OPTIONS)
        self.assertGreater(archive.rehearse(self.root,PASSWORD,memory_options=OPTIONS,records=records)[0],0)
        plan=self.preview()
        self.assertTrue(plan.ready)
        self.assertEqual(dict(plan.memory_counts),{"任务及决定":2,"项目关系":2,"报告引用":1})
        self.assertEqual(plan.memory_unavailable,0)
        self.assertEqual((self.b.db.serialize(),self.b.db.total_changes),(before,changes))
        self.assertGreater(self.restore(confirmed=plan),0)
        self.assertEqual(self.restore(),0)
        self.assertEqual(self.b.get("sync_devices",{}),{})
        self.assertFalse(self.b.get("auto_start",False))
        self.assertFalse(self.b.get("capture_open",False))
        self.assertEqual(self.b.get("mcp_grant",None),"not imported")
        self.assertEqual(self.b.get("sync_tls",{}),{"this_target":"safe"})
        self.assertEqual(tasks.load(self.b.db,self.t.uid).task.state,"done")
        self.assertEqual([x.state for x in tasks.history(self.b.db,self.t.uid)],["done","open"])
        self.assertEqual([x.draft.title for x in tasks.history(self.b.db,self.d.uid)],["已复核","已复核","先核对"])
        scope=projects.Scope(TODAY,TODAY,frozenset({"notes"}))
        result=projects.edges(self.b.db,scope)
        self.assertEqual({r.entity_id for r in result},self.projects)
        self.assertEqual({r.name for r in result},{"同名"})
        total=self.b.db.execute("SELECT count(*) FROM entity_review_v21").fetchone()[0]
        self.assertEqual(total,2)
        self.assertEqual(report_index.refs(self.b.db,self.report,report.Scope(TODAY,TODAY,frozenset({"local"}),frozenset())),())
        previous=report_index.refs(self.b.db,self.report,SCOPE)
        self.assertTrue(previous)
        for ref in previous:
            self.assertTrue(report.read_reference(self.b.db,ref,SCOPE))
        r=report.build(self.b.db,SCOPE)
        self.assertEqual(report_index.save(self.b,r,SCOPE,r.text()),self.report)
        existing,created=tasks.create_report_task(self.b,reference(self.b,"source-1"),"待办：确认测试。")
        self.assertFalse(created)
        self.assertEqual(existing.task.uid,self.t.uid)
        self.assertEqual(existing.task.state,"done")

    def test_partial_restore_and_saved_component_guard(self):
        self.save()
        self.assertGreater(self.restore({"tasks"}),0)
        self.assertEqual(tasks.load(self.b.db,self.t.uid).task.state,"done")
        self.assertFalse(projects.exists(self.b.db))
        self.assertEqual(report_index.refs(self.b.db,self.report,SCOPE),())
        self.assertGreater(self.restore({"reports"}),0)
        self.assertTrue(report_index.refs(self.b.db,self.report,SCOPE))
        with self.assertRaisesRegex(ValueError,"分项"):
            self.save({"tasks"})

    def test_old_missing_ref_cannot_adopt_even_exact_target_only_copy(self):
        source=tuple(self.a.db.execute("SELECT * FROM notes WHERE id='source-1'").fetchone())
        with self.a.db: self.a.db.execute("DELETE FROM notes WHERE id='source-1'")
        with self.b.db: self.b.db.execute("INSERT INTO notes VALUES (?,?,?,?,?)",source)
        self.save()
        self.assertGreater(self.preview().memory_unavailable,0)
        self.restore()
        task_ref=tasks.load(self.b.db,self.t.uid).task.draft.refs[0]
        report_ref=next(r for r in report_index.refs(self.b.db,self.report,SCOPE) if r.key==("source-1",))
        self.assertTrue(task_ref.blocked)
        self.assertTrue(report_ref.blocked)
        self.assertIsNone(tasks.resolve(self.b.db,task_ref).item)
        self.assertIsNone(report.read_reference(self.b.db,report_ref,SCOPE))
        self.assertEqual(self.restore(),0)

    def test_target_retention_applied_before_optional_indexes(self):
        old=TODAY-timedelta(days=3)
        self.a.set(days=0)
        with self.a.db:
            self.a.db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",("expired-source",old.isoformat(),"10:00","合成过期","已过期"))
        old_task=tasks.create(self.a,"task",tasks.Draft("过期历史"),day=old.isoformat())
        current=tasks.create(self.a,"task",tasks.Draft("当前",refs=(reference(self.a,"expired-source"),)))
        self.b.set(days=1)
        self.save()
        p=self.preview()
        self.assertTrue(p.ready)
        self.assertGreaterEqual(p.expired,3)
        self.assertGreater(p.memory_unavailable,0)
        self.restore(confirmed=p)
        self.assertIsNone(tasks.load(self.b.db,old_task.uid))
        self.assertTrue(tasks.load(self.b.db,current.uid).task.draft.refs[0].blocked)
        self.assertFalse(self.b.db.execute("SELECT 1 FROM notes WHERE id='expired-source'").fetchall())

    def test_conflicting_history_fails_before_any_commit(self):
        self.save()
        self.restore()
        tasks.revise(self.a,self.t.uid,2,tasks.Draft("来源分支"))
        tasks.revise(self.b,self.t.uid,2,tasks.Draft("目标分支"))
        self.save()
        before=self.b.db.serialize()
        plan=self.preview()
        self.assertFalse(plan.ready)
        self.assertGreater(plan.conflicts,0)
        with self.assertRaisesRegex(ValueError,"conflict"):
            self.restore(confirmed=plan)
        self.assertEqual(self.b.db.serialize(),before)

    def test_every_partial_selection_protects_task_and_decision(self):
        from itertools import combinations
        all_options=OPTIONS|{"segments"}
        self.save(all_options)
        self.restore(all_options)
        newer=tasks.transition(self.b,self.t.uid,2,"open")
        decision=tasks.revise(self.b,self.d.uid,3,tasks.Draft("目标决定修订"))
        histories=[tasks.history(self.b.db,t.uid) for t in (newer,decision)]
        before=self.b.db.serialize()
        changes=self.b.db.total_changes
        for k in range(1,len(all_options)+1):
            for choice in combinations(sorted(all_options),k):
                with self.subTest(choice=choice):
                    plan=self.preview(choice)
                    self.assertFalse(plan.ready)
                    self.assertGreaterEqual(plan.conflicts,2)
                    with self.assertRaisesRegex(ValueError,"conflict"):
                        self.restore(choice,confirmed=plan)
                    with self.assertRaisesRegex(ValueError,"conflict"):
                        self.restore(choice)
                    self.assertEqual((self.b.db.serialize(),self.b.db.total_changes),(before,changes))
        for t,h in zip((newer,decision),histories):
            self.assertEqual(tasks.load(self.b.db,t.uid).task,t)
            self.assertEqual(tasks.history(self.b.db,t.uid),h)

    def test_legacy_snapshot_blocks_indexed_report_and_tasks(self):
        # Source archive has only old ordinary snapshots; target already
        # owns the newer editable tasks and an indexed report snapshot.
        self.save()
        self.restore()
        tasks.transition(self.b,self.t.uid,2,"open")
        # Model a distinct report with same ID and current, verified index.
        with self.b.db:
            self.b.db.execute("UPDATE notes SET body=body||? WHERE id=?",("目标报告",self.report))
            row=self.b.db.execute("SELECT * FROM notes WHERE id=?",(self.report,)).fetchone()
            self.b.db.execute("UPDATE evidence_report_sources SET note_revision=? WHERE note_id=?",
                              (report_index._hash(row),self.report))
        refs=report_index.refs(self.b.db,self.report,SCOPE)
        self.assertTrue(refs)
        original=self.b.db.serialize()
        for audio in (False,True):
            for evidence in (False,True):
                with self.subTest(audio=audio,evidence=evidence):
                    archive.backup(self.a,self.root,PASSWORD,include_audio=audio,include_refs=evidence)
                    plan=archive.preview(self.b,self.root,PASSWORD,audio,include_refs=evidence)
                    self.assertFalse(plan.ready)
                    self.assertGreaterEqual(plan.conflicts,2)
                    with self.assertRaisesRegex(ValueError,"conflict"):
                        archive.backup(self.b,self.root,PASSWORD,restore=True,include_audio=audio,include_refs=evidence)
                    self.assertEqual(self.b.db.serialize(),original)
        self.assertEqual(report_index.refs(self.b.db,self.report,SCOPE),refs)
        self.assertTrue(all(report.read_reference(self.b.db,r,SCOPE) for r in refs))

    def test_preview_becomes_stale_and_merge_guard_uses_actual_target(self):
        self.save()
        self.restore()
        stale=self.preview({"projects"})
        self.assertTrue(stale.ready)
        old_snapshot=archive.snapshot(self.b.db,memory_options={"projects"})
        task=tasks.transition(self.b,self.t.uid,2,"open")
        before=self.b.db.serialize()
        with self.assertRaisesRegex(ValueError,"preview changed"):
            self.restore({"projects"},confirmed=stale)
        # A caller supplying a stale ordinary snapshot to the mutation
        # helper still cannot bypass the transaction's check.
        with self.assertRaisesRegex(ValueError,"conflict"):
            archive.merge(self.b.db,old_snapshot,old_snapshot)
        self.assertEqual(self.b.db.serialize(),before)
        self.assertEqual(tasks.load(self.b.db,task.uid).task,task)

    def test_same_snapshot_different_history_is_not_overwritten(self):
        self.save()
        self.restore()
        # Same exact parent, same final revision/state, but a divergent
        # earlier historical stamp in the existing valid chain.
        history=tasks.history(self.b.db,self.d.uid)
        with self.b.db:
            self.b.db.execute("UPDATE memory_task_history SET stamp=? WHERE note_id=? AND seq=1",
                              ((NOW-timedelta(minutes=5)).isoformat(),self.d.uid))
        divergent=tasks.history(self.b.db,self.d.uid)
        self.assertNotEqual(history,divergent)
        self.assertEqual(tasks.load(self.b.db,self.d.uid).task,self.d)
        self.assertFalse(self.preview({"tasks"}).ready)
        with self.assertRaisesRegex(ValueError,"conflict"):
            self.restore({"tasks"})
        # With history omitted, exact ordinary parents are safe no-ops.
        for choice in ({"projects"},{"reports"},{"projects","reports"}):
            self.assertTrue(self.preview(choice).ready)
            self.assertEqual(self.restore(choice),0)
            self.assertEqual(tasks.history(self.b.db,self.d.uid),divergent)

    def test_existing_report_index_and_version_conflicts(self):
        self.save()
        self.restore()
        row=self.b.db.execute("SELECT * FROM evidence_report_sources WHERE note_id=?",
                              (self.report,)).fetchone()
        dates,kinds,refs=report_index.decode_portable(row[2])
        self.assertGreater(len(refs),1)
        # Different source index on an otherwise identical saved report.
        with self.b.db:
            self.b.db.execute("UPDATE evidence_report_sources SET payload=? WHERE note_id=?",
                              (report_index.pack_portable(dates,kinds,refs[:-1]),self.report))
        existing=report_index.refs(self.b.db,self.report,SCOPE)
        self.assertEqual(existing,refs[:-1])
        self.assertFalse(self.preview({"reports"}).ready)
        with self.assertRaisesRegex(ValueError,"conflict"):
            self.restore({"reports"})
        self.assertEqual(self.restore({"projects"}),0)
        self.assertEqual(report_index.refs(self.b.db,self.report,SCOPE),existing)
        # Divergent report parent must now stop even projects-only restores.
        with self.b.db:
            self.b.db.execute("UPDATE notes SET body=body||? WHERE id=?",("复核报告",self.report))
            note=self.b.db.execute("SELECT * FROM notes WHERE id=?",(self.report,)).fetchone()
            self.b.db.execute("UPDATE evidence_report_sources SET note_revision=? WHERE note_id=?",
                              (report_index._hash(note),self.report))
        before=self.b.db.serialize()
        for choice in ({"projects"},{"reports"},{"tasks"}):
            plan=self.preview(choice)
            self.assertEqual(plan.protected_notes,1)
            self.assertFalse(plan.ready)
            with self.assertRaisesRegex(ValueError,"conflict"):
                self.restore(choice,confirmed=plan)
            self.assertEqual(self.b.db.serialize(),before)
        self.assertEqual(report_index.refs(self.b.db,self.report,SCOPE),existing)

    def test_persistent_target_and_page_block_before_confirmation(self):
        root=self.root/"indexed-target"
        root.mkdir()
        self.b=Vault(root)
        self.save()
        self.restore()
        task=tasks.transition(self.b,self.t.uid,2,"open")
        history=tasks.history(self.b.db,task.uid)
        original=self.b.path.read_bytes()
        app=QApplication.instance() or QApplication([])
        host=Mock(store=self.b,sync_page=Mock(),mcp_access=Mock(),auto_start=Mock())
        page=archive.ArchivePage(host)
        self.addCleanup(page.close)
        page.memory_checks["projects"].setChecked(True)
        page.path.setText(str(self.root))
        page.secret.setText(PASSWORD)
        with patch("archive_page.windows.unlocked",return_value=True), \
                patch.object(QMessageBox,"question",return_value=QMessageBox.Yes) as confirm:
            page.restore()
        confirm.assert_not_called()
        host.stop.assert_not_called()
        self.assertIn("冲突",page.status.text())
        self.assertIn("即使未勾选",page.status.text())
        self.assertEqual(self.b.path.read_bytes(),original)
        self.b.db.close()
        with closing(Vault(root).db) as db:
            self.assertEqual(tasks.load(db,task.uid).task,task)
            self.assertEqual(tasks.history(db,task.uid),history)
        target=Vault(root)
        try:
            final=tasks.transition(target,task.uid,3,"done")
            self.assertEqual(final.revision,4)
        finally:
            target.db.close()
        with closing(Vault(root).db) as db:
            self.assertEqual(tasks.load(db,task.uid).task,final)
            self.assertEqual(len(tasks.history(db,task.uid)),4)

    def test_changed_archive_after_preview_and_wrong_password(self):
        self.save()
        review=self.preview(); before=self.b.db.serialize()
        with self.assertRaises(InvalidTag):
            archive.preview(self.b,self.root,"wrong-synthetic-secret",memory_options=OPTIONS)
        with self.a.db:
            self.a.db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",("new-entry",DAY,"13:00","合成","内容"))
        self.save()
        with self.assertRaisesRegex(ValueError,"preview changed"):
            self.restore(confirmed=review)
        self.assertEqual(self.b.db.serialize(),before)

    def test_ciphertext_tampering_and_format_domain(self):
        self.save()
        path=self.root/archive.filename(memory_options=OPTIONS)
        ciphertext=path.read_bytes()
        for value in ("rejected-label-test-sentinel","source-1",self.t.uid,"已复核"):
            self.assertNotIn(value.encode(),ciphertext)
        plain=self.root/archive.filename()
        plain.write_bytes(ciphertext)
        with self.assertRaises(InvalidTag):
            archive.preview(self.b,self.root,PASSWORD)
        with closing(sqlite3.connect(path)) as disk,disk:
            i,blob=disk.execute("SELECT i,data FROM blocks LIMIT 1").fetchone()
            disk.execute("UPDATE blocks SET data=? WHERE i=?",(blob[:-1]+bytes([blob[-1]^1]),i))
        before=self.b.db.serialize()
        with self.assertRaises(InvalidTag):
            self.restore()
        self.assertEqual(self.b.db.serialize(),before)

    def test_failed_target_flush_preserves_old_ciphertext_and_memory(self):
        root=self.root/"target"
        root.mkdir()
        self.b=Vault(root)
        self.addCleanup(self.b.db.close)
        self.b.set(sync_devices={"local-pair":{"name":"synthetic"}})
        self.b.flush()
        self.save()
        before=self.b.db.serialize()
        old=self.b.path.read_bytes()
        # Simulate target-volume disappearance at the single durable file publish.
        with patch.object(self.b,"flush",side_effect=OSError("synthetic drive interrupted")):
            with self.assertRaises(OSError):
                self.restore()
        self.assertEqual(before,self.b.db.serialize())
        self.assertEqual(old,self.b.path.read_bytes())
        self.assertGreater(self.restore(),0)
        with closing(Vault(root).db) as reopened:
            self.assertEqual(tasks.load(reopened,self.t.uid).task.state,"done")

    @patch("archive_page.windows.unlocked", return_value=True)
    def test_actual_page_option_preview_cancel_and_restore(self,_unlocked):
        app=QApplication.instance() or QApplication([])
        self.save()
        host=Mock(store=self.b,sync_page=Mock(),mcp_access=Mock(),auto_start=Mock())
        page=archive.ArchivePage(host)
        self.addCleanup(page.close)
        page.resize(900,640)
        page.show()
        app.processEvents()
        self.assertEqual(page.memory_options(),frozenset())
        for key in OPTIONS:
            page.memory_checks[key].setChecked(True)
        self.assertIn("Memory-v1",page.heading.text())
        page.path.setText(str(self.root))
        page.secret.setText(PASSWORD)
        original=self.b.db.serialize()
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No):
            page.restore()
        self.assertEqual(self.b.db.serialize(),original)
        self.assertIn("取消",page.status.text())
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            page.restore()
        self.assertEqual(tasks.load(self.b.db,self.t.uid).task.state,"done")
        host.sync_page.stop.assert_called_once()
        host.sync_page.reset_after_restore.assert_called_once()
        host.mcp_access.stop.assert_called_once()
        host.memory_page.lock.assert_called_once()
        self.assertIn("重新配对",page.status.text())


class PortableRecording(unittest.TestCase):
    """Real B service applies the exact clip identity inside the D transaction."""
    def setUp(self):
        import hashlib
        from audio_segments import Segment, save, source
        from media_sync import Media
        from test_media import synthetic
        from vault import protect
        import hub
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.a,self.b=self.make_vault("source"),self.make_vault("target")
        self.raw=synthetic(16000)
        self.digest=hashlib.sha256(self.raw).hexdigest()
        event=dict(hub.demo(TODAY)[6],id=self.digest)
        event["data"].update(duration_ms=2000,transcript="")
        event["end"]=(datetime.fromisoformat(event["start"])+timedelta(milliseconds=2000)).isoformat()
        row=hub.validate(event)
        self.uid=row[0]
        hub.commit(self.a.db,[row])
        with self.a.db:
            self.a.db.execute("INSERT INTO media_links VALUES(?,?,?)",(self.uid,self.digest,".wav"))
        clip=Media(self.a).clip(self.digest)
        clip.parent.mkdir()
        clip.write_bytes(protect(self.raw))
        save(self.a,source(self.a.db,(self.uid,)),(Segment(0,1000,"已校对的合成句",True),
                                                  Segment(1300,1800,"不得恢复待核稿",False)))

    def make_vault(self,name):
        folder=self.root/name
        folder.mkdir()
        v=Vault(folder)
        self.addCleanup(v.db.close)
        return v

    def save(self,media):
        return archive.backup(self.a,self.root,PASSWORD,include_audio=media,memory_options={"segments"})

    def restore(self,media,plan=None):
        return archive.backup(self.b,self.root,PASSWORD,restore=True,include_audio=media,
                              memory_options={"segments"},confirmed=plan)[0]

    def test_checked_segments_and_audio_atomic_roundtrip(self):
        from audio_segments import get, source
        from media_sync import Media
        self.save(True)
        p=archive.preview(self.b,self.root,PASSWORD,True,memory_options={"segments"})
        self.assertEqual(p.memory_unavailable,0)
        self.assertGreater(archive.rehearse(self.root,PASSWORD,include_audio=True,memory_options={"segments"})[0],0)
        self.restore(True,p)
        self.assertEqual(Media(self.b).read(self.digest),self.raw)
        src=source(self.b.db,(self.uid,))
        self.assertEqual([(x.start_ms,x.end_ms,x.text) for x in get(self.b.db,src).segments],
                         [(0,1000,"已校对的合成句")])
        self.assertEqual(self.restore(True),0)

    def test_segments_restore_when_ordinary_rows_are_already_identical(self):
        from audio_segments import get, source
        archive.backup(self.a,self.root,PASSWORD,include_audio=True)
        archive.backup(self.b,self.root,PASSWORD,restore=True,include_audio=True)
        self.save(True)
        self.assertEqual(self.restore(True),1)
        self.assertEqual(get(self.b.db,source(self.b.db,(self.uid,))).segments[0].text,
                         "已校对的合成句")
        self.assertEqual(self.restore(True),0)

    def test_no_link_no_body_even_if_target_has_identical_audio(self):
        from audio_segments import get, source
        from media_sync import Media
        self.save(False)
        # Provide an identical target-only media link and actual original; the
        # incomplete portable archive must not silently bind its draft to it.
        clip=Media(self.b).clip(self.digest)
        clip.parent.mkdir()
        clip.write_bytes(Media(self.a).clip(self.digest).read_bytes())
        with self.b.db:
            self.b.db.execute("INSERT INTO hub_events VALUES(?,?,?,?,?,?)",
                              tuple(self.a.db.execute("SELECT * FROM hub_events").fetchone()))
            self.b.db.execute("INSERT INTO media_links VALUES(?,?,?)",(self.uid,self.digest,".wav"))
        p=archive.preview(self.b,self.root,PASSWORD,memory_options={"segments"})
        self.assertEqual(p.memory_unavailable,1)
        self.restore(False,p)
        self.assertIsNone(get(self.b.db,source(self.b.db,(self.uid,))))

    def test_segment_conflict_and_media_failure_do_not_write_target(self):
        from audio_segments import Segment, get, save, source
        from media_sync import Media
        self.save(True)
        before=self.b.db.serialize(); disk=self.b.path.read_bytes()
        with patch.object(self.b,"flush",side_effect=OSError("simulated disconnect")):
            with self.assertRaises(OSError):
                self.restore(True)
        self.assertEqual((self.b.db.serialize(),self.b.path.read_bytes()),(before,disk))
        self.assertFalse(Media(self.b).clip(self.digest).exists())
        self.restore(True)
        src=source(self.b.db,(self.uid,))
        save(self.b,src,[Segment(0,1000,"目标已校对",True)],expected=get(self.b.db,src).revision)
        original=self.b.path.read_bytes()
        p=archive.preview(self.b,self.root,PASSWORD,True,memory_options={"segments"})
        self.assertFalse(p.ready)
        self.assertGreater(p.conflicts,0)
        with self.assertRaises(ValueError):
            self.restore(True,p)
        self.assertEqual(self.b.path.read_bytes(),original)
        self.assertEqual(get(self.b.db,src).segments[0].text,"目标已校对")
