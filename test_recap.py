"""Range reviews and diagnostic summaries use synthetic data only."""
from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch
import os

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication
from activity import Store
import hub
import memory
import recap


class Review(TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.db = self.store.db
        self.addCleanup(self.db.close)
        self.day = date.today()

    def seed(self, ago):
        day = self.day-timedelta(days=ago)
        hub.commit(self.db,[hub.validate(e) for e in hub.demo(day)])

    def review(self, term=""):
        return recap.review(self.db, self.day, 7, term)

    def test_boundaries_and_unobserved_days(self):
        self.assertFalse(self.review().body)
        self.seed(6)
        self.seed(7)
        self.seed(14)
        result = self.review()
        self.assertEqual(len(result.days),1)
        self.assertIn("1 / 7 天", result.body)
        self.assertIn("¥21.70", result.body)
        self.assertNotIn("¥43.40", result.body)
        self.assertIn("前期",result.body)
        self.assertIn("4,630",result.body)
        self.assertIn("周五前完成",result.body)
        self.assertIn("睡眠",result.body)
        self.assertIn("00:30:00",result.body)

    def test_literal_search_and_exclusion(self):
        self.seed(0)
        memory.note(self.db,"真实笔记","a"*5000+"Mix%_样本。需要整理联调")
        memory.note(self.db,"每日记忆 · test","不要入选")
        memory.note(self.db,"阶段记忆 · test","不要入选")
        self.assertFalse(self.review("不要入选").body)
        self.assertFalse(self.review("Mix%不存在").body)
        self.assertIn("Mix%_样本",self.review("mix%_").body)
        self.assertIn("课程讨论", self.review("数据库").body)
        self.assertNotIn("¥21.70",self.review("数据库").body)
        self.assertNotIn("不要入选",recap.details(self.db,self.day.isoformat(),""))
        self.assertNotIn("不要入选",__import__("memory_digest").digest(self.db,self.day.isoformat()))
        self.assertIn("校园餐厅",recap.details(self.db,self.day.isoformat(),"餐厅"))

    def test_overlap_and_refunds(self):
        day = self.day.isoformat()
        for i in range(2):
            self.db.execute("INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)",
                            (str(i),day,"demo.exe",1000+i*60,1120+i*60,0))
        self.db.execute("INSERT INTO tags VALUES(?,?,?)",("0","学习","实验室"))
        self.assertIn("00:03:00",self.review().body)
        self.assertIn("00:02:00",self.review("实验室").body)
        self.assertIn("无记录",self.review().body)
        self.seed(0)
        refund=hub.demo(self.day)[-1]
        refund["id"]="refund"
        refund["data"]["direction"]="refund"
        hub.commit(self.db,[hub.validate(refund)])
        self.assertIn("¥21.70", self.review().body)
        self.assertIn("退款 ¥3.20", self.review().body)
        with self.assertRaises(ValueError):
            recap.review(self.db,self.day,0,"")

    def test_large_windows_and_separate_health_sources(self):
        self.seed(0)
        extra=hub.demo(self.day)[1]
        extra["device"]="another"
        hub.commit(self.db,[hub.validate(extra)])
        for n in (30,90,365):
            body=recap.review(self.db,self.day,n,"").body
            self.assertNotIn("5,880",body)
            self.assertIn("1,250",body)
            self.assertIn("4,630",body)

    def test_ui_review_save_lock_and_diagnostics(self):
        import main
        app = QApplication.instance() or QApplication([])
        w = main.Window(self.store)
        self.addCleanup(w.close)
        w.timer.stop()
        p = w.memory_page
        self.seed(0)
        w.tabs.setCurrentWidget(p)
        p.tabs.setCurrentWidget(p.period)
        memory.note(self.db,"private-note","私有测试内容")
        p.generate_period(True)
        self.assertFalse(p.polish.isEnabled())
        self.assertFalse(p.store_period.isEnabled())
        p.history.setCurrentRow(0)
        self.assertIn("课程讨论",p.evidence.toPlainText())
        self.assertNotIn("private-note",p.evidence.toPlainText())
        p.save_period()
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0],1)
        p.topic.setText("课程")
        self.assertIsNone(p.example_data)
        p.generate_period()
        self.assertTrue(p.draft.toPlainText())
        self.assertEqual(p.history.count(),1)
        p.save_period()
        p.save_period()
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0],2)
        p.topic.clear()
        self.assertFalse(p.draft.toPlainText())
        p.generate_period()
        self.assertNotIn("阶段记忆 · ",p.draft.toPlainText())
        p.lock()
        self.assertFalse(p.draft.toPlainText())
        self.assertEqual(p.history.count(),0)
        self.assertEqual(p.topic.text(),"")
        sync = w.sync_page
        sync.core.devices["private-id"] = dict(name="private-name",digest="private-key",last="",watch=True,
                                                inserted=56,duplicates=3,expired=2)
        with patch("sync_page.addresses", side_effect=AssertionError):
            body = sync.diagnostic_report()
        self.assertNotIn("private",body)
        self.assertIn("未开启",body)
        self.assertIn("过期 2",body)
        self.assertIsNone(sync.listener)
        sync.core.devices.clear()
        app.processEvents()
