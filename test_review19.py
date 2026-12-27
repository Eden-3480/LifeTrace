"""Exercise cross-device navigation and interactive evidence without real devices."""

import hashlib
import json
import os
import unittest
from datetime import date, timedelta
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
import main
import cross_review as review
import hub
import memory


class Desk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.day = date.today()
        self.store = review.example(self.day)
        self.db = self.store.db
        self.w = main.Window(self.store)
        self.addCleanup(self.w.quit_app)
        self.w.timer.stop()
        self.w.maintenance.stop()
        self.page = self.w.memory_page
        self.panel = self.page.cross_review
        self.w.tabs.setCurrentWidget(self.page)
        self.page.tabs.setCurrentWidget(self.panel)
        self.panel.search()

    def audio(self):
        return json.loads(
            self.db.execute("SELECT payload FROM hub_events WHERE kind='audio'").fetchone()[0]
        )

    def test_query_literal_full_text_and_lock(self):
        p = self.panel
        memory.note(self.db, "重复标题", "正" * 600 + "a%_B联调")
        memory.note(self.db, "重复标题", "普通内容")
        p.kind.setCurrentIndex(1)
        p.query.setText("A%_b")
        p.search()
        self.assertEqual(len(p.choices), 1)
        self.assertIn("a%_B", p.original.toPlainText())
        p.query.setText("' OR 1=1 --")
        p.search()
        self.assertIsNone(p.anchor)
        p.kind.setCurrentIndex(0)
        p.query.setText("断网续传")
        p.search()
        self.assertEqual(len(p.choices), 1)
        p.filters["health"].setChecked(True)
        p.search()
        self.page.lock()
        self.assertFalse(p.query.text() or p.timeline.targets or p.timeline.lanes or p.analysis.text())
        self.assertFalse(p.filters["health"].isChecked())

    def test_paging_and_identity(self):
        p = self.panel
        with self.db:
            self.db.executemany(
                "INSERT INTO notes VALUES(?,?,?,?,?)",
                ((f"id-{i:04}", str(self.day), "11:30:00", "同名", "记录" + str(i)) for i in range(207)),
            )
        p.kind.setCurrentIndex(1)
        p.search()
        self.assertEqual(len(p.choices), 200)
        p.next.click()
        self.assertEqual(p.anchor.key, ("id-0200",))
        self.assertEqual(len(p.choices), 8)
        p.prev.click()
        self.assertEqual(p.anchor.key, ("id-0000",))
        self.assertTrue(self.page.open_review("notes", "id-0205"))
        self.assertIn("记录205", p.original.toPlainText())
        self.assertFalse(self.page.open_review("notes", "missing"))
        self.assertFalse(p.preview.toPlainText() or p.choices)

    def test_bulk_clipped_totals_and_preview(self):
        p = self.panel
        p.apply_selection(2)
        self.assertEqual(len(p.selected()), 2)
        self.assertIn("00:13:30", p.analysis.text())
        self.assertNotIn("日历.exe", p.preview.toPlainText())
        p.apply_selection(3)
        self.assertFalse(p.save.isEnabled())
        self.assertEqual(list(p.timeline.lanes), ["参照"])
        p.apply_selection(1)
        self.assertEqual(len(p.selected()), 4)
        self.assertIn(p.analysis.text(), p.preview.toPlainText())
        for i, m in enumerate(p.matches, 1):
            if m.item.kind == "phone":
                p.table.item(i, 0).setCheckState(Qt.Unchecked)
        self.assertNotIn("移动文档", p.preview.toPlainText())
        self.assertNotIn("手机", p.timeline.lanes)
        self.assertNotIn("移动文档", p.analysis.text())

    def test_timeline_click_and_source_cleanup(self):
        p = self.panel
        self.w.show()
        p.tabs.setCurrentIndex(2)
        self.app.processEvents()
        rect, idx, item = next(t for t in p.timeline.targets if t[2].kind == "phone")
        QTest.mouseClick(p.timeline, Qt.LeftButton, pos=rect.center().toPoint())
        self.assertEqual(p.table.currentRow(), idx)
        self.assertIn(item.title, p.original.toPlainText())
        self.assertEqual(p.tabs.currentIndex(), 0)
        self.db.execute("DELETE FROM hub_events WHERE kind='phone'")
        self.page.reload()
        self.assertFalse(p.timeline.lanes or p.analysis.text() or p.save.isEnabled())

    def test_knowledge_opens_exact_note_and_refuses_stale_hit(self):
        k = self.page.knowledge
        self.page.tabs.setCurrentWidget(k)
        k.query.setText("星桥")
        k.search()
        self.assertTrue(k.hits)
        k.refs.setCurrentRow(0)
        k.review_button.click()
        self.assertEqual(self.panel.anchor.key, k.hits[0].uid)
        self.assertIs(self.page.tabs.currentWidget(), self.panel)
        self.page.tabs.setCurrentWidget(k)
        self.db.execute("DELETE FROM notes")
        k.review_button.click()
        self.assertIs(self.page.tabs.currentWidget(), k)
        self.assertIsNone(k.review_hit)

    def test_hub_jump_leaves_demo_without_cross_read(self):
        p = self.panel
        p.demo.setChecked(True)
        e = self.audio()
        self.w.tabs.setCurrentWidget(self.w.hub)
        self.w.hub.demo = False

        def click():
            d = QApplication.activeModalWidget()
            b = next((b for b in d.findChildren(QPushButton) if "跨设备回顾" in b.text()), None)
            if b:
                b.click()
            else:
                d.reject()

        QTimer.singleShot(0, click)
        self.w.hub.dialog("录音", "测试", e)
        self.assertIs(self.w.tabs.currentWidget(), self.page)
        self.assertIsNone(p.sandbox)
        self.assertEqual(p.anchor.key, (hub.validate(e)[0],))

    def test_playback_binding_and_invalidation(self):
        e = self.audio()
        e["id"] = hashlib.sha256(b"synthetic-media").hexdigest()
        e["source"] = "watch_audio"
        e["data"]["transcript"] = "[00:01] 准备\n[00:12] 核对"
        row = hub.validate(e)
        hub.commit(self.db, [row])
        with self.db:
            self.db.execute("INSERT INTO media_links VALUES(?,?,?)", (row[0], e["id"], ".wav"))
        p = self.panel
        self.assertTrue(p.focus_record("audio", row[0]))
        self.assertIsNotNone(p.playback.source)
        self.assertTrue(p.original.find("核对"))
        self.assertEqual(p.playback.offset, 12000)
        self.w.confirm = Mock(return_value=False)
        with patch("windows.unlocked", return_value=True), patch(
            "recording_review.local_runtime", return_value="test"
        ), patch.object(self.w.sync_page.core.media, "read") as read:
            p.playback.play()
            self.w.confirm.assert_called_once()
            read.assert_not_called()
        with self.db:
            self.db.execute("DELETE FROM media_links WHERE uid=?", (row[0],))
        with patch("windows.unlocked", return_value=True):
            self.page.reload()
        self.assertIsNone(p.playback.source)
        self.assertFalse(p.playback.isVisible())
        self.assertIsNotNone(p.anchor)
        self.page.lock()
        self.assertIsNone(p.playback.source)
        self.assertIsNone(p.playback.hit)

    def test_midnight_while_open(self):
        self.w.day = self.day - timedelta(days=1)
        self.panel.day.setMaximumDate(self.w.day)
        self.w.poll()
        self.assertEqual(self.panel.day.maximumDate().toPython(), self.day)

    def test_demo_permissions_stay_separate(self):
        p = self.panel
        p.demo.setChecked(True)
        p.filters["health"].setChecked(True)
        p.filters["bill"].setChecked(True)
        p.search()
        p.demo.setChecked(False)
        p.search()
        self.assertFalse(any(m.item.kind in ("health","bill") for m in p.matches))

    def test_demo_does_not_resolve_real_audio(self):
        p = self.panel
        with patch("audio_evidence.resolve") as resolve:
            p.demo.setChecked(True)
            p.read(0)
            resolve.assert_not_called()
            self.assertFalse(p.save.isEnabled())
