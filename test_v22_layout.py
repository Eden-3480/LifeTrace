"""Real compact shell and keyboard routes for v2.2; no user data or capture."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QCoreApplication,QEvent,Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from activity import Store
import main


class V22Layout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        cls.style=cls.app.styleSheet()
        cls.app.setStyleSheet(main.STYLE)

    @classmethod
    def tearDownClass(cls):
        cls.app.setStyleSheet(cls.style)

    def test_narrow_routes_two_themes_and_keyboard(self):
        store=Store(":memory:")
        with patch("windows.register",return_value=False), patch("windows.unlocked",return_value=True), \
                patch("windows.current",side_effect=AssertionError("unexpected real capture")) as capture:
            w=main.Window(store)
            try:
                w.timer.stop()
                w.maintenance.stop()
                w.show()
                w.resize(900,640)
                w.activateWindow()
                self.app.processEvents()
                for theme in ("light","dark"):
                    if theme=="dark":
                        w.navigation.theme.click()
                    self.app.processEvents()
                    for route in ("sync","transcribe","people","archive","event-drafts","evidence-report","mcp"):
                        with self.subTest(theme=theme,route=route):
                            w.navigation.go(route)
                            self.app.processEvents()
                            self.assertEqual((w.width(),w.height()),(900,640))
                            page=w.navigation.active.subpage or w.navigation.active.page
                            self.assertTrue(page.isVisible())
                            self.assertGreaterEqual(page.width(),page.minimumSizeHint().width())
                            self.assertGreaterEqual(page.height(),page.minimumSizeHint().height())
                            self.assertFalse(page.grab().isNull())
                # Actual keyboard locator, not a simulated direct function key result.
                for query,route in (("录音片段","transcribe"),("项目回顾","people"),("完整记忆迁移","archive"),("设备诊断","sync"), ("逐条收件","sync"), ("待校对","transcribe"), ("项目双周","people"), ("历史备份点","archive"), ("MCP双周","mcp")):
                    QTest.keyClick(w,Qt.Key_K,Qt.ControlModifier)
                    self.assertIsNotNone(w.navigation.picker)
                    w.navigation.picker.query.setText(query)
                    self.assertEqual(w.navigation.picker.results.count(),1)
                    QTest.keyClick(w.navigation.picker.query,Qt.Key_Return)
                    self.assertEqual(w.navigation.active.key,route)
                w.lock_tools()
                self.assertFalse(w.recording)
                self.assertIsNone(w.sync_page.listener)
                self.assertIsNone(w.mcp_access.broker)
                capture.assert_not_called()
            finally:
                w.quit_app()
                w.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
