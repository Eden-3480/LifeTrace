"""Synthetic review scenarios. No recording device, model or personal database."""

from datetime import date, datetime, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from activity import Store
import cross_review as review
import hub
import memory
from memory_digest import digest
from memory_page import MemoryPage
from media_sync import Media


class Matching(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.db = self.store.db
        self.day = date(2026, 3, 1)
        self.start = datetime(2026, 3, 1, 0, 5, tzinfo=timezone(timedelta(hours=14)))
        self.add(6, self.start, 120, "anchor")
        self.anchor = review.anchors(self.db, self.day.isoformat(), "audio")[0]

    def add(self, index, start, seconds, uid):
        e = hub.demo(self.day)[index]
        e.update(start=start.isoformat(), end=(start + timedelta(seconds=seconds)).isoformat(), id=uid)
        if e["kind"] == "audio":
            e["data"].update(duration_ms=seconds * 1000, path="private/example.wav")
        hub.commit(self.db, [hub.validate(e, local_audio=True)])

    def test_offset_long_records_and_privacy(self):
        remote = self.start.astimezone(timezone(timedelta(hours=-12)))
        self.add(7, remote, 400, "remote")
        self.add(0, remote - timedelta(days=23), 24 * 86400, "long")
        self.add(9, remote + timedelta(seconds=1), 0, "bill")
        matches, n = review.nearby(self.db, self.anchor, {"phone"}, 0)
        self.assertEqual(n, 1)
        self.assertEqual(matches[0].seconds, 120)
        self.assertNotEqual(matches[0].item.start.date(), self.day)
        self.assertNotIn("private/", review.draft(self.anchor, matches))
        self.assertNotIn("校园餐厅", review.draft(self.anchor, matches))
        matches, n = review.nearby(self.db, self.anchor, {"health", "bill"}, 0)
        self.assertEqual(n, 2)
        self.assertEqual([m.relation for m in matches], ["重叠", "同时"])

    def test_boundaries(self):
        for index, offset, duration, uid in (
            (7, -60, 60, "ends"),
            (7, 120, 5, "begins"),
            (9, 0, 0, "start"),
            (9, 120, 0, "end"),
            (9, 119.8, 0, "inside"),
            (9, -300, 0, "near"),
            (9, -300.1, 0, "far"),
        ):
            self.add(index, self.start + timedelta(seconds=offset), duration, uid)
        matches, n = review.nearby(self.db, self.anchor, {"phone", "bill"}, 0)
        self.assertEqual(n, 2)
        self.assertTrue(all(m.relation == "同时" for m in matches))
        matches, n = review.nearby(self.db, self.anchor, {"phone", "bill"}, 5)
        self.assertEqual(n, 6)
        self.assertEqual(matches[0].seconds, 300)
        self.assertEqual([m.relation for m in matches].count("之后"), 2)

    def test_rank_before_limit(self):
        for i in range(140):
            self.add(7, self.start + timedelta(seconds=130 + i), 1, str(i))
        self.add(7, self.start, 22, "concurrent")
        matches, n = review.nearby(self.db, self.anchor, {"phone"}, 15)
        self.assertEqual((len(matches), n), (review.MAX_MATCHES, 141))
        self.assertEqual(matches[0].relation, "重叠")
        self.assertEqual(matches[-1].seconds, 128)

    def test_archive_keys_and_stale_source(self):
        a = int(self.start.timestamp())
        with self.db:
            for device in ("one", "two"):
                self.db.execute(
                    "INSERT INTO archive VALUES (?,?,?,?,?,?,?)",
                    (device, "same", self.day.isoformat(), "tool.exe", a, a + 60, 840),
                )
        matches, n = review.nearby(self.db, self.anchor, {"archive"}, 0)
        self.assertEqual(n, 2)
        with self.db:
            self.db.execute("DELETE FROM archive WHERE device='one'")
        with self.assertRaises(ValueError):
            review.original(self.db, matches[0].item)
        self.assertIn("tool.exe", review.original(self.db, matches[1].item))

    def test_note_anchor_is_local_and_review_not_reused(self):
        wall = self.start.astimezone().replace(tzinfo=None)
        memory.note(self.db, "话题", "原文", wall)
        memory.note(self.db, review.TITLE + "话题", "旧回顾", wall)
        items = review.anchors(self.db, wall.date().isoformat(), "notes")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].start, self.start)
        matches, n = review.nearby(self.db, items[0], {"audio"}, 0)
        self.assertEqual(n, 1)
        self.assertEqual(matches[0].relation, "同时")
        with self.db:
            self.db.execute("UPDATE notes SET body='修改后' WHERE title='话题'")
        with self.assertRaises(ValueError):
            review.nearby(self.db, items[0], {"audio"}, 5)


class ReviewPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.store = review.example(date.today())
        self.db = self.store.db
        self.addCleanup(self.db.close)
        self.host = SimpleNamespace(
            store=self.store,
            assistant_page=Mock(),
            confirm=Mock(return_value=True),
            sync_page=SimpleNamespace(core=SimpleNamespace(media=Media(self.store))),
        )
        self.page = MemoryPage(self.host)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.lock)
        self.panel = self.page.cross_review
        self.panel.search()

    def test_demo_and_lock(self):
        p = self.panel
        before = self.db.total_changes
        p.demo.setChecked(True)
        self.assertEqual(len(p.matches), 4)
        self.assertFalse(p.save.isEnabled())
        p.keep()
        self.page.lock()
        self.assertFalse(p.demo.isChecked())
        self.assertIsNone(p.sandbox)
        self.assertFalse(p.preview.toPlainText() or p.original.toPlainText())
        self.assertEqual(self.db.total_changes, before)

    def test_select_and_save_idempotently(self):
        p = self.panel
        self.assertTrue(p.save.isEnabled())
        self.assertNotIn("校园餐厅", p.preview.toPlainText())
        p.table.item(1, 0).setCheckState(Qt.Unchecked)
        self.assertNotIn("日历.exe", p.preview.toPlainText())
        self.host.confirm.return_value = False
        p.keep()
        self.assertFalse(
            self.db.execute("SELECT 1 FROM notes WHERE title LIKE ?", (review.TITLE + "%",)).fetchall()
        )
        self.host.confirm.return_value = True
        p.keep()
        p.keep()
        bodies = list(
            self.db.execute("SELECT body FROM notes WHERE title LIKE ?", (review.TITLE + "%",))
        )
        self.assertEqual(len(bodies), 1)
        self.assertNotIn("日历.exe", bodies[0][0])
        self.assertNotIn("已选依据", digest(self.db, date.today().isoformat()))
        self.db.execute("DELETE FROM hub_events")
        self.page.reload()
        self.assertFalse(p.save.isEnabled())
        self.assertFalse(p.original.toPlainText())
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 2)

    def test_delete_during_confirmation(self):
        def delete(*_):
            with self.db:
                self.db.execute("DELETE FROM hub_events WHERE kind='phone'")
            return True

        self.host.confirm.side_effect = delete
        self.panel.keep()
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)
        self.assertFalse(self.panel.preview.toPlainText())

    def test_same_kind_without_self_match_and_stale_choice(self):
        p = self.panel
        now = datetime.now().replace(hour=10, minute=21, second=0, microsecond=0)
        memory.note(self.db, "另一条笔记", "待核实", now)
        p.kind.setCurrentIndex(1)
        p.search()
        self.assertEqual(len(p.choices), 2)
        self.assertEqual([m.item.title for m in p.matches if m.item.kind == "notes"], ["另一条笔记"])
        p.filters["notes"].setChecked(False)
        p.search()
        self.assertFalse(any(m.item.kind == "notes" for m in p.matches))
        with self.db:
            self.db.execute("DELETE FROM notes WHERE title='另一条笔记'")
        self.page.reload()
        self.assertEqual(p.choice.count(), 0)
        self.assertFalse(p.preview.toPlainText())

    def test_filter_and_empty(self):
        p = self.panel
        for box in p.filters.values():
            box.setChecked(False)
        p.search()
        self.assertFalse(p.save.isEnabled())
        self.assertFalse(p.matches)
        p.kind.setCurrentIndex(1)
        self.assertIsNone(p.anchor)
        p.filters["audio"].setChecked(True)
        p.search()
        self.assertEqual([m.item.kind for m in p.matches], ["audio"])
        p.minutes.setCurrentIndex(0)
        p.search()
        self.assertFalse(p.matches)
