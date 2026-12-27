"""Long-range query and explicit model-scope safeguards using synthetic data."""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch
import json
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from activity import Store
import assistant_page as ai
import hub
import knowledge as kb
import knowledge_page as ui
import memory
import memory_query
from recall_benchmark import corpus,run


class Query(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.today=date(2026,1,15)

    def test_calendar_spans_and_rolling_time(self):
        for q,first,last in (
            ("2024年","2024-01-01","2024-12-31"),
            ("二〇二四年二月","2024-02-01","2024-02-29"),
            ("2025-12","2025-12-01","2025-12-31"),
            ("2024年12月 至 2025年2月","2024-12-01","2025-02-28"),
            ("去年","2025-01-01","2025-12-31"),
            ("近两年","2024-01-16","2026-01-15"),
            ("近3个月","2025-10-16","2026-01-15"),
            ("2024-01-01 至 2026-12-31","2024-01-01","2026-12-31"),
        ):
            with self.subTest(q=q):
                ranges,plain=kb.periods(q+" 核验",self.today)
                self.assertEqual([(a.isoformat(),b.isoformat()) for a,b in ranges],[(first,last)])
                self.assertEqual(plain.strip(),"核验")
        ranges,_=kb.periods("2024年 和 2025年 核验",self.today)
        self.assertEqual(len(ranges),2)
        for invalid in ("2025年13月","2025年和2025年12月","2021年至2026年","近4年"):
            with self.assertRaises(ValueError):
                kb.periods(invalid,self.today)

    def test_read_only_citation_scope_and_explicit_sensitive_opt_in(self):
        memory.note(self.db,"记录","跨年测试原文",datetime(2024,12,31))
        before=self.db.total_changes
        result=memory_query.query(self.db,"2024年 跨年",today=self.today)
        self.assertTrue(result.evidence_available)
        self.assertIn("跨年测试原文",result.read(self.db,1))
        self.assertIsNone(result.read(self.db,0))
        self.assertEqual(self.db.total_changes,before)
        with self.assertRaises(ValueError):
            memory_query.query(self.db,"2024年",sources={"audio"})
        self.db.execute("DELETE FROM notes")
        self.assertIsNone(result.read(self.db,1))

    def test_no_evidence_and_legacy_derived_notes_exclusion(self):
        day=self.today.isoformat()
        memory.note(self.db,kb.PERIOD+"事件草稿","混合隐私摘要",datetime(2026,1,15))
        memory.note(self.db,kb.DAILY+day,"混合账单内容",datetime(2026,1,15))
        result=memory_query.query(self.db,"今天",today=self.today)
        self.assertFalse(result.evidence_available)
        self.assertIn("证据不足",result.result.answer())
        self.assertEqual(ai.documents(self.db,[day,day],[False,False,True]),[])
        self.assertEqual(kb.verify("证据不足",[]),{})

    def test_expanded_recall_suite(self):
        stats=run(self.db,corpus(self.db))
        self.assertEqual(stats["questions"],500)
        self.assertEqual(stats["top5"],stats["positive"])
        self.assertEqual(stats["verified_gold"],stats["positive"])
        self.assertEqual(stats["unsupported_hits"]+stats["accepted_fabrication"],0)


class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.store=Store(":memory:")
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.k=ui.KnowledgePage(SimpleNamespace(store=self.store))
        self.addCleanup(self.k.deleteLater)
        self.addCleanup(self.k.lock)
        self.enterContext(patch("windows.unlocked",return_value=True))
        self.send=self.enterContext(patch("assistant_page.request_model"))

    def test_click_exact_reference_and_do_not_link_source_brackets(self):
        memory.note(self.db,"合成资料","合成原文 [2] 不应是链接")
        self.k.query.setText("今天")
        self.k.search()
        self.k.resize(900,600)
        self.k.show()
        self.app.processEvents()
        answer=self.k.answer
        self.assertIn("［2］",answer.toPlainText())
        cursor=answer.document().find("[1]")
        cursor.setPosition(cursor.selectionStart()+1)
        point=answer.cursorRect(cursor).center()
        self.assertEqual(answer.anchorAt(point),"lifetrace-ref:1")
        QTest.mouseClick(answer.viewport(),Qt.LeftButton,pos=point)
        self.assertIn("合成原文",self.k.original.toPlainText())
        self.assertEqual(self.k.views.currentIndex(),1)
        self.db.execute("DELETE FROM notes")
        answer.anchorClicked.emit(QUrl("lifetrace-ref:1"))
        self.assertFalse(self.k.original.toPlainText())
        self.assertFalse(self.k.ask.isEnabled())

    def test_no_hit_disables_send_and_ends_followup(self):
        memory.note(self.db,"合成甲","预验收",datetime(2024,1,1))
        self.k.query.setText("2024年 预验收")
        self.k.search()
        self.k.more()
        self.assertTrue(self.k.context)
        self.k.query.setText("“绝不出现的关键词”")
        self.k.search()
        self.assertIn("证据不足",self.k.answer.toPlainText())
        self.assertFalse(self.k.ask.isEnabled() or self.k.semantic.isEnabled())
        self.k.end_followup()
        self.assertEqual(self.k.context,())
        self.send.assert_not_called()

    def test_sensitive_preview_and_budget_invalidation(self):
        memory.note(self.db,"原始笔记","允许的合成记录")
        e=hub.demo(date.today())[6]
        e["data"]["transcript"]="独立敏感录音样本"
        hub.commit(self.db,[hub.validate(e)])
        self.k.sources["audio"].setChecked(True)
        self.k.query.setText("今天")
        self.k.search()
        d=ui.Preview(self.k,self.k.hits,False)
        self.addCleanup(d.deleteLater)
        d.mode.setCurrentText("DeepSeek 问答")
        d.key.setText("synthetic-test-key")
        d.prepare()
        self.assertIsNotNone(d.pending)
        self.assertNotIn("独立敏感录音样本",d.content.toPlainText())
        self.assertEqual(json.loads(d.pending)["max_tokens"],768)
        d.sensitive["audio"].setChecked(True)
        self.assertIsNone(d.pending)
        d.prepare()
        self.assertIn("独立敏感录音样本",d.content.toPlainText())
        d.mode.setCurrentText("GPT 问答")
        self.assertFalse(d.sensitive["audio"].isChecked())
        self.assertIsNone(d.pending)
        d.key.setText("synthetic-test-key")
        d.sensitive["audio"].setChecked(True)
        d.prepare()
        d.budget.setValue(128)
        self.assertIsNone(d.pending)
        d.prepare()
        self.assertEqual(json.loads(d.pending)["max_tokens"],128)
        self.db.execute("DELETE FROM hub_events WHERE kind='audio'")
        d.submit()
        self.send.assert_not_called()
        self.k.lock()
        self.assertFalse(self.k.sources["audio"].isChecked())

    def test_comparison_link_preserves_date_connector(self):
        memory.note(self.db,"old","#星桥 验收旧记录",datetime(2024,1,2))
        memory.note(self.db,"new","#星桥 验收新记录",datetime(2025,1,2))
        self.k.query.setText("2024年 和 2025年")
        self.k.search()
        self.assertEqual(len(self.k.result.groups),2)
        self.k.follow(self.k.links.findData("#星桥"))
        self.assertEqual(len(self.k.result.groups),2)
        self.assertEqual(len(self.k.hits),2)

    def test_request_input_budget(self):
        memory.note(self.db,"原始笔记","原文")
        self.k.query.setText("今天")
        self.k.search()
        d=ui.Preview(self.k,self.k.hits,False)
        self.addCleanup(d.deleteLater)
        with patch.object(ui,"MAX_REQUEST_BYTES",16):
            d.prepare()
            self.assertIsNone(d.pending)
            self.assertIn("输入预算",d.status.text())
        self.send.assert_not_called()


if __name__=="__main__":
    unittest.main()
