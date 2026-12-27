"""Synthetic-only date, status, coverage and cancellation regressions."""
from datetime import date, datetime
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication
from activity import Store
import knowledge as kb
import memory
import semantic_index as ix


class RecallTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.today=date(2026,1,2)

    def test_calendar(self):
        for text,first,last in [
            ("二〇二四年二月二十九号","2024-02-29","2024-02-29"),
            ("12月28日到1月1日","2025-12-28","2026-01-01"),
            ("上周日","2025-12-28","2025-12-28"),
            ("本星期二","2025-12-30","2025-12-30"),
            ("近二十一天","2025-12-13","2026-01-02"),
            ("最近三周","2025-12-13","2026-01-02")]:
            with self.subTest(text=text):
                ((a,b),),plain=kb.periods(text+" 会议",self.today)
                self.assertEqual((a.isoformat(),b.isoformat(),plain),(first,last,"会议"))
        for invalid in ("2月30号","2024年2月29日 昨天","近五十六周"):
            with self.assertRaises(ValueError):
                kb.periods(invalid,self.today)

    def test_history_override(self):
        result=kb.search(self.db,"12月30日 待办",["notes"],self.today,context=["本周 #星桥"])
        self.assertEqual(result.groups[0].first,"2025-12-30")
        self.assertEqual(result.query.required,{"#星桥"})

    def test_dates_in_phrases_and_tags_stay_literal(self):
        memory.note(self.db,"纪要","上周花了多少钱 #今天见",datetime(2025,12,26))
        result=kb.search(self.db,"“上周花了多少钱” #今天见",["notes"],self.today)
        self.assertEqual(len(result.hits),1)
        self.assertEqual(kb.date_terms("“上周” #今天见"),[])
        self.assertEqual(kb.periods("上周一共支出多少",self.today)[0],
                         [(date(2025,12,22),date(2025,12,28))])

    def test_status_and_exact_phrase(self):
        for i,status in enumerate(("通过","未通过")):
            memory.note(self.db,"验收","#星桥 验收"+status,datetime(2026,1,1+i))
        def ask(q):
            return kb.search(self.db,q,["notes"],self.today)
        self.assertEqual(ask("#星桥 验收通过").hits[0].day,"2026-01-01")
        self.assertEqual(len(ask("#星桥 “验收通过”").hits),1)
        self.assertFalse(ask("#星桥 “预演延期”").pool)
        self.assertFalse(ask("“星桥” “无依据”").hits)

    def test_capacity_and_boundaries(self):
        for length in (480,481,880,881):
            memory.note(self.db,"sample","甲"*length,datetime(2026,1,1))
        args=(self.db,{"notes"},"2026-01-01","2026-01-01")
        with patch.object(ix,"MAX_CHUNKS",3):
            report=list(ix.scan(*args))[-1]
            self.assertEqual((report.records,report.total,len(report.pending)),(4,8,3))
            ix.commit(self.db,report.pending,[[1,2]]*3)
            report=list(ix.scan(*args))[-1]
            self.assertEqual((report.total,report.indexed,report.pending),(8,3,[]))
            self.assertIn("缺",report.summary())
            self.assertEqual(list(ix.scan(self.db,{"audio"},*args[2:]))[-1].total,0)

    def test_dialog_cancel_discards_late_result(self):
        from knowledge_page import KnowledgePage
        from index_dialog import IndexDialog
        app=QApplication.instance() or QApplication([])
        for i in range(300):
            memory.note(self.db,"doc",str(i))
        k=KnowledgePage(SimpleNamespace(store=self.store))
        dlg=IndexDialog(k)
        self.addCleanup(k.deleteLater)
        self.addCleanup(dlg.deleteLater)
        with patch("windows.unlocked",return_value=True),patch("index_dialog.threading.Thread") as worker:
            dlg.prepare()
            self.assertIsNotNone(dlg.scanner)
            dlg.cancel_work()
            dlg.poll()
            self.assertFalse(dlg.parts)
            worker.assert_not_called()
            dlg.prepare()
            while dlg.scanner is not None:
                dlg.poll()
            dlg.start()
            dlg.out.put([[1,2]]*ix.BATCH)
            dlg.poll()
            late=dlg.out
            dlg.cancel_work()
            late.put([[1,2]]*ix.BATCH)
            dlg.poll()
            self.assertEqual(ix.count(self.db),ix.BATCH)
            self.assertFalse(dlg.go.isEnabled())
            self.assertFalse(dlg.content.toPlainText())
            app.processEvents()

    def test_large_index_reports_real_deficit(self):
        day=self.today.isoformat()
        self.db.executemany("INSERT INTO notes VALUES (?,?,?,?,?)",
            ((str(i),day,"12:30","短记","模拟内容") for i in range(ix.MAX_CHUNKS+50)))
        args=(self.db,{"notes"},day,day)
        report=list(ix.scan(*args))[-1]
        self.assertEqual(report.total,ix.MAX_CHUNKS+50)
        self.assertIn("容量缺口 50 段",report.summary())
        self.assertEqual(len(report.pending),512)

    def test_one_long_source_does_not_consume_every_slot(self):
        for n in (30000,8,8):
            memory.note(self.db,"记录","甲"*n,datetime(2026,1,1))
        parts=ix.plan(self.db,{"notes"},"2026-01-01","2026-01-01")
        first=parts[0].uid
        ix.commit(self.db,parts,[[1,0] if p.uid==first else [0,1] for p in parts])
        result=kb.search(self.db,"今天没有关键词",["notes"],date(2026,1,1))
        self.assertEqual(len(ix.hybrid(self.db,result,{"notes"},[1,0])),3)

    def test_synthetic_benchmark(self):
        from recall_benchmark import corpus,run
        stats=run(self.db,corpus(self.db))
        self.assertGreaterEqual(stats["questions"],100)
        self.assertEqual(stats["unsupported_hits"],0)
        self.assertEqual(stats["accepted_fabrication"],0)
        self.assertEqual(stats["verified_gold"],stats["positive"])
