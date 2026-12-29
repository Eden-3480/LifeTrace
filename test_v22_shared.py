"""One synthetic cross-year recording exercises the real v2.2 modules.

No external receiver, user database, model provider or personal recording is used.
"""
import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

import archive_page
import audio_segments
import cross_review
import entity_trends
import event_memory
import evidence_report
import evidence_report_sources
import hub
import mcp_memory
import memory_tasks
import project_review
import review_sources
from media_sync import BLOCK
from sync_server import SyncCore
from vault import Vault

ZONE = timezone(timedelta(hours=8))
FIRST, LAST = date(2025, 12, 31), date(2026, 1, 1)
START = datetime(2025, 12, 31, 23, 50, tzinfo=ZONE)
MID = START + timedelta(minutes=10)
END = START + timedelta(minutes=20)
DAY_FROM = datetime.combine(FIRST, datetime.min.time(), tzinfo=ZONE)
DAY_TO = datetime.combine(LAST + timedelta(days=1), datetime.min.time(), tzinfo=ZONE)
KINDS = frozenset(("local", "phone", "notes", "audio"))
PRIVATE = "V22_PRIVATE_BILL_SENTINEL"
CROSS = "V22_CROSS_MIDNIGHT_SENTENCE"
AFTER = "V22_AFTER_MIDNIGHT_CHECKED"
NOTE = "v22-confirmed-note"
OTHER = "v22-other-same-name-note"


def wav20():
    # Valid synthetic 20 min WAV. 1 kHz suffices for this exact-time transfer
    # fixture; the segment suite exercises realistic sample rates/positioning.
    stream = io.BytesIO()
    with wave.open(stream, "wb") as f:
        f.setparams((1, 2, 1000, 0, "NONE", ""))
        f.writeframes(b"\x00\x00" * 1_200_000)
    return stream.getvalue()


def source_ref(db, kind, key):
    item, _ = cross_review.source_row(db, kind, key)
    if item is None:
        raise AssertionError("expected source is absent")
    return review_sources.Reference(kind, key, item.revision.hex(), item.end)


class SharedV22(unittest.TestCase):
    def library(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        s = Vault(Path(directory.name))
        self.addCleanup(s.db.close)
        s.set(days=0)
        s.flush()
        return s

    def call(self, core, op, auth="", body=None, status=200):
        code, reply = core.dispatch("GET" if body is None else "POST",
                                    "/api/v1/" + op, auth, body or {})
        self.assertEqual(code, status, reply.get("error", "unexpected reply"))
        return reply

    def pair(self, core, device, watch=False):
        data = {"code": core.issue(watch), "device": device, "name": "Synthetic"}
        return "Bearer " + self.call(core, "devices/pair", body=data)["token"]

    def fixture(self):
        s = self.library()
        db = s.db
        core = SyncCore(s)
        phone = self.pair(core, "v22-phone")
        watch = self.pair(core, "v22-watch", watch=True)
        # A: separately authorized step diagnostics, then revoked health while
        # usage still syncs; only explicitly authorized source is collected.
        self.assertEqual(self.call(core, "sync/status", phone)["self_check"], 1)
        self.call(core, "sync/self-check", phone, {
            "v": 1, "sources": {"steps": {"state": "empty", "queued": 0, "awaiting": 0},
                                "usage": {"state": "ready", "queued": 1, "awaiting": 0}}})
        self.call(core, "sync/self-check", phone, {
            "v": 1, "sources": {"steps": {"state": "not_authorized"},
                                "usage": {"state": "ready", "queued": 1, "awaiting": 0}}})
        usage = dict(v=1, kind="phone", source="android_usage", device="v22-phone",
                     id="usage", start=MID.isoformat(), end=END.isoformat(),
                     data={"app": "synthetic-mobile"})
        batch = dict(device="v22-phone", events=[usage])
        self.assertEqual(self.call(core, "sync/usage", phone, batch)["inserted"], 1)
        self.assertEqual(self.call(core, "sync/usage", phone, batch)["duplicates"], 1)
        device = core.source_status("v22-phone")
        self.assertEqual(device["steps"]["device"].state, "not_authorized")
        self.assertEqual(device["usage"]["windows"]["duplicates"], 1)
        self.assertIsNone(device["steps"]["windows"])
        self.assertNotIn(PRIVATE, repr(device))

        # Real media wire dispatch, interruption and final ACK loss; exactly one
        # original and no repeated files. No physical device or network.
        core.media.allow(True)
        raw = wav20()
        digest = hashlib.sha256(raw).hexdigest()
        info = dict(v=1, sha256=digest, size=len(raw), title="合成跨年.wav", start=START.isoformat())
        self.assertEqual(self.call(core, "media/open", watch, info)["offset"], 0)
        def chunk(pos):
            return self.call(core, "media/chunk", watch, dict(
                sha256=digest, offset=pos,
                content=base64.b64encode(raw[pos:pos+BLOCK]).decode("ascii")))
        chunk(0)
        core.media.allow(False)
        core.media.allow(True)
        self.assertEqual(self.call(core, "media/open", watch, info)["offset"], BLOCK)
        for pos in range(BLOCK, len(raw), BLOCK):
            chunk(pos)
        # Windows commits but caller loses final confirmation.
        self.assertEqual(self.call(core, "media/finish", watch, {"sha256": digest})["inserted"], 1)
        replay = self.call(core, "media/open", watch, info)
        self.assertTrue(replay["done"])
        self.assertEqual(replay["inserted"], 0)
        self.assertEqual(db.execute("SELECT count(*) FROM hub_events WHERE kind='audio'").fetchone()[0], 1)
        self.assertEqual(len(list(core.media.root.glob("*.ltclip"))), 1)
        self.assertEqual(hashlib.sha256(core.media.read(digest)).hexdigest(), digest)
        uid = db.execute("SELECT uid FROM hub_events WHERE kind='audio'").fetchone()[0]
        # Confirmed logical source identity, not a title lookup.
        src = audio_segments.source(db, (uid,))
        self.assertIsNotNone(src)
        self.assertEqual(src.duration_ms, 1_200_000)
        cues = (audio_segments.Segment(570_000, 630_000, CROSS, True),
                audio_segments.Segment(660_000, 690_000, AFTER, True))
        segment_version = audio_segments.save(s, src, cues)
        self.assertEqual(audio_segments.save(s, src, cues, expected=segment_version.revision), segment_version)
        self.assertEqual(hashlib.sha256(core.media.read(digest)).hexdigest(), digest)

        # Local foreground 15 min, phone 10, overlap 5 and union 20.
        for key, a, b in (("v22-pc-a", START, MID), ("v22-pc-b", MID, MID+timedelta(minutes=5))):
            s.save(key, "synthetic-meeting.exe", int(a.timestamp()), int(b.timestamp()), 480)
        bill = dict(v=1, kind="bill", source="synthetic", device="synthetic", id="bill",
                    start=(MID+timedelta(minutes=1)).isoformat(), end=(MID+timedelta(minutes=1)).isoformat(),
                    data={"direction":"expense", "amount_fen":873291,"merchant":PRIVATE,
                          "currency":"CNY", "category":PRIVATE})
        hub.commit(db, [hub.validate(bill)])
        with db:
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",
                       (NOTE, LAST.isoformat(), "00:02", "星桥", "待办：核对合成联调记录。"))
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",
                       (OTHER, LAST.isoformat(), "00:03", "星桥", "独立同名项目的合成证据。"))
        s.flush()
        scope = entity_trends.Scope(FIRST, LAST, KINDS, ZONE)
        first_project = other_project = None
        for ref in entity_trends.refs(db, scope):
            if ref.key == (OTHER,):
                other_project = entity_trends.decide(s, scope, entity_trends.manual(db, scope, ref, "项目", "星桥"), "星桥")
            else:
                first_project = entity_trends.decide(s, scope, entity_trends.manual(db, scope, ref, "项目", "星桥"), "星桥", first_project)
        self.assertIsNotNone(first_project)
        self.assertIsNotNone(other_project)
        self.assertNotEqual(first_project, other_project)

        note_ref = source_ref(db, "notes", (NOTE,))
        def at(stamp, op, *args):
            # Replay explicit confirmation times (not inference from current state).
            class Moment(datetime):
                @classmethod
                def now(cls, tz=None):
                    return stamp if tz is None else stamp.astimezone(tz)
            with patch.object(memory_tasks, "datetime", Moment):
                return op(*args)
        old = at(MID+timedelta(minutes=2), memory_tasks.create, s, "decision",
                 memory_tasks.Draft("旧决定", "先检查候选", refs=(note_ref,)), LAST.isoformat())
        old = at(MID+timedelta(minutes=3), memory_tasks.transition, s, old.uid, old.revision, "superseded")
        newer = at(MID+timedelta(minutes=4), memory_tasks.create, s, "decision",
                   memory_tasks.Draft("替代决定", "先复验再交付", refs=(note_ref,)), LAST.isoformat())
        report_scope = evidence_report.Scope(FIRST, LAST, KINDS, frozenset({"audio"}), ZONE)
        report = evidence_report.build(db, report_scope)
        quote = next(q for n, k, q in report.candidates if report.records[n-1].ref.key == (NOTE,))
        task = at(MID+timedelta(minutes=5), memory_tasks.create, s, "task",
                  memory_tasks.Draft(quote[:100], quote, refs=(note_ref,)), LAST.isoformat())
        task = at(MID+timedelta(minutes=6), memory_tasks.transition, s, task.uid, task.revision, "done")
        report_id = evidence_report_sources.save(s, report, report_scope, report.text())
        return s, core, phone, watch, uid, digest, first_project, other_project, old, newer, task, report_id, report_scope, quote

    def test_shared_cross_year_transfer_scope_project_and_restore(self):
        s, core, phone, watch, uid, digest, pid, other, old, newer, task, report_id, rep_scope, quote = self.fixture()
        db = s.db
        full = audio_segments.scoped(db, (uid,), DAY_FROM, DAY_TO, audio_allowed=True, text_allowed=True)
        self.assertEqual([x.text for x in full], [CROSS, AFTER])
        cross_ref = full[0].ref
        clipped = audio_segments.scoped(db, (uid,), MID, DAY_TO, audio_allowed=True, text_allowed=True)
        self.assertEqual([x.text for x in clipped], [None, AFTER])
        self.assertFalse(audio_segments.scoped(db, (uid,), DAY_FROM, DAY_TO, audio_allowed=False, text_allowed=True))
        self.assertIsNone(audio_segments.read(db, cross_ref, MID, DAY_TO, audio_allowed=True, text_allowed=True))
        self.assertIsNone(audio_segments.read(db, cross_ref, DAY_FROM, DAY_TO, audio_allowed=False, text_allowed=True))

        scope = entity_trends.Scope(FIRST, LAST, KINDS, ZONE)
        result = project_review.build(db, scope, pid, history=True, text=True)
        self.assertEqual([result.totals[k] for k in project_review.STAT_NAMES], [900,600,300,1200,1200])
        self.assertEqual([v["combined_seconds"] for v in result.days.values()], [600,600])
        self.assertEqual(result.source_count, 5)
        other_result = project_review.build(db, scope, other, history=True, text=True)
        self.assertEqual(other_result.source_count, 1)
        self.assertEqual(other_result.totals["combined_seconds"], 0)
        self.assertIn(CROSS, repr(result.rows))
        # MCP uses the same real project query as desktop; only the explicit
        # project grant adds the fourth tool and returns per-session references.
        req=dict(first=FIRST.isoformat(),last=LAST.isoformat(),sources=sorted(KINDS),limit=1)
        active=[True]
        default=mcp_memory.Session(db,FIRST.isoformat(),LAST.isoformat(),sorted(KINDS),zone=ZONE,unlocked=lambda:True)
        self.addCleanup(default.stop)
        with self.assertRaisesRegex(mcp_memory.Denied,"UNKNOWN_TOOL"):
            default.run("get_project_review",req)
        session=mcp_memory.Session(db,FIRST.isoformat(),LAST.isoformat(),sorted(KINDS),zone=ZONE,
            project=pid,history=True,text=True,unlocked=lambda:active[0])
        self.addCleanup(session.stop)
        first=session.run("get_project_review",req)
        self.assertEqual(first["totals"],result.totals)
        self.assertEqual(first["source_count"],5)
        self.assertIsNotNone(first["next_cursor"])
        ref=first["records"][0]["ref"]
        cursor=first["next_cursor"]
        self.assertNotIn(pid,json.dumps(first,ensure_ascii=False))
        self.assertNotIn(uid,json.dumps(first,ensure_ascii=False))
        self.assertNotIn(digest,json.dumps(first,ensure_ascii=False))
        self.assertNotIn(PRIVATE,json.dumps(first,ensure_ascii=False))
        self.assertIsInstance(session.run("get_source",{"ref":ref}),dict)
        mclipped=session.run("get_project_review",dict(first=LAST.isoformat(),last=LAST.isoformat(),
                                                      sources=sorted(KINDS),limit=20))
        self.assertNotIn(CROSS,json.dumps(mclipped,ensure_ascii=False))
        active[0]=False
        with self.assertRaisesRegex(mcp_memory.Denied,"ACCESS_REVOKED"):
            session.run("get_source",{"ref":ref})
        active[0]=True
        with self.assertRaisesRegex(mcp_memory.Denied,"ACCESS_REVOKED"):
            session.run("get_project_review",dict(req,cursor=cursor))
        self.assertNotIn(CROSS, repr(project_review.build(db, entity_trends.Scope(LAST,LAST,KINDS,ZONE), pid, history=True,text=True).rows))
        self.assertNotIn(CROSS, repr(project_review.build(db, scope, pid, history=True,text=False).rows))
        self.assertTrue(any(r.category=="task" and dict(r.details).get("end_state")=="done" for r in result.rows))
        self.assertTrue(any(r.category=="decision" and dict(r.details).get("superseded") is True for r in result.rows))

        draft = event_memory.generate(db, FIRST, LAST, KINDS, zone=ZONE)
        self.assertEqual(tuple(t//1_000_000 for t in event_memory.foreground_totals(draft.events)), (900,600,300,1200))
        rep = evidence_report.build(db, rep_scope)
        self.assertEqual([x[1:] for x in rep.totals], [(600,0,0,600),(300,600,300,600)])
        for material in (rep.text(), event_memory.render_period(draft.events,FIRST,LAST,zone=ZONE), repr(result.rows)):
            self.assertNotIn(PRIVATE, material)
        self.assertEqual(evidence_report_sources.save(s, rep, rep_scope, rep.text()), report_id)
        for endpoint in ("https://api.openai.com/v1/chat/completions",
                         "https://api.deepseek.com/chat/completions",
                         "http://127.0.0.1:11434/api/chat"):
            model_preview=evidence_report.proposal(rep,endpoint,"synthetic-model")
            self.assertNotIn(PRIVATE.encode(),model_preview)  # never actually send

        # D: explicit history/relations/reference/segment backup with original
        # media, preview before confirmation, next vault retains exact IDs.
        opts = frozenset({"tasks","projects","reports","segments"})
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        password = "synthetic-v22-archive-only"
        archive_page.backup(s,path,password,include_audio=True,memory_options=opts)
        target = self.library()
        before=target.db.serialize()
        plan=archive_page.preview(target,path,password,True,memory_options=opts)
        self.assertTrue(plan.ready)
        self.assertEqual(before,target.db.serialize())
        added,_=archive_page.backup(target,path,password,restore=True,include_audio=True,confirmed=plan,memory_options=opts)
        self.assertGreater(added,0)
        repeat=archive_page.preview(target,path,password,True,memory_options=opts)
        self.assertTrue(repeat.ready)
        self.assertEqual(archive_page.backup(target,path,password,restore=True,include_audio=True,confirmed=repeat,memory_options=opts)[0],0)
        self.assertEqual(memory_tasks.load(target.db,task.uid).task.state,"done")
        self.assertEqual(memory_tasks.load(target.db,old.uid).task.state,"superseded")
        self.assertEqual(memory_tasks.load(target.db,newer.uid).task.state,"active")
        self.assertEqual(len(memory_tasks.history(target.db,old.uid)),2)
        restored = project_review.build(target.db,scope,pid,history=True,text=True)
        self.assertEqual(restored.totals,result.totals)
        self.assertEqual(project_review.build(target.db,scope,other,history=True,text=True).source_count,1)
        self.assertEqual([x.text for x in audio_segments.scoped(target.db,(uid,),DAY_FROM,DAY_TO,audio_allowed=True,text_allowed=True)],[CROSS,AFTER])
        self.assertFalse(target.get("sync_devices", {}))
        self.assertTrue(evidence_report_sources.refs(target.db,report_id,rep_scope))
        regenerated=evidence_report.build(target.db,rep_scope)
        self.assertEqual(evidence_report_sources.save(target,regenerated,rep_scope,regenerated.text()),report_id)
        narrow=evidence_report.Scope(LAST,LAST,frozenset({"notes"}),frozenset(),ZONE)
        self.assertFalse(evidence_report_sources.refs(target.db,report_id,narrow))
        self.assertEqual(hashlib.sha256(SyncCore(target).media.read(digest)).hexdigest(),digest)
        note_ref=source_ref(target.db,"notes",(NOTE,))
        self.assertIsNotNone(memory_tasks.report_task(target.db,note_ref,quote))
        self.assertFalse(memory_tasks.create_report_task(target,note_ref,quote)[1])
        with target.db:
            target.db.execute("DELETE FROM hub_events WHERE uid=?",(uid,))
        self.assertFalse(audio_segments.scoped(target.db,(uid,),DAY_FROM,DAY_TO,audio_allowed=True,text_allowed=True))
        self.assertIsNone(audio_segments.read(target.db,cross_ref,DAY_FROM,DAY_TO,audio_allowed=True,text_allowed=True))
        after_delete=project_review.build(target.db,scope,pid,history=True,text=True)
        self.assertEqual(after_delete.totals["audio_seconds"],0)
        self.assertNotIn(CROSS,repr(after_delete.rows))
        # A look-alike legacy metadata record must not acquire old media/citations.
        duplicate=hub.validate(dict(v=1,kind="audio",source="synthetic",device="synthetic",id="lookalike",
            start=START.isoformat(),end=END.isoformat(),
            data=dict(title="合成跨年.wav",transcript="相同标题并不等于原件",path="",duration_ms=1_200_000)))
        hub.commit(target.db,[duplicate])
        self.assertIsNone(audio_segments.source(target.db,(duplicate[0],)))
        self.assertIsNone(audio_segments.read(target.db,cross_ref,DAY_FROM,DAY_TO,audio_allowed=True,text_allowed=True))


    def test_scoped_segment_actions_use_current_screen_authority(self):
        from PySide6.QtCore import QDate
        from PySide6.QtWidgets import QApplication
        from types import SimpleNamespace
        from event_memory_page import EventMemoryPage
        from evidence_report_page import EvidenceReportPage
        import event_sources
        self.app = QApplication.instance() or QApplication([])
        s, _, _, _, uid, digest, pid, _, _, _, _, _, _, _ = self.fixture()
        host=SimpleNamespace(store=s, confirm=lambda *_: True, blocked=False)
        with patch("windows.unlocked",return_value=True), patch("segment_page.open_scoped") as open_dialog:
            event=EventMemoryPage(host,lambda *_: "")
            self.addCleanup(event.deleteLater)
            self.addCleanup(event.lock)
            event.end.setDate(QDate(LAST.year,LAST.month,LAST.day))
            event.range.setCurrentIndex(1)
            event.sources["audio"].setChecked(True)
            event.sources["notes"].setChecked(True)
            event.sources["phone"].setChecked(True)
            event.generate()
            found=False
            for i,g in enumerate(event.groups,1):
                for j,piece in enumerate(g.event.pieces):
                    if piece.ref.key==(uid,):
                        event.events.setCurrentRow(i)
                        event.evidence.setCurrentRow(j)
                        found=True
                        break
                if found:break
            self.assertTrue(found)
            self.assertTrue(event.segment_button.isEnabled())
            event.segment_button.click()
            self.assertEqual(open_dialog.call_count,1)
            args=open_dialog.call_args.args
            self.assertEqual(args[2],(uid,))
            guard=args[-1]
            self.assertTrue(guard())
            # Revocation clears old selections before any dialog lookup.
            event.sources["audio"].setChecked(False)
            self.assertFalse(guard())
            self.assertFalse(event.segment_button.isEnabled())

            report=EvidenceReportPage(host)
            self.addCleanup(report.deleteLater)
            self.addCleanup(report.lock)
            report.first.setDate(QDate(FIRST.year,FIRST.month,FIRST.day))
            report.last.setDate(QDate(LAST.year,LAST.month,LAST.day))
            report.sources["audio"].setChecked(True)
            report.consent["audio"].setChecked(True)
            report.generate()
            report.number.setValue(next(i for i,r in enumerate(report.report.records,1) if r.ref.key==(uid,)))
            self.assertTrue(report.segment_button.isEnabled())
            report.segment_button.click()
            self.assertEqual(open_dialog.call_count,2)
            args=open_dialog.call_args.args
            self.assertEqual(args[2],(uid,))
            guard=args[-1]
            self.assertTrue(guard())
            host.blocked=True
            self.assertFalse(guard())
            host.blocked=False
            report.consent["audio"].setChecked(False)
            self.assertFalse(guard())
            self.assertFalse(report.segment_button.isEnabled())

            # Saved event lookup still checks saved source versions and the
            # currently selected date range, not an old title.
            event.sources["audio"].setChecked(True)
            event.generate()
            events=event.draft.events
            saved=event_sources.save(s,event_memory.SAVED+"共享验收",
                event_memory.render_period(events,event.draft.first,event.draft.last),
                datetime.combine(LAST,datetime.min.time(),ZONE),events)
            library=event.library
            library.first.setDate(QDate(2025,12,25))
            library.last.setDate(QDate(2026,1,1))
            library.search()
            found=False
            for i,ref in enumerate(library.result.refs):
                if ref.key==(uid,):
                    library.refs.setCurrentRow(i)
                    found=True
                    break
            self.assertTrue(found)
            self.assertTrue(library.segment_button.isEnabled())
            library.segment_button.click()
            self.assertEqual(open_dialog.call_count,3)
            guard=open_dialog.call_args.args[-1]
            self.assertTrue(guard())
            with s.db:
                s.db.execute("DELETE FROM hub_events WHERE uid=?",(uid,))
            self.assertFalse(guard())
