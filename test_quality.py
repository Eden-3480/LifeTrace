from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from activity import Store
import hub
from hub_page import HubPage
import quality


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.day = date(2026, 1, 10)
        self.events = hub.demo(self.day)
        self.now = datetime(2026, 1, 10, 12, tzinfo=timezone.utc).timestamp()

    def load(self, events):
        day = self.day.isoformat()
        hub.commit(self.store.db, hub.stage(events, day, day)[0])
        return hub.timeline(self.store.db, day, day)

    def test_absent_prior_sources_and_silence(self):
        self.load(self.events)
        t = int(self.now)
        self.store.save("synthetic", "editor.exe", t, t + 60, 0)
        first = self.day + timedelta(days=1)
        previous = quality.history(self.store.db, first)
        self.assertEqual(len(previous), 10)
        checks, _ = quality.audit([], first, first + timedelta(days=2), previous, self.now + 86400*10)
        for check in checks:
            self.assertEqual(check.count, 0)
            self.assertEqual(check.silent, 0 if check.key[0] in ("bill", "audio") else 3)
        checks, _ = quality.audit([], first, first + timedelta(days=1), previous, self.now + 86400*10)
        self.assertFalse(any(c.silent for c in checks))
        checks, _ = quality.audit([], first, first + timedelta(days=4), previous, self.now)
        self.assertFalse(any(c.silent for c in checks))

    def test_duplicates_offsets_and_future_tolerance(self):
        original = self.events[5]
        duplicate = dict(original, device="second")
        for k in ("start", "end"):
            duplicate[k] = hub.instant(original[k]).astimezone(timezone.utc).isoformat()
        other = dict(original, device="third", data=dict(original["data"], value=7))
        rows = self.load([original, duplicate, other])
        end = hub.instant(original["end"]).timestamp()
        checks, flags = quality.audit(rows, self.day, self.day, {}, end-300)
        self.assertEqual(len(flags["duplicates"]), 2)
        self.assertFalse(flags["ahead"])
        self.assertEqual(sum(c.duplicates for c in checks), 2)
        _, flags = quality.audit(rows, self.day, self.day, {}, end-301)
        self.assertEqual(len(flags["ahead"]), 3)
        self.assertEqual(len(self.load([])), 3)

    def test_missing_runs_and_empty_kinds(self):
        rows = self.load(self.events[7:8])
        first, last = self.day - timedelta(days=2), self.day + timedelta(days=1)
        checks, _ = quality.audit(rows, first, last, {}, self.now)
        self.assertEqual({c.key[0] for c in checks}, set(hub.NAMES))
        phone = next(c for c in checks if c.count)
        self.assertEqual(list(phone.gaps(first, last)), [(first, self.day-timedelta(days=1)), (last, last)])
        self.assertEqual(list(phone.gaps(self.day, self.day)), [])

    def test_charts_use_wake_time_and_separate_sources(self):
        duplicate = dict(self.events[1], device="second")
        extra = dict(self.events[2], id="next", data=dict(self.events[2]["data"], value=80))
        rows = self.load(self.events + [duplicate, extra])
        measures = [key for key, _ in quality.series(rows) if isinstance(key, tuple)]
        self.assertEqual(len(measures), 6)
        sleep = next(k for k in measures if k[-1] == "sleep")
        points = quality.trend(rows, self.day, self.day, sleep)
        self.assertEqual(points[7][1], 455)
        self.assertIsNone(points[23][1])
        first = self.day - timedelta(days=1)
        for key, expected in [("foreground", 30), ("expense", 21.7), ("audio", 45),
                              (next(k for k in measures if k[-1] == "heart_rate"), 79)]:
            self.assertEqual(quality.trend(rows, first, self.day, key)[1][1], expected)
        steps = [quality.trend(rows, first, self.day, k)[1][1] for k in measures if k[-1] == "steps"]
        self.assertEqual(sorted(steps), [1250, 4630])
        points = quality.trend(rows, date.min, date.max, "events")
        self.assertLessEqual(len(points), 31)
        self.assertEqual(sum(len(r) for _, _, r in points), len(rows))

    def test_storage(self):
        self.assertIn("内存库", quality.storage(self.store))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"synthetic.data"
            path.write_bytes(bytes(1024))
            self.assertIn("1.0 KiB", quality.storage(SimpleNamespace(path=path)))
            self.assertIn("磁盘可用", quality.storage(SimpleNamespace(path=path)))

    def test_interaction_and_isolation(self):
        app = QApplication.instance() or QApplication([])
        page = HubPage(SimpleNamespace(store=self.store))
        self.addCleanup(page.close)
        page.resize(850, 470)
        page.show()
        page.mode.setChecked(True)
        self.assertEqual(page.grid.rowCount(), 12)
        page.period(7)
        page.views.setCurrentIndex(1)
        app.processEvents()
        chart = page.chart
        self.assertEqual(len(chart.points), 7)
        expected = chart.points[1][2]
        QTest.mouseClick(chart, Qt.LeftButton, pos=QPoint(int(chart.left+chart.step*1.5), 45))
        self.assertEqual(page.views.currentIndex(), 0)
        self.assertEqual(page.filtered, expected)
        page.reset.click()
        self.assertGreater(len(page.filtered), len(expected))
        page.views.setCurrentIndex(2)
        self.assertTrue(any(c.silent for c in page.checks))
        page.duplicates.click()
        self.assertEqual(len(page.filtered), 2)
        page.mode.setChecked(False)
        self.assertFalse(page.rows)
        self.assertFalse(page.chart.points)
        self.assertFalse(page.checks)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0], 0)
