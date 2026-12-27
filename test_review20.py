"""Local-first review evidence, safe paging and foreground-update regression."""

from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from activity import ALL, Store, Tracker
from archive_page import backup
from cross_review_page import CrossReview
from media_sync import Media
import cross_review as review
import hub
import memory
import retention
import review_sources as sources


def host(store):
    return SimpleNamespace(store=store, confirm=Mock(return_value=True), assistant_page=Mock(),
                           sync_page=SimpleNamespace(core=SimpleNamespace(media=Media(store))))


def capture(store):
    now = datetime.now().astimezone().replace(hour=10, minute=30, second=2, microsecond=0)
    epoch, offset = int(now.timestamp()), int(now.utcoffset().total_seconds() // 60)
    tracker = Tracker(store)
    tracker.mode = ALL
    tracker.sample(epoch - 2, 0, offset, "synthetic-editor.exe")
    tracker.sample(epoch, 2, offset, "synthetic-editor.exe")
    memory.note(store.db, "本机合成参照", "确认前不能写入回顾", now.replace(tzinfo=None))
    return tracker, epoch, offset


class DurableEvidence(unittest.TestCase):
    def setUp(self):
        self.store = review.example(date.today())
        self.db = self.store.db
        self.addCleanup(self.db.close)
        self.day = date.today().isoformat()
        self.anchor = review.anchors(self.db, self.day, "audio")[0]
        self.matches, _ = review.nearby(self.db, self.anchor, {"notes", "local"}, 15)

    def save(self):
        return sources.save(self.store, self.anchor, self.matches, review.draft(self.anchor, self.matches))

    def test_read_only_search_legacy_and_literal_keyword(self):
        memory.note(self.db, review.TITLE + "legacy", "A%_b旧回顾", datetime.now())
        before = self.db.total_changes
        result = sources.search(self.db, self.day, self.day, "a%_B")
        self.assertEqual(len(result), 1)
        saved = sources.load(self.db, result[0].uid)
        self.assertEqual(saved.body, "A%_b旧回顾")
        self.assertFalse(saved.references)
        self.assertIn("旧版", saved.reference_status)
        self.assertEqual(sources.search(self.db, self.day, self.day, "' OR 1=1 --"), [])
        self.assertEqual(self.db.total_changes, before)
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (sources.TABLE,)).fetchone())
        with self.assertRaises(ValueError):
            sources.search(self.db, "2000-01-01", self.day)

    def test_link_integrity_deletion_and_revised_source(self):
        uid = self.save()
        self.assertEqual(uid, self.save())
        saved = sources.load(self.db, uid)
        self.assertEqual(len(saved.references), 1 + len(self.matches))
        encoded, = self.db.execute("SELECT payload FROM review_note_sources WHERE note_id=?", (uid,)).fetchone()
        self.assertNotIn("联调结果", encoded)
        self.assertNotIn("编辑器.exe", encoded)
        note = next(r for r in saved.references if r.kind == "notes")
        self.assertIn("联调结果", sources.resolve(self.db, note).body)
        with self.db:
            self.db.execute(
                "UPDATE notes SET title=?,body='新版不得交给旧引用' WHERE id=?",
                (review.TITLE + "新版", *note.key),
            )
        stale = sources.resolve(self.db, note)
        self.assertIn("已修改", stale.status)
        self.assertEqual((stale.item, stale.body), (None, ""))
        with self.db:
            self.db.execute("DELETE FROM notes WHERE id=?", note.key)
        self.assertIn("已删除", sources.resolve(self.db, note).status)
        self.assertEqual(sources.load(self.db, uid).body, saved.body)
        with self.db:
            self.db.execute("UPDATE notes SET body='本笔记也被编辑' WHERE id=?", (uid,))
        self.assertIn("不再对应", sources.load(self.db, uid).reference_status)
        with self.db:
            self.db.execute("DELETE FROM notes WHERE id=?", (uid,))
        self.assertIsNone(sources.load(self.db, uid))
        self.assertEqual(self.db.execute("SELECT count(*) FROM review_note_sources").fetchone()[0], 0)

    def test_archive_compound_key_never_substitutes(self):
        stamp = int(self.anchor.start.timestamp())
        with self.db:
            self.db.executemany(
                "INSERT INTO archive VALUES(?,?,?,?,?,?,?)",
                [(name, "same-id", self.day, "same.exe", stamp, stamp + 2, 0) for name in ("A", "B")],
            )
        self.matches, _ = review.nearby(self.db, self.anchor, {"archive"}, 0)
        uid = self.save()
        _, a, b = sources.load(self.db, uid).references
        self.assertEqual([a.key, b.key], [("A", "same-id"), ("B", "same-id")])
        with self.db:
            self.db.execute("DELETE FROM archive WHERE device='A'")
        self.assertIsNone(sources.resolve(self.db, a).item)
        self.assertEqual(sources.resolve(self.db, b).item.key, b.key)

    def test_keep_checked_preview_contract(self):
        with self.assertRaises(ValueError):
            sources.save(self.store, self.anchor, self.matches, "not the reviewed preview")
        self.assertEqual(len(sources.search(self.db, self.day, self.day)), 0)

    def test_flush_error_rolls_back_only_new_note(self):
        with patch.object(self.store, "flush", side_effect=OSError("synthetic write failure")):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual(sources.search(self.db, self.day, self.day), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM review_note_sources").fetchone()[0], 0)
        uid = self.save()
        with patch.object(self.store, "flush", side_effect=OSError("synthetic write failure")):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual(sources.load(self.db, uid).note.uid, uid)

    @unittest.skipUnless(os.name == "nt", "requires Windows DPAPI")
    def test_encrypted_vault_reopen_and_lazy_index(self):
        from vault import Vault

        with tempfile.TemporaryDirectory() as path:
            profile = Path(path)
            old = Vault(profile)
            capture(old)
            old.flush()
            old.db.close()
            newer = Vault(profile)
            self.assertFalse(newer.db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name=?", (sources.TABLE,)
            ).fetchone())
            anchor = review.anchors(newer.db, self.day, "notes")[0]
            matches, _ = review.nearby(newer.db, anchor, {"local"}, 5)
            uid = sources.save(newer, anchor, matches, review.draft(anchor, matches))
            newer.db.close()
            self.assertNotIn(b"synthetic-editor.exe", (profile / "activity.ltdata").read_bytes())
            reopened = Vault(profile)
            try:
                saved = sources.load(reopened.db, uid)
                self.assertEqual(len(saved.references), 2)
                self.assertIn("synthetic-editor.exe", sources.resolve(reopened.db, saved.references[1]).body)
            finally:
                reopened.db.close()

    def test_prune_note_and_restore_legacy_archive(self):
        uid = self.save()
        other = Store(":memory:")
        self.addCleanup(other.db.close)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            backup(self.store, folder, "test-only-reference")
            backup(other, folder, "test-only-reference", restore=True)
        restored = sources.load(other.db, uid)
        self.assertEqual(restored.body, sources.load(self.db, uid).body)
        self.assertEqual(restored.references, ())
        self.assertIn("归档恢复", restored.reference_status)
        tomorrow = date.today() + timedelta(days=1)
        with self.db:
            retention.prune(self.db, {"notes": 1}, tomorrow)
        self.assertIsNone(sources.load(self.db, uid))
        self.assertEqual(self.db.execute("SELECT count(*) FROM review_note_sources").fetchone()[0], 0)


class ReviewQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def panel(self, store):
        p = CrossReview(host(store), Mock())
        self.addCleanup(store.db.close)
        self.addCleanup(p.deleteLater)
        self.addCleanup(p.lock)
        return p

    def test_tracker_extension_does_not_clear_checked_or_unchecked_draft(self):
        for checked in (True, False):
            with self.subTest(checked=checked):
                store = Store(":memory:")
                tracker, now, offset = capture(store)
                p = self.panel(store)
                p.kind.setCurrentIndex(1)
                p.search()
                self.assertEqual(len(p.matches), 1)
                cell = p.table.item(1, 0)
                cell.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                before = p.preview.toPlainText()
                item = p.matches[0].item
                tracker.sample(now + 2, 4, offset, "synthetic-editor.exe")
                self.assertTrue(p.validate())
                self.assertEqual(p.table.rowCount(), 2)
                self.assertEqual(p.preview.toPlainText(), before)
                self.assertEqual(len(p.selected()), int(checked))
                self.assertIn("00:00:02", review.original(store.db, item))
                with store.db:
                    store.db.execute("UPDATE activity_intervals SET end=start+1 WHERE id=?", item.key)
                self.assertFalse(p.validate())
                self.assertEqual(p.preview.toPlainText(), "")

    def test_end_extension_during_confirm_keeps_snapshot_but_edit_disables_save(self):
        store = Store(":memory:")
        tracker, now, offset = capture(store)
        p = self.panel(store)
        p.kind.setCurrentIndex(1)
        p.search()
        item = p.matches[0].item
        p.host.confirm.side_effect = lambda *_: tracker.sample(now + 2, 4, offset, "synthetic-editor.exe") or True
        p.keep()
        uid, = store.db.execute("SELECT note_id FROM review_note_sources").fetchone()
        saved = sources.load(store.db, uid)
        self.assertEqual(sources.resolve(store.db, saved.references[1]).item.end, item.end)
        with store.db:
            store.db.execute("INSERT INTO tags VALUES (?, '新版类别', '合成项目')", item.key)
        self.assertFalse(p.validate())
        self.assertIn("已修改", sources.resolve(store.db, saved.references[1]).status)

    def test_density_full_totals_and_cross_page_stable_choices(self):
        day = date.today()
        example = review.example(day)
        self.addCleanup(example.db.close)
        e = json.loads(example.db.execute("SELECT payload FROM hub_events WHERE kind='audio'").fetchone()[0])
        store = Store(":memory:")
        hub.commit(store.db, [hub.validate(e)])
        start = int(hub.instant(e["start"]).timestamp())
        with store.db:
            store.db.executemany(
                "INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)",
                [(f"local-{i}", day.isoformat(), "dense.exe", start + i, start + i + 1, 0)
                 for i in range(review.MAX_BROWSE + 41)],
            )
        p = self.panel(store)
        p.search()
        self.assertEqual(p.count, 1001)
        self.assertEqual(len(p.all_matches), 960)
        self.assertIn("00:16:41", p.full_analysis.text())  # not just first page or browse limit
        self.assertIn("00:02:00", p.analysis.text())
        self.assertIn("优先浏览 960", p.notice.text())
        first = p.matches[0].item.key
        p.table.item(1, 0).setCheckState(Qt.Unchecked)
        p.match_next.click()
        self.assertEqual(p.match_page, 1)
        self.assertEqual(p.table.item(1, 0).checkState(), Qt.Unchecked)
        second = p.matches[0].item.key
        p.table.item(1, 0).setCheckState(Qt.Checked)
        p.match_prev.click()
        self.assertEqual(p.matches[0].item.key, first)
        self.assertEqual(p.table.item(1, 0).checkState(), Qt.Unchecked)
        self.assertIn(second, [m.item.key for m in p.selected()])
        p.pick(review.MAX_MATCHES + 1)
        self.assertEqual(p.match_page, 1)
        self.assertEqual(p.table.currentRow(), 1)

    def test_overlong_draft_is_visible_but_cannot_be_confirmed(self):
        store = Store(":memory:")
        capture(store)
        day = date.today().isoformat()
        with store.db:
            store.db.executemany(
                "INSERT INTO notes VALUES(?,?,?,?,?)",
                [(f"long-{i}", day, "10:30:00", "甲" * 160, "乙" * 400) for i in range(321)],
            )
        p = self.panel(store)
        p.kind.setCurrentIndex(1)
        p.search()
        self.assertTrue(p.save.isEnabled())
        p.apply_selection(1)
        self.assertGreater(len(p.preview.toPlainText()), sources.MAX_NOTE)
        self.assertIn("超过 100000 字", p.summary.text())
        self.assertFalse(p.save.isEnabled())
        p.keep()
        p.host.confirm.assert_not_called()
        self.assertEqual(sources.search(store.db, day, day), [])
        p.apply_selection(3)
        p.table.item(1, 0).setCheckState(Qt.Checked)
        self.assertTrue(p.save.isEnabled())

    def test_library_stale_source_and_lock_clear(self):
        store = review.example(date.today())
        p = self.panel(store)
        p.search()
        p.host.confirm.return_value = False
        p.keep()
        self.assertFalse(store.db.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (sources.TABLE,)).fetchone())
        p.host.confirm.return_value = True
        p.keep()
        p.tabs.setCurrentWidget(p.library)
        p.library.search()
        self.assertEqual(p.library.notes.count(), 1)
        self.assertEqual(p.library.references.count(), 5)
        p.library.references.setCurrentRow(0)
        self.assertIn("逐", p.library.note.toPlainText())
        self.assertIn("断网续传", p.library.original.toPlainText())
        with store.db:
            store.db.execute("DELETE FROM hub_events WHERE kind='audio'")
        p.library.validate()
        self.assertIn("已删除", p.library.original.toPlainText())
        self.assertNotIn("断网续传", p.library.original.toPlainText())
        self.assertTrue(p.library.note.toPlainText())
        p.demo.setChecked(True)
        p.library.search()
        self.assertEqual(p.library.notes.count(), 0)
        p.lock()
        self.assertFalse(p.library.original.toPlainText() or p.library.note.toPlainText())


if __name__ == "__main__":
    unittest.main()
