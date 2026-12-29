"""Synthetic data only; test the same controls wired into the desktop page."""
import os
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QDate

import activity
import event_memory as em
import event_sources as refs
import sqlite3
from event_memory_page import EventMemoryPage, demo
import hub
import memory


ZONE = timezone(timedelta(hours=8))
DAY = date(2026, 2, 3)
AT = datetime(2026, 2, 3, 10, tzinfo=ZONE)


def add_hub(db, kind, uid, start, end, data):
    hub.commit(db, [hub.validate(dict(v=1, kind=kind, source="mock", device="test-device",
                                      id=uid, start=start.isoformat(), end=end.isoformat(),
                                      data=data), local_audio=True)])


class Events(unittest.TestCase):
    def setUp(self):
        self.store = activity.Store(":memory:")
        self.db = self.store.db
        self.addCleanup(self.db.close)

    def pc(self, key, minutes, length, *, project="", app="code.exe", at=AT):
        start = int(at.timestamp()) + 60 * minutes
        self.store.save(key, app, start, start + 60 * length, 480)
        if project:
            self.db.execute("INSERT INTO tags VALUES (?,?,?)", (key, "开发", project))

    def test_read_only_default_and_explicit_sources(self):
        self.pc("pc", 0, 10, project="星桥")
        other_zone = timezone(timedelta(hours=-8))
        a, b = (AT + timedelta(minutes=i) for i in (2, 6))
        add_hub(self.db, "phone", "m", a.astimezone(other_zone), b.astimezone(other_zone), {"app": "Mobile"})
        add_hub(self.db, "audio", "a", a, b, {"title": "#星桥 录音", "transcript": "待办：补充断网测试。",
                                             "duration_ms": 240000, "path": "C:/private/raw.wav"})
        add_hub(self.db, "bill", "b", b, b, {"direction": "expense", "amount_fen": 1500,
                                           "merchant": "秘密商户", "currency": "CNY", "category": ""})
        add_hub(self.db, "health", "h", b, b, {"metric": "steps", "value": 15, "unit": "count", "origin": "秘密设备"})
        memory.note(self.db, "#星桥 会议", "计划确认两轮联调。", b + timedelta(minutes=2))
        memory.note(self.db, em.SAVED + "旧草稿", "不应再次纳入", b)
        before = self.db.total_changes
        self.assertEqual(em.generate(self.db, DAY, DAY, zone=ZONE).source_count, 1)
        draft = em.generate(self.db, DAY, DAY, em.SOURCES.keys(), zone=ZONE)
        self.assertEqual(draft.source_count, 4)
        self.assertEqual(len(draft.events), 1)
        event = draft.events[0]
        self.assertEqual(event.title, "星桥")
        body = em.render_event(event, zone=ZONE)
        self.assertIn("待核实", body)
        self.assertIn("补充断网测试", body)
        self.assertIn("来源快照", body)
        for value in ("秘密商户", "秘密设备", "C:/private", "旧草稿"):
            self.assertNotIn(value, body)
        audio = next(p.ref for p in event.pieces if p.ref.kind == "audio")
        self.assertNotIn("C:/private", em.original(self.db, audio, ZONE))
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(em.generate(self.db, DAY, DAY, em.SOURCES, zone=ZONE), draft)
        with self.assertRaises(ValueError):
            em.generate(self.db, DAY, DAY, {"bill"}, zone=ZONE)

    def test_gaps_projects_and_time_union(self):
        for key, start, duration, project, app in (
            ("first", 0, 10, "星桥", "code.exe"),
            ("overlap", 7, 3, "星桥", "browser.exe"),
            ("same", 24, 5, "星桥", "code.exe"),
            ("competing", 28, 8, "灯塔", "code.exe"),
            ("different", 42, 5, "", "editor.exe"),
        ):
            self.pc(key, start, duration, project=project, app=app)
        events = em.generate(self.db, DAY, DAY, zone=ZONE).events
        self.assertEqual([len(e.pieces) for e in events], [3, 1, 1])
        self.assertEqual([e.title for e in events], ["星桥", "灯塔", "editor.exe"])
        self.assertIn("00:15:00", em.facts(events[0]))

    def test_week_clip_and_source_identity(self):
        at = AT.replace(hour=23, minute=57)
        add_hub(self.db, "phone", "cross-midnight", at, at + timedelta(minutes=7), {"app": "移动协作"})
        next_day = DAY + timedelta(days=1)
        events = em.generate(self.db, DAY, next_day, {"phone"}, zone=ZONE)
        self.assertEqual(len(events.events), 2)
        self.assertEqual(events.source_count, 1)
        left, right = (e.pieces[0] for e in events.events)
        self.assertEqual(left.end, right.start)
        self.assertIn('23:57–24:00', em.render_event(events.events[0], zone=ZONE))
        self.assertEqual(left.end - left.start, timedelta(minutes=3))
        self.assertEqual(right.end - right.start, timedelta(minutes=4))
        self.assertEqual(left.ref.identity(), right.ref.identity())
        end_only = em.generate(self.db, next_day, next_day, {"phone"}, zone=ZONE)
        self.assertEqual(end_only.events[0].pieces[0], right)

    def test_cross_year_shared_meeting_totals_and_privacy(self):
        midnight = datetime(2025, 12, 31, 23, 50, tzinfo=ZONE)
        first, last = midnight.date(), midnight.date() + timedelta(days=1)
        self.pc("pc-1", 0, 7, at=midnight, project="星桥")
        self.pc("pc-2", 7, 8, at=midnight, project="星桥")
        a, b = (midnight + timedelta(minutes=i) for i in (10, 20))
        foreign = timezone(timedelta(hours=-5))
        phone = dict(v=1, kind="phone", source="mock", device="phone", id="m",
                     start=a.astimezone(foreign).isoformat(), end=b.astimezone(foreign).isoformat(),
                     data={"app": "Mobile"})
        row = hub.validate(phone)
        self.assertEqual(hub.commit(self.db, [row]), 1)
        self.assertEqual(hub.commit(self.db, [row]), 0)
        add_hub(self.db, "audio", "A", midnight, b,
                {"title":"#星桥 会议", "transcript":"Synthetic meeting", "duration_ms":1200000, "path":""})
        memory.note(self.db, "#星桥 会议笔记", "确认待办", a + timedelta(minutes=2))
        add_hub(self.db, "bill", "private", a, a, {"direction":"expense", "amount_fen":9876543,
                "merchant":"PRIVATE_MERCHANT", "currency":"CNY", "category":"PRIVATE_TAG"})
        before = self.db.total_changes
        draft = em.generate(self.db, first, last, em.SOURCES, zone=ZONE)
        self.assertEqual(draft.source_count, 5)
        unit = 60 * 1_000_000
        self.assertEqual(em.foreground_totals(draft.events), tuple(x*unit for x in (15,10,5,20)))
        self.assertEqual(em.foreground_totals(draft.events[:1]), tuple(x*unit for x in (10,0,0,10)))
        self.assertEqual(em.foreground_totals(draft.events[1:]), tuple(x*unit for x in (5,10,5,10)))
        self.assertEqual(em.continuations(draft.events), ((1,2),))
        body = em.render_period(draft.events, first, last, zone=ZONE)
        self.assertIn("00:20:00",body)
        self.assertIn("同一来源跨越本地午夜",body)
        self.assertNotIn("PRIVATE_", body)
        self.assertNotIn("98765", body)
        self.assertEqual(before, self.db.total_changes)

    def test_partial_recording_does_not_disclose_unbounded_transcript(self):
        a = AT.replace(hour=23, minute=50)
        b = a+timedelta(minutes=20)
        add_hub(self.db,"audio","spanning",a,b,{"title":"SECRET_TITLE","transcript":"SECRET_BODY",
                "duration_ms":1200000,"path":""})
        draft = em.generate(self.db,DAY,DAY,{"audio"},zone=ZONE)
        piece = draft.events[0].pieces[0]
        self.assertNotIn("SECRET_",em.render_event(draft.events[0],zone=ZONE))
        bounds=(em._boundary(DAY,ZONE),em._boundary(DAY+timedelta(days=1),ZONE))
        self.assertNotIn("SECRET_",em.original(self.db,piece.ref,ZONE,bounds=bounds))
        both = em.generate(self.db,DAY,DAY+timedelta(days=1),{"audio"},zone=ZONE)
        self.assertIn("SECRET_BODY",em.render_event(both.events[0],zone=ZONE))

    def test_live_end_only_keeps_snapshot_and_tags_invalidate(self):
        t = activity.Tracker(self.store)
        t.mode = activity.ALL
        stamp = int(AT.timestamp())
        t.sample(stamp - 2, 0, 480, "editor.exe")
        t.sample(stamp, 2, 480, "editor.exe")
        draft = em.generate(self.db, DAY, DAY, zone=ZONE)
        ref = draft.events[0].pieces[0].ref
        t.sample(stamp + 2, 4, 480, "editor.exe")
        em.revalidate(self.db, [ref], ZONE)
        self.assertIn("快照", em.original(self.db, ref, ZONE))
        self.assertEqual(draft.events[0].end, AT)
        with self.db:
            self.db.execute("INSERT INTO tags VALUES (?,?,?)", (*ref.key, "开发", "新标签"))
        with self.assertRaises(ValueError):
            em.revalidate(self.db, [ref], ZONE)

    def test_edited_note_and_deleted_equal_title_not_substituted(self):
        memory.note(self.db, "短标题", "甲", AT)
        memory.note(self.db, "短标题", "乙", AT + timedelta(seconds=2))
        draft = em.generate(self.db, DAY, DAY, {"notes"}, zone=ZONE)
        x, y = [piece.ref for piece in draft.events[0].pieces]
        self.assertNotEqual(x.key, y.key)
        with self.db:
            self.db.execute("UPDATE notes SET body='已改' WHERE id=?", x.key)
        with self.assertRaises(ValueError):
            em.original(self.db, x, ZONE)
        self.assertIn("乙", em.original(self.db, y, ZONE))
        with self.db:
            self.db.execute("DELETE FROM notes WHERE id=?", x.key)
        with self.assertRaises(ValueError):
            em.original(self.db, x, ZONE)

    def test_archive_identity_includes_device_and_end_is_strict(self):
        start = int(AT.timestamp())
        with self.db:
            self.db.executemany("INSERT INTO archive VALUES(?,?,?,?,?,?,?)",
                                [(device, "same", DAY.isoformat(), "editor.exe", start, start+60, 480)
                                 for device in ("device-one", "device-two")])
        event = em.generate(self.db, DAY, DAY, {"archive"}, zone=ZONE).events[0]
        self.assertEqual([p.ref.key for p in event.pieces], [("device-one", "same"), ("device-two", "same")])
        expiring, unchanged = [p.ref for p in event.pieces]
        with self.db:
            self.db.execute("UPDATE archive SET end=end+2 WHERE device=?", (expiring.key[0],))
        with self.assertRaises(ValueError):
            em.original(self.db, expiring, ZONE)
        self.assertIn("editor.exe", em.original(self.db, unchanged, ZONE))

    def test_limits_fail_closed_instead_of_partial(self):
        self.pc("a", 0, 1)
        self.pc("b", 20, 1)
        for patch_name in ("MAX_SOURCES", "MAX_EVENTS"):
            with patch.object(em, patch_name, 1), self.assertRaises(ValueError):
                em.generate(self.db, DAY, DAY, zone=ZONE)
        with self.assertRaises(ValueError):
            em.generate(self.db, DAY, DAY + timedelta(days=7), zone=ZONE)
        self.assertEqual(em.generate(self.db, DAY, DAY, [], zone=ZONE).source_count, 0)
        memory.note(self.db, 'X', '0123456789', AT)
        with patch.object(em, 'MAX_TEXT', 4), self.assertRaises(em.GenerationLimit):
            em.generate(self.db, DAY, DAY, {'notes'}, zone=ZONE)

    def test_manual_split_merge_stay_local_and_deterministic(self):
        self.pc("a", 0, 10)
        self.pc("b", 11, 1)
        event = em.generate(self.db, DAY, DAY, zone=ZONE).events[0]
        a, b = event.split(1)
        self.assertEqual(a.merge(b), event)
        with self.assertRaises(ValueError):
            a.merge(replace(b, day=DAY + timedelta(days=1)))
        with self.assertRaises(ValueError):
            event.split(0)


class EventPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.store = demo(date.today())
        self.enterContext(patch("windows.unlocked", return_value=True))
        self.host = SimpleNamespace(store=self.store, confirm=Mock(return_value=True))
        self.persist = Mock(return_value="")
        self.page = EventMemoryPage(self.host, self.persist)
        self.addCleanup(self.store.db.close)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.lock)

    def test_isolated_opt_in_demo_bypasses_personal_store(self):
        self.host.store = None  # Any access would fail.
        self.page.demo.setChecked(True)
        self.assertEqual(self.page.events.count(), 3)
        self.assertIn("隔离示例", self.page.notice.text())
        self.assertFalse(self.page.save.isEnabled())
        self.page.keep()
        self.persist.assert_not_called()
        self.page.lock()
        self.assertEqual(self.page.events.count(), 0)
        self.assertFalse(self.page.demo.isChecked())
        self.assertFalse(self.page.report.toPlainText())
        self.assertEqual([name for name, box in self.page.sources.items() if box.isChecked()], ["local"])

    def test_edit_ignore_restore_and_save_period_once(self):
        p = self.page
        p.range.setCurrentIndex(1)
        p.generate_button.click()
        self.assertEqual(p.events.count(), 3)
        self.assertIn("七日草稿总览", p.events.item(0).text())
        p.events.setCurrentRow(1)
        p.title.setText("已确认的标题")
        p.note.setPlainText("补充说明只写本机")
        p.evidence.setCurrentRow(0)
        self.assertIn("code.exe", p.original.toPlainText())
        p.ignore_button.click()
        self.assertFalse(p.save.isEnabled())
        p.events.setCurrentRow(0)
        self.assertNotIn("已确认的标题", p.report.toPlainText())
        p.events.setCurrentRow(1)
        p.ignore_button.click()
        p.events.setCurrentRow(0)
        self.assertIn("已确认的标题", p.report.toPlainText())
        self.assertIn("补充说明只写本机", p.report.toPlainText())
        self.host.confirm.return_value = False
        p.save.click()
        self.persist.assert_not_called()
        self.host.confirm.return_value = True
        p.save.click()
        p.save.click()
        self.persist.assert_not_called()
        d = date.today().isoformat()
        notes = refs.search(self.store.db, d, d)
        self.assertEqual(len(notes), 1)
        saved = refs.load(self.store.db, notes[0].uid)
        self.assertEqual(saved.status, "")
        self.assertEqual(saved.note.day, d)
        self.assertIn("已确认的标题", saved.body)
        self.assertEqual(len(saved.refs), 3)
        self.assertEqual({r.group for r in saved.refs}, {1, 2})

    def test_refresh_keeps_exclusions_and_explicit_save_deduplicates(self):
        p = self.page
        p.generate_button.click()
        p.events.setCurrentRow(1)
        p.note.setPlainText("人工说明")
        p.evidence.setCurrentRow(0)
        p.exclude_button.click()
        changed = tuple(p.groups[0].event.pieces)
        p.generate_button.click()
        self.assertEqual(tuple(p.groups[0].event.pieces), changed)
        self.assertEqual(p.groups[0].note, "人工说明")
        p.events.setCurrentRow(0)
        p.save.click()
        p.generate_button.click()
        p.save.click()
        d = date.today().isoformat()
        self.assertEqual(len(refs.search(self.store.db, d, d)), 1)
        p.auto.setChecked(True)
        p.lock()
        self.assertFalse(p.auto.isChecked())
        self.assertFalse(p.refresh_timer.isActive())
        self.assertFalse(p.report.toPlainText())

    def test_saved_reference_cannot_escape_current_query_dates(self):
        p = self.page
        today = date.today()
        earlier = today - timedelta(days=1)
        a = datetime.combine(earlier, datetime.min.time()).astimezone()+timedelta(hours=10)
        start = int(a.timestamp())
        self.store.save("older-source", "OLDER_ONLY", start, start+60,
                        int(a.utcoffset().total_seconds()/60))
        events = em.generate(self.store.db, earlier, earlier,{"local"}).events
        refs.save(self.store,em.SAVED+"historical snapshot","confirmed summary",
                  datetime.combine(today,datetime.min.time()),events)
        p.library_button.click()
        p.library.first.setDate(QDate.currentDate())
        p.library.last.setDate(QDate.currentDate())
        p.library.search_button.click()
        p.library.refs.setCurrentRow(0)
        self.assertIn("超出当前查询日期",p.library.original.toPlainText())
        self.assertNotIn("OLDER_ONLY",p.library.original.toPlainText())
        self.assertEqual(p.library.note.toPlainText(),"confirmed summary")
        p.library.first.setDate(QDate.currentDate().addDays(-1))
        p.library.search_button.click()
        p.library.refs.setCurrentRow(0)
        self.assertIn("OLDER_ONLY",p.library.original.toPlainText())

    def test_actual_session_probe_denies_real_read_even_without_callback(self):
        p = self.page
        with patch("windows.unlocked", return_value=False), patch.object(em, "generate") as generate:
            p.generate()
            self.assertFalse(generate.called)
            self.assertIsNone(p.draft)
        p.generate()
        p.events.setCurrentRow(1)
        with patch("windows.unlocked", return_value=False), patch.object(em,"original") as original:
            p.evidence.setCurrentRow(0)
            self.assertFalse(original.called)
            self.assertFalse(p.report.toPlainText())

    def test_opt_in_auto_suggestion_and_lock_before_queued_refresh(self):
        from PySide6.QtTest import QTest
        p = self.page
        p.show()
        self.addCleanup(p.hide)
        before = self.store.db.total_changes
        p.sources["notes"].setChecked(True)
        QTest.qWait(300)
        self.assertIsNone(p.draft)  # default no automatic reads
        p.auto.setChecked(True)
        QTest.qWait(400)
        self.assertIsNotNone(p.draft)
        self.assertEqual(before, self.store.db.total_changes)
        p.sources["notes"].setChecked(False)
        self.assertTrue(p.refresh_timer.isActive())
        p.lock()
        QTest.qWait(400)
        self.assertIsNone(p.draft)
        self.assertEqual(before, self.store.db.total_changes)

    def test_revoke_source_clears_draft_and_denies_saved_original(self):
        p = self.page
        p.sources["notes"].setChecked(True)
        p.generate_button.click()
        p.events.setCurrentRow(0)
        p.save.click()
        p.sources["notes"].setChecked(False)
        self.assertFalse(p.report.toPlainText())
        p.library_button.click()
        p.library.search_button.click()
        self.assertFalse(p.library.note.toPlainText())
        self.assertIsNone(p.library.result)
        self.assertIn("未授权",p.library.notice.text())
        self.assertIn("未授权",p.library.notes.item(0).text())
        p.library.query.setText("核对一次断网重试")
        p.library.search_button.click()
        self.assertEqual(p.library.notes.count(), 0)

    def test_delete_during_confirm_rejects_stale_save(self):
        p = self.page
        p.generate_button.click()
        p.events.setCurrentRow(1)

        def delete(*_):
            self.store.db.execute("DELETE FROM activity_intervals WHERE id='example-event-a'")
            return True

        self.host.confirm.side_effect = delete
        p.save.click()
        self.persist.assert_not_called()
        self.assertEqual(p.events.count(), 0)

    def test_split_merge_and_local_extension_through_ui(self):
        p = self.page
        p.generate_button.click()
        p.events.setCurrentRow(1)
        p.evidence.setCurrentRow(1)
        p.split_button.click()
        self.assertEqual(p.events.count(), 4)
        p.events.setCurrentRow(2)
        p.merge_button.click()
        self.assertEqual(p.events.count(), 3)
        with self.store.db:
            self.store.db.execute("UPDATE activity_intervals SET end=end+2 WHERE id='example-event-b'")
        p.reload()
        self.assertEqual(p.events.count(), 3)
        self.assertTrue(p.save.isEnabled())


    def test_saved_dialog_and_ignored_group_lock(self):
        p = self.page
        p.generate_button.click()
        p.events.setCurrentRow(2)
        p.ignore_button.click()
        p.events.setCurrentRow(0)
        p.save.click()
        notes = refs.search(self.store.db, date.today().isoformat(), date.today().isoformat())
        saved = refs.load(self.store.db, notes[0].uid)
        self.assertEqual(len(saved.refs), 2)
        self.assertNotIn(("example-event-c",), [r.key for r in saved.refs])
        p.library_button.click()
        library = p.library
        library.search_button.click()
        self.assertEqual(library.notes.count(), 1)
        self.assertEqual(library.refs.count(), 2)
        library.refs.setCurrentRow(0)
        self.assertIn("已核对来源", library.original.toPlainText())
        with self.store.db:
            self.store.db.execute("UPDATE tags SET project='新项目' WHERE id='example-event-a'")
        library.validate()
        self.assertIn("旧引用失效", library.original.toPlainText())
        self.assertNotIn("新项目", library.original.toPlainText())
        p.lock()
        self.assertFalse(library.isVisible())
        self.assertFalse(library.note.toPlainText())
        self.assertFalse(library.original.toPlainText())
        self.assertEqual(library.notes.count(), 0)


class SavedEventTests(unittest.TestCase):
    def setUp(self):
        self.store = demo(date.today())
        self.db = self.store.db
        self.addCleanup(self.db.close)
        day = date.today()
        self.stamp = datetime.combine(day, datetime.min.time())
        self.title = em.SAVED + day.isoformat() + " · 示例"
        self.events = em.generate(self.db, day, day, em.SOURCES).events
        self.body = em.render_period(self.events, day, day)

    def save(self, **kw):
        return refs.save(self.store, kw.get("title",self.title), self.body, self.stamp, self.events)

    def indexed(self):
        return self.db.execute("SELECT count(*) FROM event_note_sources").fetchone()[0]

    def test_legacy_and_missing_index_read_only(self):
        memory.note(self.db, self.title, "旧草稿", self.stamp)
        before = self.db.total_changes, self.db.execute("PRAGMA schema_version").fetchone()[0]
        row = refs.search(self.db, self.stamp.date().isoformat(), self.stamp.date().isoformat())[0]
        self.assertIn("没有本机引用", refs.load(self.db,row.uid).status)
        self.assertEqual(before,(self.db.total_changes, self.db.execute("PRAGMA schema_version").fetchone()[0]))

    def test_roundtrip_reopen_and_duplicate(self):
        uid = self.save()
        self.assertEqual(self.save(),uid)
        self.assertEqual(self.indexed(),1)
        other = activity.Store(":memory:")
        self.addCleanup(other.db.close)
        other.db.deserialize(self.db.serialize())
        result = refs.load(other.db,uid)
        self.assertEqual(result.body,self.body)
        self.assertEqual(len(result.refs),6)
        self.assertTrue(all(refs.resolve(other.db,r).original for r in result.refs))

    def test_end_extension_and_edited_sources(self):
        uid = self.save()
        loaded = refs.load(self.db,uid)
        r = next(r for r in loaded.refs if r.key == ("example-event-a",))
        first = refs.resolve(self.db,r).original
        with self.db:
            self.db.execute("UPDATE activity_intervals SET end=end+42 WHERE id=?",r.key)
        self.assertIn(first.split("\n\n")[0],refs.resolve(self.db,r).original)
        self.assertIn("已延长",refs.resolve(self.db,r).original)
        with self.db:
            self.db.execute("UPDATE tags SET category='changed' WHERE id=?",r.key)
        result = refs.resolve(self.db,r)
        self.assertIn("旧引用失效",result.status)
        self.assertFalse(result.original)
        audio = next(r for r in loaded.refs if r.kind=="audio")
        with self.db:
            self.db.execute("DELETE FROM hub_events WHERE uid=?",audio.key)
        self.assertIn("已删除",refs.resolve(self.db,audio).status)
        self.assertEqual(refs.load(self.db,uid).body,self.body)

    def test_note_edits_and_retention_delete_index(self):
        uid = self.save()
        with self.db:
            self.db.execute("UPDATE notes SET body='人工改写' WHERE id=?",(uid,))
        current = refs.load(self.db,uid)
        self.assertEqual(current.refs,())
        self.assertIn("已修改",current.status)
        with self.db:
            self.db.execute("DELETE FROM notes WHERE id=?",(uid,))
        self.assertEqual(self.indexed(),0)
        self.assertIsNone(refs.load(self.db,uid))

    def test_expired_stamp_and_failed_flush_or_index_insert(self):
        self.store.set(days=1)
        with self.assertRaises(ValueError):
            refs.save(self.store,self.title,self.body,self.stamp-timedelta(days=1),self.events)
        self.assertFalse(refs._has(self.db))
        with patch.object(self.store, "flush", side_effect=OSError("simulated")):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual(self.indexed(),0)
        self.assertFalse(refs.search(self.db,self.stamp.date().isoformat(),self.stamp.date().isoformat()))
        with self.db:
            self.db.execute("CREATE TRIGGER blocked BEFORE INSERT ON event_note_sources BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(sqlite3.Error):
            self.save()
        self.assertEqual(self.indexed(),0)
        self.assertFalse(refs.search(self.db,self.stamp.date().isoformat(),self.stamp.date().isoformat()))

    def test_archive_does_not_claim_portable_identity(self):
        uid = self.save()
        from archive_page import snapshot
        records = snapshot(self.db)
        self.assertFalse(any(key[0]==refs.TABLE for key in records))
        other = activity.Store(":memory:")
        self.addCleanup(other.db.close)
        row = self.db.execute("SELECT * FROM notes WHERE id=?",(uid,)).fetchone()
        with other.db:
            other.db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",tuple(row))
        result=refs.load(other.db,uid)
        self.assertEqual(result.body,self.body)
        self.assertIn("没有本机引用",result.status)
        self.assertFalse(result.refs)

if __name__ == "__main__":
    unittest.main()
