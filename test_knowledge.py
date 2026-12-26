"""Synthetic-only checks for knowledge search, references and explicit model consent."""
from datetime import date, datetime, timedelta
import os
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication
from activity import Store
import hub
import memory
import knowledge as kb
import knowledge_page as ui


class Search(unittest.TestCase):
    def setUp(self):
        self.today=date(2026,1,2)
        self.store=kb.example(self.today)
        self.db=self.store.db
        self.addCleanup(self.db.close)

    def ask(self,q,*sources):
        return kb.search(self.db,q,sources or ["notes"],self.today)

    def note(self,title,body):
        memory.note(self.db,title,body,datetime(2026,1,2,9))

    def test_dates(self):
        self.assertEqual(self.ask("上月 #星桥").groups[0].bounds(),"2025-12-01 至 2025-12-31")
        for q in ("近0天","近366天","上周昨天今天前天","昨天和本周","2025-02-29","2025-01-02至2025-01-01"):
            with self.subTest(q=q),self.assertRaises(ValueError):
                self.ask(q)
        self.assertEqual(len(self.ask("2025-12-25 至 2025-12-26 #星桥").hits),1)
        self.assertEqual(len(self.ask("近两周 #星桥").hits),3)

    def test_comparison_links(self):
        r=self.ask("上周和本周 #星桥 有哪些进展？")
        self.assertEqual([g.count for g in r.groups],[2,1])
        self.assertIn("[3]",r.answer())
        self.assertIn("@小周",r.hits[0].entities)
        self.assertEqual(len(self.ask("近30天 #星桥 @小周").hits),1)
        self.assertFalse(self.ask("上周 #星桥外").hits)
        self.assertEqual(kb.tags("邮箱 foo@example.net 联系人：阿明 项目:delta"),("#delta","@阿明"))
        self.assertEqual(kb.tags("主题@示例"),("@示例",))

    def test_association_questions(self):
        r=self.ask("本周 @小林 参与了哪些项目？")
        self.assertEqual(len(r.hits),1)
        self.assertIn("同条记录提及",r.answer())
        self.assertIn("#星桥 [1]",r.answer())
        self.assertNotIn("#读书会",r.answer())
        self.assertIn("@小周",self.ask("近30天 #星桥 和谁有关").answer())
        self.assertEqual(len(self.ask("本周 #星桥 进展如何？").hits),1)
        self.assertEqual(len(self.ask("2025-12-25 到 2025-12-26 #星桥").hits),1)

    def test_selected_sources_and_record_identity(self):
        with self.assertRaises(ValueError):
            kb.search(self.db,"今天",[])
        self.note("单独笔记","@小林 #星桥 不含待办标记")
        self.assertFalse(self.ask("近7天 @小林 #别的项目").hits)

    def test_search_old_and_late_passages(self):
        self.note("记录","甲"*8000+"月球车需要核对气温。")
        for i in range(130):
            self.note(str(i),"测试数据")
        self.note("阶段记忆 · 一","月球车")
        self.note("每日记忆 · 二","月球车")
        r=self.ask("今天 月球车")
        self.assertEqual(len(r.hits),1)
        self.assertIn("月球车",r.hits[0].snippet)
        self.assertNotIn("甲"*400,r.answer())
        self.assertEqual(len(self.ask("今天").hits),kb.LIMIT)
        self.assertFalse(self.ask("完全不存在的词").hits)
        self.assertTrue(self.ask("今天有哪些任务").hits)

    def test_deletion_and_revision(self):
        h=self.ask("#读书会").hits[0]
        self.assertIn("提纲",h.read(self.db))
        self.db.execute("UPDATE notes SET body='changed' WHERE id=?",h.uid)
        self.assertIsNone(h.read(self.db))
        self.db.execute("DELETE FROM notes")
        self.assertIsNone(h.read(self.db))

    def test_bill_health_and_audio_scope(self):
        day=self.today
        records=hub.demo(day)
        refund=dict(records[-1],id="r",data=dict(records[-1]["data"],direction="refund"))
        records.append(refund)
        records[6]["data"]["path"]="sensitive-folder"
        hub.commit(self.db,[hub.validate(e,True) for e in records])
        self.assertTrue(all(h.kind=="notes" for h in self.ask("课程").pool))
        self.assertIn("¥21.70",self.ask("今天花了多少钱","bill").answer())
        self.assertIn("¥18.50",self.ask("今天餐厅花了多少钱","bill").answer())
        self.assertIn("睡眠",self.ask("今天睡觉","health").answer())
        r=self.ask("课程","audio")
        self.assertNotIn("sensitive-folder",r.hits[0].read(self.db))
        self.assertIn("00:30:00",self.ask("今天手机用了多久","phone").answer())

    def test_local_and_imported_activities(self):
        day=self.today.isoformat()
        self.db.execute("INSERT INTO activity_intervals VALUES ('a',?,'code.exe',1,61,0)",(day,))
        self.db.execute("INSERT INTO tags VALUES ('a','开发','星桥')")
        for device in ("first","second"):
            self.db.execute("INSERT INTO archive VALUES (?,'a',?,'code.exe',31,91,0)",(device,day))
        r=self.ask("今天开发用了多久","local","archive")
        self.assertIn("00:01:30",r.answer())
        self.assertEqual(len({h.uid for h in r.hits}),3)
        self.assertTrue(all(h.read(self.db) for h in r.hits))
        self.assertEqual(len(self.ask("#星桥","local","archive").hits),1)
        self.db.execute("UPDATE tags SET project='Star Bridge'")
        self.assertIsNone(next(h for h in r.hits if h.kind=="local").read(self.db))
        self.assertEqual(len(self.ask(kb.marker("#Star Bridge"),"local").hits),1)

    def test_limit_never_returns_partial_totals(self):
        self.db.executemany("INSERT INTO activity_intervals VALUES (?,?,?,?,?,?)",
                            ((str(i),self.today.isoformat(),"code.exe",i*15,i*15+10,0) for i in range(kb.SCAN_LIMIT+1)))
        with self.assertRaisesRegex(ValueError,"20 万"):
            self.ask("今天开发用了多久","local")

    def test_embeddings_and_citations(self):
        pool=self.ask("上周 #星桥").pool
        ranking=kb.rerank([[1,0],[0,1],[1,0]],pool,1)
        self.assertEqual(ranking[0][1],pool[1])
        for v in ([],[0,0],[1],["x",0],[float("inf"),0],[True,0]):
            with self.assertRaises(ValueError):
                kb.rerank([[1,0],v,[0,1]],pool,1)
        self.assertEqual(kb.cited("已确认 [2]\n通过 [1][2]",2),{1,2})
        for answer in ("", "无编号", "资料[0]", "资料[3]", "资料[1]\n无依据", "[1] [99]", "[1,2]", "资料 [1] [x]"):
            with self.assertRaises(ValueError):
                kb.cited(answer,2)


class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.store=kb.example(date.today())
        self.addCleanup(self.store.db.close)
        self.k=ui.KnowledgePage(SimpleNamespace(store=self.store))
        self.addCleanup(self.k.deleteLater)
        self.addCleanup(self.k.lock)
        self.enterContext(patch("windows.unlocked",return_value=True))
        self.request=self.enterContext(patch("assistant_page.request_model"))
        self.k.query.setText("上周和本周 #星桥 有哪些进展？")
        self.k.search()

    def dialog(self,semantic):
        k=self.k
        d=k.dialog=ui.Preview(k,k.result.pool if semantic else k.hits,semantic)
        self.addCleanup(d.deleteLater)
        return d

    def finish(self):
        end=time.monotonic()+3
        while self.k.job and time.monotonic()<end:
            self.k.poll()
            time.sleep(.01)
        self.assertFalse(self.k.job)

    def test_real_links_and_demo_separation(self):
        k=self.k
        k.refs.setCurrentRow(0)
        self.assertIn("联调",k.original.toPlainText())
        k.follow(k.links.findData("@小周"))
        self.assertEqual(len(k.hits),2)
        self.store.db.execute("DELETE FROM notes")
        k.demo.setChecked(True)
        self.assertEqual(len(k.hits),3)
        self.assertFalse(k.ask.isEnabled() or k.semantic.isEnabled())
        k.lock()
        self.assertFalse(k.demo.isChecked())
        self.assertIsNone(k.sample)
        self.assertFalse(k.answer.toPlainText()+k.original.toPlainText()+k.query.text())
        self.request.assert_not_called()

    def test_preview_invalidates(self):
        d=self.dialog(False)
        d.mode.setCurrentText("DeepSeek 问答")
        d.key.setText("fake-secret")
        d.prepare()
        self.assertNotIn("fake-secret",d.content.toPlainText())
        self.assertTrue(d.pending)
        d.model.setText("changed")
        d.submit()
        self.request.assert_not_called()
        d.prepare()
        self.store.db.execute("DELETE FROM notes")
        d.submit()
        self.request.assert_not_called()
        self.assertFalse(self.k.hits)
        self.assertFalse(d.key.text()+d.content.toPlainText())

    def test_separate_confirmations_and_invalid_citation(self):
        self.request.return_value={"embeddings":[[1,0],[0,1],[1,0],[1,0]]}
        k=self.k
        d=self.dialog(True)
        d.prepare()
        self.request.assert_not_called()
        d.submit()
        self.finish()
        self.assertEqual(self.request.call_args.kwargs.get("timeout"),120)
        self.assertIn("语义排序",k.status.text())
        prior=k.answer.toPlainText()
        self.assertEqual(self.request.call_count,1)
        self.request.return_value={"message":{"content":"虚构 [99]"}}
        d=self.dialog(False)
        d.prepare()
        self.assertEqual(self.request.call_count,1)
        self.assertIn(k.hits[0].title,d.content.toPlainText())
        d.submit()
        self.finish()
        self.assertEqual(prior,k.answer.toPlainText())
        self.assertIn("无效",k.status.text())
        self.assertEqual(self.request.call_count,2)

    def test_lock_during_preview(self):
        d=self.dialog(False)
        d.mode.setCurrentText("GPT 问答")
        d.key.setText("temporary")
        d.prepare()
        with patch("windows.unlocked",return_value=False):
            d.submit()
        self.request.assert_not_called()
        self.k.lock()
        self.assertIsNone(d.pending)
        self.assertEqual(d.content.toPlainText()+self.k.query.text()+d.key.text(),"")

    def test_deleted_during_request(self):
        self.request.return_value={"message":{"content":"不应显示 [1]"}}
        d=self.dialog(False)
        d.prepare()
        d.submit()
        self.store.db.execute("DELETE FROM notes")
        self.finish()
        self.assertIsNone(self.k.result)
        self.assertEqual(self.k.answer.toPlainText(),"")

    def test_confirmed_answer_and_late_response(self):
        self.request.return_value={"choices":[{"message":{"content":"手机测试完成 [1]「完成手机测试」"}}]}
        d=self.dialog(False)
        d.mode.setCurrentText("GPT 问答")
        d.key.setText("test-key")
        d.prepare()
        expected=d.pending
        d.submit()
        self.finish()
        self.request.assert_called_once_with(d.url,expected,"test-key")
        self.assertEqual(self.k.answer.toPlainText(),"手机测试完成 [1]「完成手机测试」")
        d=self.dialog(False)
        d.prepare()
        d.submit()
        self.k.sources["bill"].setChecked(True)
        self.k.poll()
        self.assertFalse(self.k.job or self.k.answer.toPlainText())
