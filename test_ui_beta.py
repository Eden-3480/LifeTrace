"""Beta Windows shell, chart contrast and capture failure regressions."""
import ctypes
from datetime import date, datetime
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import Qt, QCoreApplication, QEvent, QTimer
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
import memory_tasks
from activity import Store
from chart_theme import accent, color, contrast
import main
import memory


class DesktopBeta(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        cls.style=cls.app.styleSheet()
        cls.app.setStyleSheet(main.STYLE)

    @classmethod
    def tearDownClass(cls):
        cls.app.setStyleSheet(cls.style)

    def setUp(self):
        self.store=Store(":memory:")
        self.enterContext(patch("windows.register",return_value=False))
        self.capture=self.enterContext(patch("windows.current",side_effect=AssertionError("real capture")))
        self.w=main.Window(self.store)
        self.w.timer.stop()
        self.w.maintenance.stop()
        self.addCleanup(self.dispose)
        self.w.show()
        self.w.activateWindow()
        self.app.processEvents()

    def dispose(self):
        self.w.quit_app()
        self.assertFalse(self.w.theme.installed)
        self.w.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def check_locked_confirmation(self, action):
        observed=[]
        def interrupt():
            box=QApplication.activeModalWidget()
            if not isinstance(box,QMessageBox):
                if box:
                    box.reject()
                return
            try:
                present="测试标题" in box.text()
                self.w.lock_tools()
                observed.append((present,box.isVisible(),box.text()==""))
            finally:
                if box.isVisible():
                    box.reject()
        confirm=self.w.confirm
        def on_confirm(*args):
            QTimer.singleShot(0,interrupt)
            return confirm(*args)
        with patch.object(self.w,"confirm",side_effect=on_confirm):
            action()
        self.assertEqual(observed,[(True,False,True)])

    def test_wide_home_uses_available_space_for_status(self):
        self.w.resize(1060, 730)
        self.app.processEvents()
        for status in (self.w.home.capture, self.w.privacy_state):
            self.assertTrue(status.isVisible())
            self.assertGreater(status.width(), self.w.width() // 3)

    def test_confirmation_default_and_explicit_choice(self):
        for button in (QMessageBox.No,QMessageBox.Yes):
            observed=[]
            def choose():
                box=QApplication.activeModalWidget()
                observed.append((box.defaultButton() is box.button(QMessageBox.No),
                                 box.textFormat()==Qt.PlainText))
                box.button(button).click()
            QTimer.singleShot(0,choose)
            self.assertEqual(self.w.confirm("确认","<b>合成标题</b>"),button==QMessageBox.Yes)
            self.assertEqual(observed,[(True,True)])
            self.assertFalse(self.w.confirmations)

    def test_lock_in_task_save_confirmation(self):
        page=self.w.memory_page.tasks
        def fill():
            page.dialog.title.setText("测试标题")
            page.dialog.ready()
        QTimer.singleShot(0,fill)
        self.check_locked_confirmation(lambda:page.create("task"))
        self.assertFalse(self.store.db.execute("SELECT 1 FROM notes").fetchone())

    def test_lock_in_task_transition_confirmation(self):
        page=self.w.memory_page.tasks
        task=memory_tasks.create(self.store,"task",memory_tasks.Draft("测试标题"))
        page.search(select=task.uid)
        self.check_locked_confirmation(page.transition)
        self.assertEqual(memory_tasks.load(self.store.db,task.uid).task,task)

    def test_new_task_route_and_keyboard_focus(self):
        w=self.w
        nav=w.navigation
        self.assertEqual("home",nav.active.key)
        QTest.keyClick(w,Qt.Key_F6)
        self.assertIs(self.app.focusWidget(),nav.buttons.button(0))
        QTest.keyClick(nav.buttons.button(0),Qt.Key_Down)
        self.assertIs(self.app.focusWidget(),nav.buttons.button(1))
        self.assertEqual("home",nav.active.key)
        QTest.keyClick(nav.buttons.button(1),Qt.Key_Return)
        self.assertEqual("timeline",nav.active.key)
        QTest.keyClick(w,Qt.Key_3,Qt.ControlModifier)
        self.assertEqual("数字记忆",nav.title.text())
        QTest.keyClick(w,Qt.Key_F,Qt.ControlModifier|Qt.ShiftModifier)
        self.assertIs(self.app.focusWidget(),w.content_search.query)
        nav.go("tasks")
        self.assertIs(w.memory_page.tabs.currentWidget(),w.memory_page.tasks)
        QTest.keyClick(w,Qt.Key_F6)
        QTest.keyClick(w,Qt.Key_F6,Qt.ShiftModifier)
        self.assertTrue(w.memory_page.tasks.isAncestorOf(self.app.focusWidget()))
        w.memory_page.tasks.keyword.setText("仅合成词")
        m=main.windows.w.MSG();m.message=0x2b1;m.wParam=7
        w.nativeEvent(b"windows_generic_MSG",ctypes.addressof(m))
        self.assertFalse(w.memory_page.tasks.keyword.text())

    def test_privacy_chip_independent_switches(self):
        w=self.w
        self.assertIn("采集暂停 · 接收关闭",w.privacy_state.text())
        w.sync_page.listener=object()
        try:
            w.refresh_privacy()
            self.assertIn("仅数据接收",w.privacy_state.text())
            w.sync_page.core.media.enabled=True
            w.refresh_privacy()
            self.assertIn("接收含录音",w.privacy_state.text())
            self.assertIn("模型需确认",w.privacy_state.text())
        finally:
            w.sync_page.listener=None
            w.sync_page.core.media.enabled=False
        w.refresh_privacy()
        self.assertIn("接收关闭",w.privacy_state.text())
        self.capture.assert_not_called()

    def test_first_run_offline_example_and_source_round_trip(self):
        w=self.w
        w.resize(900,640)
        self.app.processEvents()
        guide=w.home.offline_example
        self.assertTrue(guide.isVisible())
        self.assertTrue(w.home.welcome.rect().contains(guide.mapTo(w.home.welcome,guide.rect().bottomRight())))
        before=self.store.db.total_changes
        guide.setFocus()
        QTest.keyClick(guide,Qt.Key_Space)
        self.app.processEvents()
        review=w.memory_page.cross_review
        self.assertEqual(w.navigation.active.key,"cross")
        self.assertIsNone(QApplication.activeModalWidget())
        self.assertIsNot(review.db(),self.store.db)
        self.assertTrue(review.demo.isChecked())
        self.assertFalse(review.save.isEnabled())
        self.assertEqual(review.tabs.currentIndex(),review.timeline_tab)
        self.assertIs(self.app.focusWidget(),review.timeline)
        review.timeline.grab()
        QTest.keyClick(review.timeline,Qt.Key_Home)
        QTest.keyClick(review.timeline,Qt.Key_Return)
        self.assertIn("星桥 · 项目评审",review.original.toPlainText())
        self.assertIs(self.app.focusWidget(),review.original)
        QTest.keyClick(review.to_timeline,Qt.Key_Space)
        self.assertIs(self.app.focusWidget(),review.timeline)
        self.assertEqual(review.timeline.active,0)
        review.demo.click()
        self.assertIsNone(review.sandbox)
        self.assertFalse(review.original.toPlainText())
        self.assertEqual(self.store.db.total_changes,before)
        self.assertFalse(w.recording)
        self.assertIsNone(w.sync_page.listener)
        self.capture.assert_not_called()

    def test_charts_dark_surface_contrast_and_timeline_keyboard(self):
        w=self.w
        w.home.mode.setChecked(True)
        w.navigation.theme.click()
        for width,height in ((900,640),(1140,800)):
            w.resize(width,height)
            self.app.processEvents()
            self.assertEqual((w.width(),w.height()),(width,height))
            chart=w.home.timeline
            self.assertEqual(chart.grab().toImage().pixelColor(0,0),color(chart,"surface"))
            self.assertGreaterEqual(contrast(color(chart,"text"),color(chart,"surface")),4.5)
            self.assertGreaterEqual(contrast(color(chart,"muted"),color(chart,"surface")),4.5)
            for ink in ("#138876","#537cdc","#9364c4","#c65b80","#da8335"):
                self.assertGreaterEqual(contrast(accent(chart,ink),color(chart,"track")),3)
        w.navigation.theme.click()
        self.app.processEvents()
        self.assertEqual(w.home.timeline.grab().toImage().pixelColor(0,0),QColor("white"))
        w.home.mode.setChecked(False)
        w.navigation.go("cross")
        review=w.memory_page.cross_review
        review.demo.setChecked(True)
        review.tabs.setCurrentIndex(2)
        self.app.processEvents()
        review.timeline.grab()
        self.assertTrue(review.timeline.targets)
        chosen=[]
        review.timeline.picked.connect(chosen.append)
        QTest.keyClick(review.timeline,Qt.Key_Home)
        QTest.keyClick(review.timeline,Qt.Key_Right)
        target=review.timeline.targets[review.timeline.active][1]
        QTest.keyClick(review.timeline,Qt.Key_Return)
        self.assertEqual(chosen[-1],target)
        review.lock()
        self.assertFalse(review.timeline.targets)
        self.assertNotIn("星桥",review.timeline.accessibleDescription())

    def test_start_first_flush_failure_restores_flags_and_never_samples(self):
        w=self.w
        initial=w._capture_flags()
        with patch.object(self.store,"flush",side_effect=OSError("synthetic failure")):
            w.toggle.click()
        self.assertFalse(w.recording)
        self.assertFalse(w.session.active)
        self.assertEqual(w._capture_flags(),initial)
        self.assertFalse(self.store.get("started_once",False))
        self.assertFalse(self.store.rows(date.today().isoformat()))
        self.assertTrue(w.status.text().startswith("已停止"))
        self.capture.assert_not_called()

    def test_pause_clock_rollback_discards_and_retry_cleans_marker(self):
        w=self.w
        w.session.start()
        w.recording=True
        w.tracker.floor=int(datetime.now().timestamp())+1000
        with patch("windows.unlocked",return_value=True):
            w.toggle.click()
        self.assertFalse(w.recording)
        self.assertIsNone(w.tracker.app)
        self.assertIn("时间回退",w.status.text())
        self.assertFalse(self.store.rows(date.today().isoformat()))
        self.assertTrue(self.store.get("capture_open",False))
        self.assertTrue(w.stop())
        self.assertFalse(self.store.get("capture_open",True))

    def test_lock_storage_failure_stops_and_clears_even_if_finish_fails(self):
        w=self.w
        w.session.start()
        self.store.set(resume_session=False)
        w.recording=True
        w.navigation.go("content-search")
        w.content_search.query.setText("仅合成词")
        w.memory_page.tasks.keyword.setText("仅合成待办")
        message=main.windows.w.MSG();message.message=0x2b1;message.wParam=7
        with patch.object(self.store,"flush",side_effect=OSError("synthetic failure")):
            w.nativeEvent(b"windows_generic_MSG",ctypes.addressof(message))
        self.assertFalse(w.recording)
        self.assertTrue(w.session.interrupted)
        self.assertTrue(self.store.get("capture_open",False))
        self.assertFalse(w.content_search.query.text() or w.memory_page.tasks.keyword.text())
        self.assertIsNone(w.sync_page.listener)
        self.assertIn("已停止",w.status.text())
        self.assertTrue(w.stop())

    def test_pause_write_failure_keeps_open_marker_and_blocks_delete(self):
        w=self.w
        memory.note(self.store.db,"合成记录","保留")
        w.session.start()
        w.recording=True
        with patch("windows.unlocked",return_value=False),patch.object(self.store,"flush",side_effect=OSError("synthetic failure")):
            self.assertFalse(w.stop())
        self.assertFalse(w.recording)
        self.assertTrue(self.store.get("capture_open",False))
        self.assertTrue(w.status.text().startswith("已停止"))
        with patch.object(w,"stop",return_value=False),patch.object(w,"confirm",return_value=True):
            w.remove(True)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM notes").fetchone()[0],1)
        self.assertTrue(w.stop())
        self.assertFalse(self.store.get("capture_open",True))
