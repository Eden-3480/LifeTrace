"""Content-search and window-local theme regression; never opens a personal profile."""
import ctypes
from datetime import date, timedelta
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import Qt, QCoreApplication, QEvent
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from activity import Store
import content_search as search
import main
import memory


class SearchCore(unittest.TestCase):
    def setUp(self):
        self.day = date.today()
        self.store = search.demo(self.day)
        self.addCleanup(self.store.db.close)
        self.db = self.store.db

    def find(self, sources, text, first=None, last=None):
        return search.search(self.db, first or self.day,last or self.day,sources,text)

    def test_source_scope_and_literal_matching(self):
        sql = []
        self.db.set_trace_callback(sql.append)
        total,hits = self.find(search.DEFAULT,"CODE.EXE")
        self.assertEqual(total,1)
        self.assertEqual(hits[0].kind,"local")
        self.assertFalse(any("hub_events" in s or "FROM notes" in s or "FROM archive" in s for s in sql))
        self.db.set_trace_callback(None)
        self.assertEqual(self.find({"notes","audio"},"课程")[0],2)
        self.assertEqual(self.find({"phone"},"com.example.notes")[0],1)
        self.assertEqual(self.find({"bill"},"校园餐厅")[0],1)
        self.assertEqual(self.find({"health"},"模拟 OPPO")[0],6)
        memory.note(self.db,"字面%_","literal")
        self.assertEqual(self.find({"notes"},"%_")[0],1)
        self.assertEqual(self.find({"notes"},"' OR 1=1 --")[0],0)
        self.assertEqual(self.find({"archive"},"code.exe")[0],1)
        self.assertEqual(self.find({"local"},"code.exe",self.day-timedelta(days=1),self.day-timedelta(days=1))[0],0)
        with self.assertRaises(ValueError):
            self.find({"local"},"")
        with self.assertRaises(ValueError):
            self.find({"local"},"a",self.day-timedelta(days=366))

    def test_original_revision_and_growth(self):
        _,hits = self.find({"local"},"code.exe")
        hit=hits[0]
        record=hit.read(self.db)
        self.assertIsNotNone(record)
        with self.db:
            self.db.execute("UPDATE activity_intervals SET end=end+2 WHERE id=?",hit.key)
        self.assertIsNotNone(hit.read(self.db))
        with self.db:
            self.db.execute("UPDATE activity_intervals SET end=end-4 WHERE id=?",hit.key)
        self.assertIsNone(hit.read(self.db))
        _,hits = self.find({"notes"},"课程")
        hit=hits[0]
        with self.db:
            self.db.execute("UPDATE notes SET body=? WHERE id=?",("课程新内容",*hit.key))
        self.assertIsNone(hit.read(self.db))
        new=self.find({"notes"},"课程")[1][0]
        with self.db:
            self.db.execute("DELETE FROM notes WHERE id=?",new.key)
        self.assertIsNone(new.read(self.db))

    def test_limits_are_explicit(self):
        with patch.object(search,"MAX_SCAN",0):
            with self.assertRaisesRegex(ValueError,"不完整"):
                self.find({"local"},"code.exe")
        with patch.object(search,"MAX_TEXT",1):
            with self.assertRaisesRegex(ValueError,"不完整"):
                self.find({"local"},"code.exe")
        with patch.object(search,"MAX_RESULTS",1):
            total, hits = self.find({"local","archive"},"code.exe")
        self.assertEqual(total,2)
        self.assertEqual(len(hits),1)


class SearchWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        cls.original_style=cls.app.styleSheet()
        cls.app.setStyleSheet(main.STYLE)

    @classmethod
    def tearDownClass(cls):
        cls.app.setStyleSheet(cls.original_style)

    def setUp(self):
        self.store=search.demo(date.today())
        self.enterContext(patch("windows.register",return_value=False))
        self.capture=self.enterContext(patch("windows.current",side_effect=AssertionError("real capture")))
        self.w=main.Window(self.store)
        self.addCleanup(self.dispose,self.w)
        self.w.timer.stop(); self.w.maintenance.stop()
        self.page=self.w.content_search
        self.nav=self.w.navigation
        self.w.show()
        self.app.processEvents()

    def dispose(self,window):
        window.quit_app()
        self.assertFalse(window.theme.installed)
        self.assertFalse(window.theme.refresh_timer.isActive())
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def enter_search(self,kind,query):
        self.nav.go("content-search")
        self.page.sources[kind].setChecked(True)
        self.page.query.setText(query)
        self.page.go.click()
        self.app.processEvents()

    def test_sensitive_opt_in_and_real_route(self):
        w,p=self.w,self.page
        self.assertEqual({"local"},{k for k,b in p.sources.items() if b.isChecked()})
        w.activateWindow()
        self.app.processEvents()
        QTest.keyClick(w,Qt.Key_F,Qt.ControlModifier|Qt.ShiftModifier)
        self.assertEqual("content-search",self.nav.active.key)
        p.query.setText("课程")
        p.go.click()
        self.assertFalse(p.hits)
        p.sources["notes"].setChecked(True)
        p.go.click()
        self.assertEqual(len(p.hits),1)
        self.assertIn("模拟笔记",p.original.toPlainText())
        key=p.hits[0].key[0]
        p.open.click()
        self.assertEqual("notes",self.nav.active.key)
        self.assertEqual(w.library.key,key)
        self.enter_search("phone","com.example.notes")
        self.assertEqual(len(p.hits),1)
        uid=p.hits[0].key[0]
        p.open.click()
        self.assertEqual("hub",self.nav.active.key)
        self.assertEqual([uid],[r["uid"] for r in w.hub.filtered])
        self.enter_search("local","code.exe")
        p.open.click()
        self.assertEqual("timeline",self.nav.active.key)
        self.assertEqual(w.displayed[w.lines.currentRow()]["id"],"demo-ui")
        self.capture.assert_not_called()

    def test_demo_lock_and_database_identity(self):
        w,p=self.w,self.page
        self.enter_search("notes","课程")
        p.demo.setChecked(True)
        self.assertEqual(p.query.text(),"")
        self.assertFalse(p.hits)
        before=self.store.db.total_changes
        p.sources["notes"].setChecked(True)
        p.query.setText("课程")
        p.go.click()
        self.assertTrue(p.hits)
        self.assertFalse(p.open.isEnabled())
        self.assertEqual(before,self.store.db.total_changes)
        message=main.windows.w.MSG()
        message.message=0x2b1
        message.wParam=7
        w.nativeEvent(b"windows_generic_MSG",ctypes.addressof(message))
        self.assertFalse(p.hits or p.query.text() or p.original.toPlainText() or p.demo.isChecked())
        self.assertEqual({"local"},{k for k,b in p.sources.items() if b.isChecked()})
        self.enter_search("notes","课程")
        replacement=Store(":memory:")
        try:
            w.store=replacement
            p.reload()
            self.assertFalse(p.hits or p.query.text() or p.original.toPlainText())
        finally:
            w.store=self.store
            replacement.db.close()
            p.lock()

    def test_stale_results_clear_on_read(self):
        p=self.page
        self.enter_search("notes","课程")
        target=p.hits[0]
        with self.store.db:
            self.store.db.execute("DELETE FROM notes WHERE id=?",target.key)
        self.assertIsNone(p.current())
        self.assertFalse(p.hits or p.original.toPlainText())

    def test_night_theme_local_only_and_reversible(self):
        w,p=self.w,self.page
        rail_light=self.nav.styleSheet()
        original_app=self.app.styleSheet()
        original_app_palette=self.app.palette().color(QPalette.Window)
        self.nav.theme.click()
        self.assertTrue(w.theme.active)
        self.assertIs(w.store.get("night_theme",False),True)
        self.assertIn("#182734",w.styleSheet())
        self.assertNotEqual(self.nav.styleSheet(),rail_light)
        self.assertEqual(original_app,self.app.styleSheet())
        self.assertEqual(original_app_palette,self.app.palette().color(QPalette.Window))
        for width,height in ((900,640),(1140,800)):
            w.resize(width,height)
            for route in ("home","hub","content-search","event-drafts","sync","privacy"):
                self.nav.go(route)
                self.app.processEvents()
                with self.subTest(route=route,width=width):
                    self.assertEqual((width,height),(w.width(),w.height()))
                    page=self.nav.active.subpage or self.nav.active.page
                    self.assertTrue(page.isVisible())
                    self.assertGreaterEqual(page.width(),page.minimumSizeHint().width())
        self.nav.theme.click()
        self.assertFalse(w.theme.active)
        self.assertFalse(self.store.get("night_theme",True))
        self.assertEqual(rail_light,self.nav.styleSheet())
        self.assertFalse(w.styleSheet())
        other=Store(":memory:")
        other.set(night_theme=True)
        reopened=main.Window(other)
        reopened.timer.stop()
        reopened.maintenance.stop()
        try:
            self.assertTrue(reopened.theme.active)
            self.assertTrue(reopened.navigation.theme.isChecked())
            self.assertFalse(w.theme.active)
            self.assertEqual(original_app,self.app.styleSheet())
        finally:
            self.dispose(reopened)
