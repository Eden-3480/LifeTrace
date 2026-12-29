import os
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from datetime import date,datetime,timedelta,timezone
import json
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
import activity
import evidence_report as e
import evidence_report_page as ui
import evidence_report_sources as es
import hub
import memory
import memory_tasks as tasks

class ReportTests(unittest.TestCase):
    def setUp(self):
        self.store=activity.Store(":memory:")
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.z=timezone(timedelta(hours=8))
        self.a=datetime(2025,12,31,23,50,tzinfo=self.z)
        self.store.save("pc","editor",int(self.a.timestamp()),int((self.a+timedelta(minutes=15)).timestamp()),480)
        for k,i,x,y,data in (
            ("phone","p",10,20,{"app":"Mobile"}),
            ("bill","secret",10,10,{"direction":"expense","amount_fen":58327,"merchant":"CANARY","currency":"CNY","category":"tagCANARY"}),
            ("audio","a",0,20,{"title":"会议录音","transcript":"待办：检查会议记录。","duration_ms":1200000,"path":"C:/private/raw.wav"})):
            row=hub.validate(dict(v=1,kind=k,source="mock",device="mock",id=i,
                    start=(self.a+timedelta(minutes=x)).isoformat(),end=(self.a+timedelta(minutes=y)).isoformat(),data=data),local_audio=True)
            hub.commit(self.db,[row])
            self.assertEqual(hub.commit(self.db,[row]),0)
        memory.note(self.db,"#会议 备忘","待办：核对会议记录。",self.a)
        self.scope=e.Scope(date(2025,12,31),date(2026,1,1),frozenset(("local","phone","notes","audio")),frozenset(("audio",)),self.z)

    def test_cross_year_union_and_scope(self):
        count=self.db.total_changes
        report=e.build(self.db,self.scope)
        self.assertEqual([x[1:] for x in report.totals],[(600,0,0,600),(300,600,300,600)])
        self.assertEqual(sum(r[1] for r in report.totals),900)
        self.assertEqual(sum(r[-1] for r in report.totals),1200)
        self.assertEqual(len(report.records),4)
        self.assertNotIn("CANARY",report.text())
        self.assertNotIn("58327",report.text())
        self.assertNotIn("private",report.text())
        self.assertEqual(count,self.db.total_changes)
        self.assertTrue(report.valid(self.db,self.scope))
        self.db.execute("UPDATE notes SET body='changed'")
        self.assertFalse(report.valid(self.db,self.scope))
        self.assertTrue(any(report.read(self.db,i+1,self.scope) is None for i,x in enumerate(report.records) if x.ref.kind=="notes"))
        with self.assertRaises(ValueError):
            e.build(self.db,e.Scope(self.scope.first,self.scope.last,frozenset(("bill",)),frozenset()))

    def test_partial_reports_and_saved_reference_never_reveal_outside_range(self):
        raw=hub.validate(dict(v=1,kind="phone",source="mock",device="mock",id="partial",start=self.a.isoformat(),
              end=(self.a+timedelta(minutes=20)).isoformat(),data={"app":"OUTSIDE-PHONE"}))
        hub.commit(self.db,[raw])
        self.store.set(days=0)
        for day in (self.scope.first,self.scope.last):
            scope=e.Scope(day,day,frozenset(("audio","phone")),frozenset(("audio",)),self.z)
            report=e.build(self.db,scope)
            self.assertNotIn("检查会议记录",report.text())
            self.assertNotIn("OUTSIDE-PHONE",report.text())
            self.assertNotIn("会议录音",report.text())
            self.assertFalse(report.candidates)
            for i,record in enumerate(report.records,1):
                if record.ref.kind=="audio" or "跨越授权边界" in record.excerpt:
                    self.assertIn("跨越授权边界",report.read(self.db,i,scope))
                    self.assertNotIn("检查会议记录",report.read(self.db,i,scope))
            url="https://api.openai.com/v1/chat/completions"
            body=e.proposal(report,url,"mock")
            self.assertNotIn("检查会议记录".encode(),body)
            self.assertNotIn(b"OUTSIDE-PHONE",body)
            audio=next(i+1 for i,r in enumerate(report.records) if r.ref.kind=="audio")
            bad={"choices":[{"message":{"content":json.dumps({"order":[{"id":audio,"quote":"检查会议记录"}]})}}]}
            with self.assertRaises(ValueError):e.validate_response(report,url,bad)
            uid=es.save(self.store,report,scope,report.text())
            refs=es.refs(self.db,uid,scope)
            self.assertTrue(refs)
            self.assertTrue(all("检查会议记录" not in e.read_reference(self.db,ref,scope) for ref in refs))

    def test_mock_schema_and_three_providers(self):
        report=e.build(self.db,self.scope)
        result={"order":[{"id":i+1,"quote":r.excerpt[:8]} for i,r in enumerate(report.records)]}
        for url in ("https://api.openai.com/v1/chat/completions","https://api.deepseek.com/chat/completions","http://127.0.0.1:11434/api/chat"):
            body=e.proposal(report,url,"mock")
            self.assertNotIn(b"CANARY",body)
            self.assertNotIn(b"58327",body)
            msg={"content":json.dumps(result)}
            wrapped={"choices":[{"message":msg}]} if url.startswith("https:") else {"message":msg}
            self.assertEqual(e.validate_response(report,url,wrapped),(1,2,3,4))
            bad={"order":[{"id":1,"quote":"fake1234"}]}
            msg["content"]=json.dumps(bad)
            with self.assertRaises(ValueError):e.validate_response(report,url,wrapped)
            msg["content"]=json.dumps({"order":result["order"],"claim":"未通过变通过"})
            with self.assertRaises(ValueError):e.validate_response(report,url,wrapped)

    def test_empty_and_save_index(self):
        scope=e.Scope(date.today(),date.today(),frozenset(("notes",)),frozenset())
        self.assertFalse(e.build(self.db,scope).records)
        memory.note(self.db,"today","待办：核对报告。",datetime.now())
        report=e.build(self.db,scope)
        uid=es.save(self.store,report,scope,report.text())
        self.assertEqual(uid,es.save(self.store,report,scope,report.text()))
        self.assertEqual(len(es.refs(self.db,uid,scope)),1)
        revoked=e.Scope(date.today(),date.today(),frozenset(("local",)),frozenset())
        self.assertFalse(es.refs(self.db,uid,revoked))

class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.store=activity.Store(":memory:")
        self.addCleanup(self.store.db.close)
        memory.note(self.store.db,"会议","待办：核对会议记录。",datetime.now())
        self.host=SimpleNamespace(store=self.store,confirm=Mock(return_value=True))
        self.p=ui.EvidenceReportPage(self.host)
        self.addCleanup(self.p.deleteLater)
        self.p.sources["local"].setChecked(False)
        self.p.sources["notes"].setChecked(True)

    @patch("evidence_report_page.windows.unlocked",return_value=True)
    @patch("evidence_report_page.ai.request_model")
    def test_preview_cancel_send_save_lock(self,request,unlocked):
        p=self.p
        p.generate()
        p.mode.setCurrentText("GPT 问答")
        p.key.setText("fake")
        p.preview()
        self.assertTrue(p.pending)
        self.assertNotIn("fake",p.output.toPlainText())
        self.host.confirm.return_value=False
        p.submit()
        request.assert_not_called()
        self.host.confirm.return_value=True
        p.preview()
        raw=p.pending[1]
        request.return_value={"choices":[{"message":{"content":json.dumps({"order":[{"id":1,"quote":"核对会议记录"}]})}}]}
        p.submit()
        p.submit()
        out=p.job[0]
        result=out.get(timeout=3)
        out.put(result)
        p.poll()
        request.assert_called_once()
        self.assertEqual(request.call_args.args[1],raw)
        self.assertEqual(p.enhanced,(1,))
        p.read()
        self.assertIn("核对会议记录",p.original.toPlainText())
        p.save()
        p.create()
        before=self.store.db.execute("SELECT count(*) FROM notes").fetchone()[0]
        p.create()
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM notes").fetchone()[0],before)
        p.lock()
        self.assertEqual(p.output.toPlainText(),"")
        self.assertEqual(p.original.toPlainText(),"")
        self.assertIsNone(p.report)

    @patch("evidence_report_page.windows.unlocked",return_value=True)
    def test_regenerate_reuses_existing_task_without_resetting_state(self,unlocked):
        p=self.p
        p.generate()
        p.create()
        rows=lambda:[row[0] for row in self.store.db.execute(
            "SELECT id FROM notes WHERE title LIKE ?",(tasks.PREFIX+"%",))]
        uid=rows()[0]
        saved=tasks.transition(self.store,uid,1,"done")
        p.generate()
        self.host.confirm.reset_mock()
        p.create()
        self.assertEqual(rows(),[uid])
        self.assertEqual(tasks.load(self.store.db,uid).task,saved)
        self.assertEqual(len(tasks.history(self.store.db,uid)),2)
        self.host.confirm.assert_not_called()
        self.assertIn("待办与决策",p.status.text())
        self.assertIn("已完成",p.status.text())

    @patch("evidence_report_page.windows.unlocked",return_value=True)
    def test_report_task_distinguishes_same_title_source_and_revision(self,unlocked):
        p=self.p
        memory.note(self.store.db,"会议","待办：核对会议记录。",datetime.now())
        p.generate()
        self.assertEqual(p.action.count(),2)
        for i in range(2):
            p.action.setCurrentIndex(i)
            p.create()
        read_ids=lambda:{row[0] for row in self.store.db.execute(
            "SELECT id FROM notes WHERE title LIKE ?",(tasks.PREFIX+"%",))}
        first_ids=read_ids()
        self.assertEqual(len(first_ids),2)
        seen_refs={tasks.load(self.store.db,uid).task.draft.refs[0].key for uid in first_ids}
        self.assertEqual(len(seen_refs),2)
        changed_key=p.report.records[0].ref.key
        with self.store.db:
            self.store.db.execute("UPDATE notes SET body=body || ? WHERE id=?",("\n新的原始内容",*changed_key))
        p.create()
        self.assertEqual(read_ids(),first_ids)
        p.generate()
        p.action.setCurrentIndex(0)
        self.assertEqual(p.report.records[0].ref.key,changed_key)
        p.create()
        newer_ids=read_ids()-first_ids
        self.assertEqual(len(newer_ids),1)
        current=tasks.load(self.store.db,newer_ids.pop()).task.draft.refs[0]
        self.assertEqual(current.key,changed_key)
        previous=next(tasks.load(self.store.db,uid).task.draft.refs[0] for uid in first_ids
                      if tasks.load(self.store.db,uid).task.draft.refs[0].key==changed_key)
        self.assertNotEqual(current.revision,previous.revision)

    @patch("evidence_report_page.windows.unlocked",return_value=True)
    def test_report_task_confirmation_does_not_outlive_revocation_or_lock(self,unlocked):
        p=self.p
        for lock in (False,True):
            with self.subTest(lock=lock):
                p.sources["notes"].setChecked(True)
                unlocked.return_value=True
                p.generate()

                def confirm(*_):
                    if lock:
                        unlocked.return_value=False
                    else:
                        p.sources["notes"].setChecked(False)
                    return True

                self.host.confirm.reset_mock()
                self.host.confirm.side_effect=confirm
                p.create()
                self.host.confirm.assert_called_once()
                self.assertIsNone(p.report)
                self.assertEqual(p.original.toPlainText(),"")
                self.assertIsNone(self.store.db.execute(
                    "SELECT 1 FROM notes WHERE title LIKE ?",(tasks.PREFIX+"%",)).fetchone())

    @patch("evidence_report_page.windows.unlocked",return_value=True)
    @patch("evidence_report_page.ai.request_model")
    def test_all_provider_calls_and_discard_stale(self,request,unlocked):
        p=self.p
        for mode in ("GPT 问答","DeepSeek 问答","Ollama 问答"):
            p.generate()
            p.mode.setCurrentText(mode)
            p.key.setText("fake" if not mode.startswith("Ollama") else "")
            p.preview()
            url,raw=p.pending
            msg={"content":json.dumps({"order":[{"id":1,"quote":"核对会议记录"}]})}
            request.return_value={"choices":[{"message":msg}]} if url.startswith("https:") else {"message":msg}
            p.submit()
            out=p.job[0]
            result=out.get(timeout=3)
            out.put(result)
            self.assertEqual(request.call_args.args[:2],(url,raw))
            p.lock()
            p.poll()
            self.assertIsNone(p.report)
            self.assertEqual(p.output.toPlainText(),"")
        self.assertEqual(request.call_count,3)

    @patch("evidence_report_page.windows.unlocked",return_value=True)
    @patch("evidence_report_page.ai.request_model")
    def test_source_change_before_send_and_saved_references(self,request,unlocked):
        p=self.p
        p.generate()
        p.save()
        p.list_saved()
        self.assertEqual(p.saved.count(),1)
        p.load_saved()
        p.read()
        self.assertIn("核对会议记录",p.original.toPlainText())
        self.store.db.execute("UPDATE notes SET body='edited' WHERE title='会议'")
        p.read()
        self.assertIn("失效",p.original.toPlainText())
        p.generate()
        p.mode.setCurrentText("GPT 问答")
        p.key.setText("fake")
        p.preview()
        self.store.db.execute("UPDATE notes SET body='edited again' WHERE title='会议'")
        p.submit()
        request.assert_not_called()


    @patch("evidence_report_page.windows.unlocked",return_value=True)
    def test_compact_scroll_and_visible_stale_invalidation(self,unlocked):
        from PySide6.QtWidgets import QScrollArea
        p=self.p
        p.resize(900,640)
        p.show()
        self.app.processEvents()
        self.assertEqual((p.width(),p.height()),(900,640))
        scroll=p.findChild(QScrollArea)
        self.assertIsNotNone(scroll)
        self.assertGreaterEqual(scroll.verticalScrollBar().maximum(),0)
        p.generate()
        self.assertIn("核对会议记录",p.output.toPlainText())
        p.read()
        self.assertIn("核对会议记录",p.original.toPlainText())
        self.store.db.execute("UPDATE notes SET body='edited' WHERE title='会议'")
        p.check_visible()
        self.assertIsNone(p.report)
        self.assertEqual(p.output.toPlainText(),"")
        self.assertEqual(p.original.toPlainText(),"")
        p.generate()
        unlocked.return_value=False
        p.check_visible()
        self.assertIsNone(p.report)
        self.assertEqual(p.output.toPlainText(),"")
        p.hide()
