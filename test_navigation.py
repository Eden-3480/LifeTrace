"""Windows shell navigation using the real widgets and a disposable in-memory store."""
import ctypes
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from activity import Store
import main


class NavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.original_style = cls.app.styleSheet()
        cls.app.setStyleSheet(main.STYLE)

    @classmethod
    def tearDownClass(cls):
        cls.app.setStyleSheet(cls.original_style)

    def setUp(self):
        self.store = Store(":memory:")
        self.enterContext(patch("windows.register", return_value=False))
        self.capture = self.enterContext(patch("windows.current", side_effect=AssertionError("real capture")))
        self.window = main.Window(self.store)
        self.addCleanup(self.window.quit_app)
        self.window.timer.stop()
        self.window.maintenance.stop()
        self.nav = self.window.navigation

    def test_grouped_routes_and_legacy_shortcuts(self):
        w, nav = self.window, self.nav
        self.assertEqual("home", nav.active.key)
        self.assertFalse(w.recording)
        self.assertIsNone(w.sync_page.listener)
        self.assertEqual(7, len(nav.buttons.buttons()))
        self.assertTrue(w.tabs.tabBar().isHidden())
        self.assertTrue(w.memory_page.tabs.tabBar().isHidden())
        self.assertEqual(
            {w.tabs.widget(i) for i in range(w.tabs.count())},
            {route.page for _, route in nav.routes.values()},
        )
        self.assertEqual(
            {w.memory_page.tabs.widget(i) for i in range(w.memory_page.tabs.count())},
            {route.subpage for _, route in nav.routes.values() if route.subpage is not None},
        )
        for key, (i, route) in nav.routes.items():
            with self.subTest(key=key):
                nav.go(key)
                self.assertIs(w.tabs.currentWidget(), route.page)
                if route.subpage is not None:
                    self.assertIs(w.memory_page.tabs.currentWidget(), route.subpage)
                self.assertEqual(i, nav.buttons.checkedId())
                self.assertEqual(key, nav.active.key)
                self.assertEqual(key, nav.pages.currentData())
        # Home actions and the older programmatic API still update the sidebar.
        nav.go("home")
        w.home.manage.click()
        self.assertEqual("sync", nav.active.key)
        nav.go("home")
        w.home.memory.click()
        self.assertIs(w.tabs.currentWidget(), w.memory_page)
        w.memory_page.tabs.setCurrentWidget(w.memory_page.knowledge)
        self.assertEqual("knowledge", nav.active.key)
        w.tabs.setCurrentWidget(w.hub)
        self.assertEqual("hub", nav.active.key)
        self.assertFalse(w.recording)
        self.assertIsNone(w.sync_page.listener)
        self.capture.assert_not_called()

    def test_page_picker_and_category_subpage_memory(self):
        w, nav = self.window, self.nav
        w.show()
        self.app.processEvents()
        w.activateWindow()
        self.app.processEvents()
        QTest.keyClick(w, Qt.Key_K, Qt.ControlModifier)
        picker = nav.picker
        self.assertIsNotNone(picker)
        picker.query.setText("没有这种功能")
        self.assertEqual(0, picker.results.count())
        QTest.keyClick(picker.query, Qt.Key_Return)
        self.assertIs(nav.picker, picker)
        picker.query.setText("备份")
        self.assertEqual(1, picker.results.count())
        QTest.keyClick(picker.query, Qt.Key_Return)
        self.assertIsNone(nav.picker)
        self.assertEqual("archive", nav.active.key)
        nav.buttons.button(0).click()
        self.assertEqual("home", nav.active.key)
        nav.buttons.button(6).click()
        self.assertEqual("archive", nav.active.key)
        nav.pages.activated.emit(nav.pages.findData("privacy"))
        self.assertEqual("privacy", nav.active.key)
        nav.find.click()
        picker = nav.picker
        picker.query.setText("AI 问答")
        self.assertEqual(2, picker.results.count())
        QTest.keyClick(picker.query, Qt.Key_Down)
        QTest.keyClick(picker.query, Qt.Key_Return)
        self.assertEqual("assistant", nav.active.key)

    def test_offscreen_layout_compacts_without_hiding_controls(self):
        w, nav = self.window, self.nav
        w.show()
        for width, height, rail in ((900, 640, 55), (1140, 800, 132), (900, 640, 55)):
            w.resize(width, height)
            self.app.processEvents()
            self.assertEqual((width, height), (w.width(), w.height()))
            self.assertEqual(rail, nav.rail.width())
            for key in ("home", "timeline", "daily", "event-drafts", "cross", "hub", "sync", "privacy"):
                with self.subTest(key=key, width=width):
                    nav.go(key)
                    self.app.processEvents()
                    page = nav.active.subpage or nav.active.page
                    self.assertGreaterEqual(page.width(), page.minimumSizeHint().width())
                    self.assertTrue(page.isVisible())
                    self.assertGreaterEqual(w.tabs.width(), 790)
                    self.assertLessEqual(nav.find.geometry().right(), nav.width())
                    if key == "sync":
                        self.assertEqual(width == 900, w.sync_page.scroll.verticalScrollBar().maximum() > 0)
            self.assertFalse(w.grab().isNull())

    def test_synthetic_session_lock_clears_drafts_and_picker(self):
        w, nav = self.window, self.nav
        nav.go("event-drafts")
        event = w.memory_page.event_memory
        before = self.store.db.total_changes
        self.assertFalse(event.draft)
        event.demo.setChecked(True)
        self.assertIsNotNone(event.draft)
        self.assertFalse(event.save.isEnabled())
        self.assertEqual(before, self.store.db.total_changes)
        nav.go("cross")
        w.memory_page.cross_review.demo.setChecked(True)
        self.assertTrue(w.memory_page.cross_review.preview.toPlainText())
        nav.find.click()
        self.assertIsNotNone(nav.picker)
        message = main.windows.w.MSG()
        message.message = 0x2b1
        message.wParam = 7  # Windows session lock; do not actually lock the desktop.
        w.nativeEvent(b"windows_generic_MSG", ctypes.addressof(message))
        self.assertIsNone(nav.picker)
        self.assertFalse(event.draft)
        self.assertFalse(event.demo.isChecked())
        self.assertFalse(w.memory_page.cross_review.preview.toPlainText())
        self.assertFalse(w.memory_page.cross_review.demo.isChecked())
        self.assertFalse(w.recording)
        self.assertIsNone(w.sync_page.listener)
        self.capture.assert_not_called()
