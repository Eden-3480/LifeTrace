"""Synthetic data only. Exercise dashboard filters without opening a listener."""
from datetime import date
import os
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QDate, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTabWidget, QWidget

from activity import Store
import hub
from home_page import HomePage, interval
from hub_page import HubPage


class HomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.w = w = SimpleNamespace(store=Store(":memory:"), tabs=QTabWidget(),
                                     sync_page=QWidget(), memory_page=QWidget())
        w.sync_page.core = SimpleNamespace(devices={})
        w.sync_page.listener = None
        w.hub = HubPage(w)
        self.home = HomePage(w)
        for page, title in ((self.home, "首页"), (w.hub, "中心"), (w.sync_page, "同步"),
                            (w.memory_page, "记忆")):
            w.tabs.addTab(page, title)
        w.tabs.currentChanged.connect(self.changed)
        self.today = date.today()

    def changed(self, index):
        page = self.w.tabs.widget(index)
        if page in (self.home, self.w.hub):
            page.reload()

    def tearDown(self):
        if self.w.hub.demo:
            self.w.hub.mode.setChecked(False)
        self.w.tabs.close()
        self.w.tabs.deleteLater()
        self.w.store.db.close()

    def test_demo_shares_hub_and_preserves_personal_database(self):
        h, w = self.home, self.w
        changes = w.store.db.total_changes
        self.assertTrue(h.timeline.isHidden())
        h.try_demo.click()
        self.assertTrue(w.hub.mode.isChecked())
        self.assertFalse(h.timeline.isHidden())
        self.assertFalse(h.manage.isEnabled())
        self.assertEqual("4,630 步", h.health.amount.text())
        self.assertEqual("¥21.70", h.bills.amount.text())
        self.assertEqual(len(h.timeline.lanes), 5)
        self.assertIn("01:10:00", h.info.text())
        self.assertEqual(7, len(h.bills.chart.points))
        w.hub.mode.setChecked(False)
        self.assertFalse(h.mode.isChecked())
        self.assertEqual("暂无记录", h.health.amount.text())
        self.assertEqual(changes, w.store.db.total_changes)

    def test_navigation_resets_stale_filters_and_opens_correct_day(self):
        h, w = self.home, self.w
        w.tabs.resize(848, 500)
        w.tabs.show()
        w.hub.mode.setChecked(True)
        w.hub.views.setCurrentIndex(1)
        w.hub.search.setText("stale")
        h.date.setDate(QDate.currentDate().addDays(-1))
        self.app.processEvents()
        second_row = int((h.timeline.height() - 22) * .3)
        QTest.mouseClick(h.timeline, Qt.LeftButton, pos=QPoint(100, second_row))
        self.assertIs(w.tabs.currentWidget(), w.hub)
        self.assertEqual(w.hub.views.currentIndex(), 0)
        self.assertEqual(w.hub.start_day.date(), h.date.date())
        self.assertEqual(w.hub.search.text(), "")
        self.assertEqual(["phone", "phone"], [r["kind"] for r in w.hub.filtered])
        w.tabs.setCurrentWidget(h)
        QTest.keyClick(h.bills.chart, Qt.Key_Left)
        QTest.keyClick(h.bills.chart, Qt.Key_Left)
        QTest.keyClick(h.bills.chart, Qt.Key_Return)
        self.assertEqual(QDate.currentDate().addDays(-3), w.hub.start_day.date())
        self.assertEqual(2, len(w.hub.filtered))

    def test_source_isolation_sleep_clipping_refund_and_missing_days(self):
        h, w = self.home, self.w
        rows = hub.demo(self.today)
        steps = rows[1]
        refund = dict(rows[-1], id="r", data=dict(rows[-1]["data"], direction="refund"))
        items = [rows[0], steps, dict(steps, device="B", data=dict(steps["data"], value=500)),
                 rows[-1], refund]
        hub.commit(w.store.db, [hub.validate(e) for e in items])
        h.reload()
        self.assertEqual((0, 425), interval(dict(event=rows[0], day=str(self.today))))
        self.assertEqual(3, h.health.selector.count())
        self.assertEqual(500, h.health.chart.points[-1][1])
        self.assertIsNone(h.health.chart.points[0][1])
        self.assertEqual("¥3.20", h.bills.amount.text())
        h.health.chart.open()
        self.assertEqual(["B"], [r["event"]["device"] for r in w.hub.filtered])
        w.tabs.setCurrentWidget(h)
        h.bills.selector.setCurrentIndex(h.bills.selector.findData("refund"))
        h.bills.chart.open()
        self.assertEqual(["r"], [r["event"]["id"] for r in w.hub.filtered])

    def test_device_state_and_navigation(self):
        h, w = self.home, self.w
        w.sync_page.core.devices = {"fake": {"last": "2026-01-03T12:00:00+08:00"}}
        w.sync_page.listener = object()
        h.reload()
        self.assertEqual("接收中", h.receiver.text())
        self.assertIn("1 台", h.paired.text())
        self.assertIn("最近上报", h.last.text())
        h.manage.click()
        self.assertIs(w.tabs.currentWidget(), w.sync_page)
        w.tabs.setCurrentWidget(h)
        h.memory.click()
        self.assertIs(w.tabs.currentWidget(), w.memory_page)

    def test_refresh_on_data_change_and_guard_in_progress_import(self):
        h, w = self.home, self.w
        w.tabs.show()
        w.hub.job = object()
        h.tick()
        self.assertFalse(h.mode.isEnabled())
        w.hub.job = None
        h.tick()
        self.assertTrue(h.mode.isEnabled())
        hub.commit(w.store.db, [hub.validate(e) for e in hub.demo(self.today)])
        h.tick()
        self.assertEqual("¥21.70", h.bills.amount.text())
        w.store.delete()
        h.tick()
        self.assertEqual("暂无记录", h.bills.amount.text())

    def test_fits_small_window(self):
        h = self.home
        for on in (False, True):
            h.mode.setChecked(on)
            for width, height in ((848, 420), (1008, 540)):
                h.resize(width, height)
                self.app.processEvents()
                h.grab()
                self.assertLessEqual(h.minimumSizeHint().height(), height)
                self.assertLessEqual(h.minimumSizeHint().width(), width)
                self.assertGreaterEqual(h.bills.chart.height(), 65)
