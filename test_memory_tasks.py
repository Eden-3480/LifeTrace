"""Beta task/decision state and evidence tests; synthetic SQLite only."""
from dataclasses import replace
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog
from activity import Store
import archive_page
import knowledge as kb
import memory
import memory_tasks as tasks
import retention
from tasks_page import TasksPage, Editor, SourcePicker


class TaskData(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.day=date.today().isoformat()
        memory.note(self.db,"合成纪要","确认先做测试，再处理发布。")
        self.hit=kb.search(self.db,"今天 “先做测试”",{"notes"}).hits[0]
        self.ref=tasks.reference(self.db,self.hit)
        self.draft=tasks.Draft("独立待办","手工记录详细内容","星桥",("小王","小陈"),(self.ref,))

    def test_read_only_legacy_and_state_history(self):
        n=self.db.total_changes
        self.assertEqual(tasks.search(self.db,self.day,self.day),[])
        self.assertEqual(self.db.total_changes,n)
        task=tasks.create(self.store,"task",self.draft)
        self.assertEqual(task.state,"open")
        self.assertEqual(tasks.search(self.db,self.day,self.day,"小王")[0].task,task)
        done=tasks.transition(self.store,task.uid,1,"done")
        with self.assertRaisesRegex(ValueError,"已变化"):
            tasks.transition(self.store,task.uid,1,"open")
        opened=tasks.transition(self.store,task.uid,2,"open")
        revised=tasks.revise(self.store,task.uid,3,tasks.Draft("修订标题","更新","星桥",("小王",),(self.ref,)))
        self.assertEqual(revised.revision,4)
        self.assertEqual([h.state for h in tasks.history(self.db,task.uid)],["open","open","done","open"])
        self.assertEqual(tasks.history(self.db,task.uid)[-1].draft.title,"独立待办")
        self.assertIn("用户手工确认",tasks.load(self.db,task.uid).body)
        self.assertEqual(tasks.search(self.db,self.day,self.day,state="done"),[])
        # Derived task snapshots must not enter ordinary original-note QA.
        self.assertFalse(kb.search(self.db,"今天 “修订标题”",{"notes"}).hits)

    def test_decision_and_source_invalidated(self):
        d=tasks.create(self.store,"decision",self.draft)
        self.assertEqual(d.state,"active")
        with self.db:
            self.db.execute("UPDATE notes SET body='modified source text' WHERE id=?",self.ref.key)
        stale=tasks.resolve(self.db,self.ref)
        self.assertIsNone(stale.item)
        self.assertNotIn("modified",stale.body)
        # Historical confirmation remains explicit even if the supporting original is invalid.
        superseded=tasks.transition(self.store,d.uid,1,"superseded")
        self.assertEqual(superseded.state,"superseded")
        with self.assertRaises(ValueError):
            tasks.revise(self.store,d.uid,2,self.draft)
        revised=tasks.revise(self.store,d.uid,2,tasks.Draft("新决定","手工说明新决定"))
        self.assertEqual(revised.revision,3)
        active=tasks.transition(self.store,d.uid,3,"active")
        self.assertEqual(active.state,"active")
        with self.db:
            self.db.execute("DELETE FROM notes WHERE id=?",self.ref.key)
        self.assertIsNone(tasks.resolve(self.db,self.ref).item)

    def test_flush_failure_rolls_back_new_or_existing(self):
        with patch.object(self.store,"flush",side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                tasks.create(self.store,"task",self.draft)
        self.assertFalse(tasks.search(self.db,self.day,self.day))
        t=tasks.create(self.store,"task",self.draft)
        with patch.object(self.store,"flush",side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                tasks.transition(self.store,t.uid,1,"done")
        self.assertEqual(tasks.load(self.db,t.uid).task,t)
        self.assertEqual(len(tasks.history(self.db,t.uid)),1)

    def test_note_retention_and_old_snapshot_archive(self):
        t=tasks.create(self.store,"task",self.draft)
        other=Store(":memory:")
        self.addCleanup(other.db.close)
        with tempfile.TemporaryDirectory() as folder:
            archive_page.backup(self.store,Path(folder),"synthetic-test-passphrase")
            archive_page.backup(other,Path(folder),"synthetic-test-passphrase",restore=True)
        v=tasks.load(other.db,t.uid)
        self.assertIsNone(v.task)
        self.assertIn("无本机",v.status)
        self.assertIn("待完成",v.body)
        with self.db:
            retention.prune(self.db,{"notes":1},date.today()+timedelta(days=1))
        self.assertIsNone(tasks.load(self.db,t.uid))
        self.assertEqual(self.db.execute("SELECT count(*) FROM memory_task_items").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM memory_task_history").fetchone()[0],0)

    def test_report_task_matches_legacy_initial_draft_until_retained_note_expires(self):
        quote="待办：先做测试"
        initial=tasks.Draft(quote,quote,refs=(self.ref,))
        yesterday=(date.today()-timedelta(days=1)).isoformat()
        # Simulate a task saved by the first v2.1 candidate with no new index.
        legacy=tasks.create(self.store,"task",initial,yesterday)
        revised=tasks.revise(self.store,legacy.uid,legacy.revision,tasks.Draft("修订标题","保留用户修改"))
        done=tasks.transition(self.store,revised.uid,revised.revision,"done")
        # The note wall-clock interpretation can change across time zones;
        # a matching key, revision and quote still identify the same candidate.
        translated=replace(self.ref,end=self.ref.end+timedelta(hours=1))
        self.assertEqual(tasks.report_task(self.db,translated,quote).task,done)
        before=self.db.total_changes
        with patch.object(self.store,"flush") as flush:
            view,created=tasks.create_report_task(self.store,translated,quote)
            flush.assert_not_called()
        self.assertFalse(created)
        self.assertEqual(view.task,done)
        self.assertEqual(self.db.total_changes,before)
        another,new=tasks.create_report_task(self.store,self.ref,"待办：再做一项")
        self.assertTrue(new)
        self.assertNotEqual(another.uid,done.uid)
        with self.db:
            retention.prune(self.db,{"notes":1},date.today())
        self.assertIsNone(tasks.load(self.db,legacy.uid))
        self.assertIsNone(tasks.report_task(self.db,self.ref,quote))
        recreated,created=tasks.create_report_task(self.store,self.ref,quote)
        self.assertTrue(created)
        self.assertNotEqual(recreated.uid,legacy.uid)

    def test_report_task_archive_restores_snapshot_not_dedupe_history(self):
        quote="待办：先做测试"
        task,created=tasks.create_report_task(self.store,self.ref,quote)
        self.assertTrue(created)
        other=Store(":memory:")
        self.addCleanup(other.db.close)
        with tempfile.TemporaryDirectory() as folder:
            archive_page.backup(self.store,Path(folder),"synthetic-test-passphrase")
            archive_page.backup(other,Path(folder),"synthetic-test-passphrase",restore=True)
        self.assertIsNone(tasks.load(other.db,task.uid).task)
        self.assertIsNone(tasks.report_task(other.db,self.ref,quote))
        self.assertIsNone(other.db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name=?",(tasks.HISTORY,)).fetchone())

    @unittest.skipUnless(os.name=="nt","Windows DPAPI")
    def test_report_task_failed_flush_and_vault_reopen(self):
        from vault import Vault
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            store=Vault(path)
            try:
                memory.note(store.db,"合成源","待办：复查交付")
                store.flush()
                hit=kb.search(store.db,"今天 “复查交付”",{"notes"}).hits[0]
                ref=tasks.reference(store.db,hit)
                quote="待办：复查交付"
                snapshot=store.path.read_bytes()
                with patch.object(store,"flush",side_effect=OSError("synthetic failure")):
                    with self.assertRaises(OSError):
                        tasks.create_report_task(store,ref,quote)
                self.assertEqual(store.path.read_bytes(),snapshot)
                self.assertIsNone(tasks.report_task(store.db,ref,quote))
                task,created=tasks.create_report_task(store,ref,quote)
                self.assertTrue(created)
            finally:
                store.db.close()
            reopened=Vault(path)
            try:
                match,created=tasks.create_report_task(reopened,ref,quote)
                self.assertFalse(created)
                self.assertEqual(match.task,task)
                self.assertEqual(len(tasks.history(reopened.db,task.uid)),1)
            finally:
                reopened.db.close()

    def test_corrupt_history_refuses_edit(self):
        t=tasks.create(self.store,"task",self.draft)
        with self.db:
            self.db.execute("UPDATE memory_task_history SET payload='invalid' WHERE note_id=?",(t.uid,))
        with self.assertRaisesRegex(ValueError,"历史不可读"):
            tasks.history(self.db,t.uid)
        with self.assertRaisesRegex(ValueError,"历史不可读"):
            tasks.transition(self.store,t.uid,1,"done")
        self.assertEqual(tasks.load(self.db,t.uid).task,t)

    def test_external_note_edit_invalidates_task_state(self):
        t=tasks.create(self.store,"task",self.draft)
        with self.db:
            self.db.execute("UPDATE notes SET body='manual note edit' WHERE id=?",(t.uid,))
        self.assertIsNone(tasks.load(self.db,t.uid).task)
        with self.assertRaises(ValueError):
            tasks.transition(self.store,t.uid,1,"done")
        self.assertEqual(tasks.history(self.db,t.uid),())
        self.assertEqual(tasks.search(self.db,self.day,self.day,state="open"),[])

    @unittest.skipUnless(os.name=="nt","Windows DPAPI")
    def test_vault_compatibility_reopen(self):
        from vault import Vault
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            old=Vault(path)
            memory.note(old.db,"源","合成内容")
            old.flush()
            old.db.close()
            newer=Vault(path)
            self.assertEqual(tasks.search(newer.db,self.day,self.day),[])
            t=tasks.create(newer,"decision",tasks.Draft("新决定","合成记录"))
            tasks.transition(newer,t.uid,1,"superseded")
            newer.db.close()
            reopened=Vault(path)
            try:
                self.assertEqual(tasks.load(reopened.db,t.uid).task.state,"superseded")
                self.assertEqual(len(tasks.history(reopened.db,t.uid)),2)
            finally:
                reopened.db.close()


class TaskQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.store=Store(":memory:")
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.host=SimpleNamespace(store=self.store,confirm=Mock(return_value=True))
        self.page=TasksPage(self.host)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.lock)

    def fill(self,title):
        dialog=QApplication.activeModalWidget()
        self.assertIsInstance(dialog,Editor)
        dialog.title.setText(title)
        dialog.detail.setPlainText("用户手工内容")
        dialog.ready()

    def test_actual_creation_cancel_and_state(self):
        self.host.confirm.return_value=False
        QTimer.singleShot(0,lambda:self.fill("不保存"))
        self.page.create("task")
        self.assertFalse(tasks.search(self.db,date.today().isoformat(),date.today().isoformat()))
        self.host.confirm.return_value=True
        QTimer.singleShot(0,lambda:self.fill("保存待办"))
        self.page.create("task")
        self.assertIn("保存待办",self.page.detail.toPlainText())
        uid=self.page.current.uid
        self.page.transition()
        self.assertIn("已完成",self.page.detail.toPlainText())
        self.page.transition()
        self.assertIn("待完成",self.page.detail.toPlainText())
        self.page.versions.setCurrentIndex(1)
        self.assertIn("已完成",self.page.history_detail.toPlainText())
        self.assertEqual(len(tasks.history(self.db,uid)),3)
        self.page.lock()
        self.assertFalse(self.page.detail.toPlainText()+self.page.history_detail.toPlainText())

    def test_source_picker_explicit_and_invalidated_ui(self):
        memory.note(self.db,"原文","合成引用内容")
        d=SourcePicker(self.page,self.db)
        self.addCleanup(d.deleteLater)
        d.question.setText("今天 “合成引用内容”")
        d.search()
        self.assertIn("合成引用内容",d.detail.toPlainText())
        d.select()
        self.assertEqual(d.result(),QDialog.Accepted)
        t=tasks.create(self.store,"task",tasks.Draft("记忆条目",refs=d.refs))
        self.page.search(select=t.uid)
        self.page.sources.setCurrentRow(0)
        self.assertIn("合成引用内容",self.page.original.toPlainText())
        with self.db:
            self.db.execute("DELETE FROM notes WHERE id=?",d.refs[0].key)
        self.page.reload()
        self.assertIn("已删除",self.page.original.toPlainText())
        self.assertNotIn("合成引用内容",self.page.original.toPlainText())
        self.assertTrue(self.page.detail.toPlainText())

    def test_missing_history_disables_ui_mutation(self):
        t=tasks.create(self.store,"task",tasks.Draft("当前记录"))
        self.page.search(select=t.uid)
        with self.db:
            self.db.execute("DELETE FROM memory_task_history WHERE note_id=?",(t.uid,))
        self.page.reload()
        self.assertFalse(self.page.edit.isEnabled() or self.page.state_change.isEnabled())
        self.assertIn("当前记录",self.page.detail.toPlainText())
        self.assertIn("历史不可读",self.page.notice.text())

    def test_version_shows_its_own_sources_and_invalidates_changed_original(self):
        memory.note(self.db,"最初原文","旧版引用内容")
        memory.note(self.db,"补充原文","新版引用内容")
        hits=kb.search(self.db,"今天",{"notes"}).hits
        refs={hit.title:tasks.reference(self.db,hit) for hit in hits}
        old=refs["最初原文"]
        current=refs["补充原文"]
        task=tasks.create(self.store,"decision",tasks.Draft("合成决定",refs=(old,)))
        task=tasks.revise(self.store,task.uid,task.revision,tasks.Draft("合成决定",refs=(current,)))
        self.page.search(select=task.uid)
        self.page.history_sources.setCurrentIndex(1)
        self.assertIn("新版引用内容",self.page.history_original.toPlainText())
        self.page.versions.setCurrentIndex(1)
        self.assertFalse(self.page.history_original.toPlainText())
        self.page.history_sources.setCurrentIndex(1)
        self.assertIn("旧版引用内容",self.page.history_original.toPlainText())
        with self.db:
            self.db.execute("UPDATE notes SET body=? WHERE id=?",("不同的新内容",*old.key))
        self.page.reload()
        self.assertIn("已修改",self.page.history_original.toPlainText())
        self.assertNotIn("不同的新内容",self.page.history_original.toPlainText())
        self.assertIn("现行",self.page.history_detail.toPlainText())
        self.page.lock()
        self.assertFalse(self.page.history_original.toPlainText())
        self.assertFalse(self.page.history_sources.isEnabled())

    def test_text_budget_stops_without_partial_data(self):
        memory.note(self.db,"合成","一"*20)
        with patch.object(kb,"SCAN_TEXT_LIMIT",10):
            with self.assertRaisesRegex(ValueError,"检索预算"):
                kb.search(self.db,"今天",{"notes"})

    def test_lock_while_editor_open_discards(self):
        def lock():
            self.page.dialog.title.setText("不应保存")
            self.page.lock()
        QTimer.singleShot(0,lock)
        self.page.create("task")
        self.host.confirm.assert_not_called()
        self.assertFalse(self.db.execute("SELECT 1 FROM notes").fetchone())
