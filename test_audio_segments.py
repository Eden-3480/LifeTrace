"""Synthetic audio and temporary encrypted-vault tests for source segments."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid
from activity import Store
import audio_evidence
import audio_segments as s
import hub
from media_sync import Media
import recording_review
from segment_page import ScopedDialog, SegmentEditor
from vault import Vault, atomic_write, protect

LOCAL = timezone(timedelta(hours=8))
BEGIN = datetime(2025,12,31,23,59,58,tzinfo=LOCAL)
NIGHT = BEGIN + timedelta(seconds=2)


def wav(pattern):
    """20 ms frames: zero or a local square-wave calibration signal."""
    raw=io.BytesIO()
    with wave.open(raw,"wb") as out:
        out.setparams((1,2,16000,0,"NONE",""))
        for active in pattern:
            out.writeframes(struct.pack("<320h",*(2500*(-1)**(i//18) if active else 0 for i in range(320))))
    return raw.getvalue()


def add(db, raw, device="synthetic", *, start=BEGIN, ms=4000, ext=".wav"):
    digest=hashlib.sha256(raw).hexdigest()
    event=dict(v=1,kind="audio",source="watch_audio",device=device,id=digest,start=start.isoformat(),
               end=(start+timedelta(milliseconds=ms)).isoformat(),
               data=dict(duration_ms=ms,title="合成录音",transcript="",path=""))
    row=hub.validate(event)
    hub.commit(db,[row])
    with db:
        db.execute("INSERT INTO media_links VALUES(?,?,?)",(row[0],digest,ext))
    return s.source(db,(row[0],))


CUES=(s.Segment(200,1000,"前一天",True),s.Segment(1500,2500,"跨界私有字",True),
      s.Segment(2600,2900,"授权日已校对",True),s.Segment(3000,3500,"未校对草稿"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.db=self.store.db
        self.src=add(self.db,b"synthetic original")

    def test_scope_half_open_and_separate_text_permission(self):
        self.assertFalse(s._exists(self.db))
        s.save(self.store,self.src,CUES)
        full=s.scoped(self.db,self.src.key,BEGIN,BEGIN+timedelta(seconds=4),audio_allowed=True,text_allowed=True)
        self.assertEqual([x.text for x in full],["前一天","跨界私有字","授权日已校对",None])
        scoped=s.scoped(self.db,self.src.key,NIGHT,NIGHT+timedelta(days=1),audio_allowed=True,text_allowed=True)
        self.assertEqual([x.text for x in scoped],[None,"授权日已校对",None])
        self.assertEqual(scoped[0].start,NIGHT)
        self.assertEqual(scoped[0].end,NIGHT+timedelta(milliseconds=500))
        self.assertIsNone(scoped[0].ref)
        self.assertIsNone(s.read(self.db,full[1].ref,NIGHT,NIGHT+timedelta(days=1),
                                audio_allowed=True,text_allowed=True))
        self.assertFalse(s.scoped(self.db,self.src.key,BEGIN,NIGHT,text_allowed=True))
        self.assertEqual([x.text for x in s.scoped(self.db,self.src.key,NIGHT,NIGHT+timedelta(days=1),
                                                   audio_allowed=True)],[None])
        self.assertEqual([x.text for x in s.scoped(self.db,self.src.key,BEGIN,
                                                   BEGIN+timedelta(milliseconds=200),
                                                   audio_allowed=True,text_allowed=True)],[None])
        self.assertIsNone(s.read(self.db,scoped[1].ref,NIGHT,NIGHT+timedelta(days=1),audio_allowed=True))

    def test_revision_dedup_and_stale_citation(self):
        first=s.save(self.store,self.src,CUES)
        changes=self.db.total_changes
        self.assertEqual(s.save(self.store,self.src,CUES),first)
        self.assertEqual(changes,self.db.total_changes)
        ref=s.scoped(self.db,self.src.key,BEGIN,NIGHT,audio_allowed=True,text_allowed=True)[0].ref
        change=(*CUES[:2],replace(CUES[2],text="明确的用户校对"),CUES[3])
        with self.assertRaises(ValueError):
            s.save(self.store,self.src,change)
        latest=s.save(self.store,self.src,change,expected=first.revision)
        self.assertNotEqual(latest.revision,first.revision)
        self.assertIsNone(s.read(self.db,ref,BEGIN,NIGHT,audio_allowed=True,text_allowed=True))
        with self.db:
            self.db.execute("UPDATE hub_events SET payload=json_set(payload,'$.data.title','改名') WHERE uid=?",
                            self.src.key)
        self.assertIsNone(s.get(self.db,self.src))
        self.assertEqual(self.db.execute("SELECT count(*) FROM audio_segment_sets").fetchone()[0],0)

    def test_delete_and_retention_never_rebind_by_title_or_digest(self):
        other=add(self.db,b"synthetic original","second")
        self.assertEqual(self.src.digest,other.digest)
        self.assertNotEqual(self.src.key,other.key)
        s.save(self.store,self.src,CUES)
        self.assertIsNone(s.get(self.db,other))
        self.store.prune(date(2026,3,1),7)
        self.assertIsNone(s.source(self.db,self.src.key))
        self.assertEqual(s.export_rows(self.db),[])
        replacement=add(self.db,b"different original","third")
        self.assertIsNone(s.get(self.db,replacement))

    def test_export_restore_checked_only_and_conflict(self):
        s.save(self.store,self.src,CUES)
        rows=s.export_rows(self.db)
        self.assertEqual(len(rows),1)
        row=rows[0]
        s.validate_row(row)
        self.assertNotIn("未校对草稿",row[3])
        self.assertEqual(s.classify_row(self.db,row),"same")
        dst=Store(":memory:")
        self.addCleanup(dst.db.close)
        self.assertEqual(s.classify_row(dst.db,row),"missing")
        origin=add(dst.db,b"synthetic original")
        self.assertEqual(self.src,origin)
        self.assertEqual(s.classify_row(dst.db,row),"new")
        with self.assertRaises(ValueError):
            s.restore_row(dst.db,row)
        dst.db.execute("BEGIN")
        self.assertTrue(s.restore_row(dst.db,row))
        dst.db.rollback()
        self.assertEqual(s.classify_row(dst.db,row),"new")
        dst.db.execute("BEGIN")
        self.assertTrue(s.restore_row(dst.db,row))
        self.assertFalse(s.restore_row(dst.db,row))
        dst.db.commit()
        self.assertEqual(s.get(dst.db,origin).segments,CUES[:3])
        doc=s.get(dst.db,origin)
        s.save(dst, origin, (replace(CUES[0],text="不同的校对"),),expected=doc.revision)
        self.assertEqual(s.classify_row(dst.db,row),"conflict")
        with self.assertRaises(ValueError),dst.db:
            dst.db.execute("BEGIN")
            s.restore_row(dst.db,row)

    def test_malformed_and_untrusted_spans_rejected(self):
        for invalid in ((s.Segment(-1,10,"foo",True),),(s.Segment(0,4001,"foo",True),),
                        (s.Segment(0,100,"foo",True),s.Segment(90,200,"overlap",True)),
                        (s.Segment(0,20,"foo",1),),(s.Segment(0,500,"bad\0text",True),)):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                s.save(self.store,self.src,invalid)
        self.assertFalse(s._exists(self.db))
        earlier,end=s.split(CUES[2],2750,"前","后")
        self.assertFalse(earlier.checked or end.checked)
        self.assertEqual(s.merge(earlier,end).text,"前\n后")
        s.save(self.store,self.src,CUES)
        row=s.export_rows(self.db)[0]
        with self.assertRaises(ValueError):
            s.validate_row((*row[:3],row[3]+" "))

    def test_disk_failure_preserves_prior_version(self):
        saved=s.save(self.store,self.src,CUES)
        old=self.db.serialize()
        with patch.object(self.store,"flush",side_effect=OSError("synthetic")):
            with self.assertRaises(OSError):
                s.save(self.store,self.src,(s.Segment(0,1000,"尝试写入",True),),expected=saved.revision)
        self.assertEqual(s.get(self.db,self.src),saved)
        self.assertEqual(self.db.serialize(),old)


class Workers(unittest.TestCase):
    def run_worker(self, program, audio, *args):
        return subprocess.run([sys.executable,"-I","-c",program,*args],input=audio,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,check=True,timeout=30).stdout

    def test_worker_format_and_missing_timecodes(self):
        body=b"LifeTraceSegments/1\n"+json.dumps({"text":"line","segments":[[500,1000,"line"]]}).encode()
        text,cues=recording_review.parse_result(body,1200)
        self.assertEqual((text,cues),("line",(s.Segment(500,1000,"line"),)))
        self.assertEqual(recording_review.parse_result(body,600),("line",()))
        self.assertEqual(recording_review.parse_result(b"no verified timing",1200),("no verified timing",()))
        self.assertEqual(recording_review.parse_result(b"LifeTraceSegments/1\n{",1200),("",()))

    def test_silence_wav_and_clip_index(self):
        audio=wav([0]*25+[1]*50+[0]*25)
        runtime=recording_review.SILENCE
        self.assertEqual(recording_review.parse_silence(self.run_worker(runtime,audio,"2000"),2000),((500,1500),))
        self.assertEqual(recording_review.parse_silence(self.run_worker(runtime,wav([0]*50),"1000"),1000),())
        self.assertEqual(recording_review.parse_silence(self.run_worker(runtime,wav([1]*50),"1000"),1000),((0,1000),))
        player=recording_review.DECODER+audio_evidence.RANGE_SLICE+"\nsys.stdout.buffer.write(buf.getvalue())"
        raw=self.run_worker(player,audio,"[[600,1100]]")
        with wave.open(io.BytesIO(raw)) as out:
            self.assertEqual(out.getnframes(),8000)
            self.assertTrue(any(out.readframes(out.getnframes())))

    @unittest.skipUnless(shutil.which("ffmpeg"),"optional synthetic M4A encoder")
    def test_m4a_audition_and_silence(self):
        audio=wav([0]*25+[1]*50+[0]*25)
        raw=subprocess.run(["ffmpeg","-v","error","-i","pipe:0","-c:a","aac","-f","mp4",
                            "-movflags","frag_keyframe+empty_moov","pipe:1"],
                           input=audio,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                           check=True,timeout=30).stdout
        self.assertEqual(raw[4:8],b"ftyp")
        ranges=recording_review.parse_silence(self.run_worker(recording_review.SILENCE,raw,"2000"),2000)
        self.assertEqual(len(ranges),1)
        self.assertLessEqual(abs(ranges[0][0]-500),500)
        self.assertLessEqual(abs(ranges[0][1]-1500),500)


class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Vault(Path(tmp.name))
        self.addCleanup(self.store.db.close)
        self.db=self.store.db
        self.media=Media(self.store)
        self.media.allow(True)
        self.raw=wav([0]*50+[1]*100+[0]*50)
        self.src=add(self.db,self.raw)
        atomic_write(self.media.clip(self.src.digest),protect(self.raw))
        self.host=SimpleNamespace(store=self.store,sync_page=SimpleNamespace(core=SimpleNamespace(media=self.media)),
                                  confirm=Mock(return_value=True))
        self.unlocked=self.enterContext(patch("windows.unlocked",return_value=True))
        self.grant=Mock(return_value=True)

    def test_editor_review_correction_retry_preserves_confirmed_original(self):
        x=SegmentEditor(None,self.host,self.src,CUES,self.grant)
        self.addCleanup(x.reject)
        x.body.setPlainText("人工校对后的句子")
        self.assertFalse(x.checked.isChecked())
        x.checked.setChecked(True)
        encrypted=self.media.clip(self.src.digest).read_bytes()
        x.commit()
        self.assertEqual(s.get(self.db,self.src).segments[0].text,"人工校对后的句子")
        other=SegmentEditor(None,self.host,self.src,(s.Segment(200,1000,"重试机器稿"),),self.grant)
        self.addCleanup(other.reject)
        self.assertEqual(other.items[0].text,"人工校对后的句子")
        self.assertEqual(encrypted,self.media.clip(self.src.digest).read_bytes())
        self.assertEqual(hashlib.sha256(self.media.read(self.src.digest)).hexdigest(),self.src.digest)

    def test_confirmed_vault_reopen_and_failed_save_preserve_encrypted_bytes(self):
        s.save(self.store,self.src,CUES)
        expected=self.store.path.read_bytes()
        # A second isolated instance simulates re-opening a prior successful
        # save after an interrupted retry without sharing clipboard/UI state.
        vault=Vault(self.store.path.parent)
        self.addCleanup(vault.db.close)
        src=s.source(vault.db,self.src.key)
        self.assertEqual(s.get(vault.db,src).segments,CUES)
        self.assertEqual(vault.path.read_bytes(),expected)
        before=s.get(vault.db,src)
        with patch.object(vault,"flush",side_effect=OSError("simulated write interruption")):
            with self.assertRaises(OSError):
                s.save(vault,src,(s.Segment(0,1200,"不能保留的临时重试",True),),
                       expected=before.revision)
        self.assertEqual(s.get(vault.db,src),before)
        self.assertEqual(vault.path.read_bytes(),expected)
        self.assertEqual(self.media.read(src.digest),self.raw)

    def test_scoped_window_original_permission_is_separate_and_revoked(self):
        s.save(self.store,self.src,CUES)
        x=ScopedDialog(None,self.host,self.src.key,NIGHT,NIGHT+timedelta(days=1),self.grant)
        self.addCleanup(x.reject)
        self.assertNotIn("授权日已校对",x.body.toPlainText())
        self.assertFalse(x.play_button.isEnabled())
        x.text_ok.setChecked(True)
        x.list.setCurrentRow(1)
        self.assertEqual(x.body.toPlainText(),"授权日已校对")
        self.assertFalse(x.play_button.isEnabled())
        x.audio_ok.setChecked(True)
        x.list.setCurrentRow(1)
        with patch.object(x.player,"start") as play:
            x.play()
            self.assertEqual(play.call_args.args[1],((2600,2900),))
        self.grant.return_value=False
        x.guard()
        self.assertFalse(x.body.toPlainText())
        self.assertFalse(x.rows)

    def test_scoped_grant_playback_does_not_change_selected_cue(self):
        s.save(self.store,self.src,CUES)
        x=ScopedDialog(None,self.host,self.src.key,NIGHT,NIGHT+timedelta(days=1),self.grant)
        self.addCleanup(x.reject)
        x.text_ok.setChecked(True)
        x.list.setCurrentRow(1)
        selected=x.rows[1]
        x.audio_ok.setChecked(True)
        self.assertEqual(x.list.currentRow(),1)
        self.assertEqual(x.rows[x.list.currentRow()],selected)
        with patch.object(x.player,"start") as play:
            x.play_button.click()
            self.assertEqual(play.call_args.args[1],((2600,2900),))
        # Revocation must not silently select the first cue.
        x.audio_ok.setChecked(False)
        self.assertEqual(x.list.currentRow(),-1)
        self.assertFalse(x.body.toPlainText())
        x.audio_ok.setChecked(True)
        self.assertFalse(x.play_button.isEnabled())

    def test_scoped_playback_survives_unrelated_write_but_not_version_change(self):
        original=s.save(self.store,self.src,CUES)
        x=ScopedDialog(None,self.host,self.src.key,NIGHT,NIGHT+timedelta(days=1),self.grant)
        self.addCleanup(x.reject)
        x.text_ok.setChecked(True)
        x.audio_ok.setChecked(True)
        x.list.setCurrentRow(1)
        with patch("recording_review.local_runtime",return_value=sys.executable), \
             patch("audio_evidence.PLAY_RANGES","import sys,time; sys.stdin.buffer.read(); time.sleep(60)"):
            x.play_button.click()
            proc=x.player.process
            self.assertIsNotNone(proc)
            self.assertTrue(proc.waitForStarted(5000))
            with patch.object(self.media,"read",wraps=self.media.read) as read:
                self.store.save("independent","other.exe",1800000000,1800000002,480)
                x.guard()
                x.player.check()
                self.assertIs(x.player.process,proc)
                self.assertEqual(x.list.currentRow(),1)
                self.assertEqual(x.body.toPlainText(),CUES[2].text)
                read.assert_not_called()
            edited=tuple(replace(cue,text="updated same geometry") if i==2 else cue
                         for i,cue in enumerate(CUES))
            s.save(self.store,self.src,edited,expected=original.revision)
            x.guard()
            self.assertIsNone(x.player.process)
            self.assertEqual(x.list.currentRow(),-1)
            self.assertFalse(x.body.toPlainText())
            self.assertFalse(x.play_button.isEnabled())
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))

    def test_scoped_same_size_file_change_stops_and_hides_text(self):
        s.save(self.store,self.src,CUES)
        x=ScopedDialog(None,self.host,self.src.key,NIGHT,NIGHT+timedelta(days=1),self.grant)
        self.addCleanup(x.reject)
        x.text_ok.setChecked(True)
        x.audio_ok.setChecked(True)
        x.list.setCurrentRow(1)
        path=self.media.clip(self.src.digest)
        encrypted=path.read_bytes()
        with patch("recording_review.local_runtime",return_value=sys.executable), \
             patch("audio_evidence.PLAY_RANGES","import sys,time; sys.stdin.buffer.read(); time.sleep(60)"):
            x.play_button.click()
            proc=x.player.process
            self.assertIsNotNone(proc)
            self.assertTrue(proc.waitForStarted(5000))
            before=path.stat()
            with path.open("r+b") as f:
                f.seek(-1,2)
                f.write(bytes([encrypted[-1]^1]))
            # Do not assume size or modification time alone identifies content.
            os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
            self.assertEqual(path.stat().st_size,before.st_size)
            self.assertEqual(path.stat().st_mtime_ns,before.st_mtime_ns)
            x.player.check()
            self.assertIsNone(x.player.process)
            x.guard()
            self.assertEqual(x.list.currentRow(),-1)
            self.assertFalse(x.body.toPlainText())
            self.assertFalse(x.play_button.isEnabled())
            self.assertTrue(all(row.text is None for row in x.rows))
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))
            atomic_write(path,encrypted)
            x.guard()
            self.assertEqual(x.list.currentRow(),-1)
            self.assertFalse(x.play_button.isEnabled())
            x.list.setCurrentRow(1)
            self.assertTrue(x.play_button.isEnabled())
            x.play_button.click()
            proc=x.player.process
            self.assertIsNotNone(proc)
            path.unlink()
            x.guard()
            self.assertIsNone(x.player.process)
            self.assertFalse(x.body.toPlainText())
            self.assertFalse(x.play_button.isEnabled())
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))

    def test_scoped_play_confirmation_cannot_retarget_or_survive_revocation(self):
        s.save(self.store,self.src,CUES)
        x=ScopedDialog(None,self.host,self.src.key,NIGHT,NIGHT+timedelta(days=1),self.grant)
        self.addCleanup(x.reject)
        x.text_ok.setChecked(True)
        x.audio_ok.setChecked(True)
        x.list.setCurrentRow(1)
        def change_selection(*_):
            x.list.setCurrentRow(0)
            x.list.setCurrentRow(1)
            return True
        with patch("recording_review.local_runtime",return_value=sys.executable), \
             patch("audio_evidence.PLAY_RANGES","import sys,time; sys.stdin.buffer.read(); time.sleep(60)"):
            self.host.confirm.side_effect=change_selection
            x.play_button.click()
            self.assertIsNone(x.player.process)
            self.host.confirm.side_effect=None
            x.play_button.click()
            proc=x.player.process
            self.assertIsNotNone(proc)
            x.text_ok.setChecked(False)
            self.assertIsNone(x.player.process)
            self.assertFalse(x.body.toPlainText())
            self.assertEqual(x.list.currentRow(),-1)
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))
            x.list.setCurrentRow(0)
            x.play_button.click()
            proc=x.player.process
            self.assertIsNotNone(proc)
            self.unlocked.return_value=False
            x.guard()
            self.assertFalse(x.rows)
            self.assertFalse(x.body.toPlainText())
            self.assertIsNone(x.player.process)
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))

    def test_missing_original_only_time_and_locked_loop_stops(self):
        s.save(self.store,self.src,CUES)
        self.media.clip(self.src.digest).unlink()
        x=ScopedDialog(None,self.host,self.src.key,NIGHT,NIGHT+timedelta(days=1),self.grant)
        self.addCleanup(x.reject)
        x.text_ok.setChecked(True)
        x.audio_ok.setChecked(True)
        self.assertFalse(x.play_button.isEnabled())
        self.assertIn("原件缺失",x.note.text())
        self.assertTrue(all(row.text is None for row in x.rows))
        atomic_write(self.media.clip(self.src.digest),protect(self.raw))
        player=audio_evidence.RangePlayback(self.host,self.media)
        self.addCleanup(player.stop)
        with patch("recording_review.local_runtime",return_value=sys.executable), \
             patch("audio_evidence.PLAY_RANGES","import sys,time; sys.stdin.buffer.read(); time.sleep(60)"):
            self.host.confirm.return_value=False
            self.assertFalse(player.start(self.src,((2600,2900),),self.grant,True))
            self.host.confirm.return_value=True
            self.assertTrue(player.start(self.src,((2600,2900),),self.grant,True))
            proc=player.process
            self.unlocked.return_value=False
            player.check()
            self.assertIsNone(player.process)
            # Explicitly deliver Qt's real queued deletion while the wrapper
            # is still referenced; this used to abort the following modal event loop.
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))

    def test_silence_apply_undo_changes_no_bytes(self):
        x=SegmentEditor(None,self.host,self.src,CUES,self.grant)
        self.addCleanup(x.reject)
        original=self.media.clip(self.src.digest).read_bytes()
        with patch("recording_review.local_runtime",return_value=sys.executable):
            x.analyze()
            self.assertIsNotNone(x.analysis)
            proc=x.analysis
            self.assertTrue(proc.waitForFinished(10000))
            self.assertIsNone(x.analysis)
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))
        self.assertEqual(x.suggestions,((1000,3000),))
        x.toggle_suggestion()
        self.assertTrue(x.suggested)
        x.toggle_suggestion()
        self.assertFalse(x.suggested)
        self.assertEqual(original,self.media.clip(self.src.digest).read_bytes())
        self.assertIsNone(s.get(self.db,self.src))

class EntryPoints(unittest.TestCase):
    def test_four_real_reference_windows_preserve_selection_and_playback(self):
        from PySide6.QtCore import QDate,QTimer,Qt
        from entities_page import EntitiesPage
        from event_memory_page import EventMemoryPage
        from evidence_report_page import EvidenceReportPage
        import event_memory
        import event_sources
        from test_v22_shared import SharedV22,FIRST,LAST,ZONE,AFTER,KINDS
        # Use the four-line shared synthetic device fixture, then exercise real
        # modal dialogs through the actual event/report/project UI actions.
        app=QApplication.instance() or QApplication([])
        fixture=SharedV22()
        self.addCleanup(fixture.doCleanups)
        store,core,_,_,uid,_,pid,*rest=fixture.fixture()
        host=SimpleNamespace(store=store,ready=True,blocked=False,confirm=lambda *_:True,
                             sync_page=SimpleNamespace(core=core))
        errors=[]
        seen=[]
        def activate(button,label):
            def inspect():
                dialog=app.activeModalWidget()
                try:
                    self.assertIsInstance(dialog,ScopedDialog)
                    self.assertEqual(dialog.key,(uid,))
                    dialog.text_ok.setChecked(True)
                    self.assertGreaterEqual(len(dialog.rows),2)
                    i=next(i for i,row in enumerate(dialog.rows) if row.text==AFTER)
                    dialog.list.setCurrentRow(i)
                    dialog.audio_ok.setChecked(True)
                    self.assertEqual(dialog.list.currentRow(),i)
                    dialog.play_button.click()
                    proc=dialog.player.process
                    self.assertIsNotNone(proc)
                    self.assertTrue(proc.waitForStarted(5000))
                    self.assertEqual(json.loads(proc.arguments()[-2]),[[660000,690000]])
                    store.save("independent-"+label,"outside.exe",1800000000,1800000002,480)
                    dialog.guard()
                    dialog.player.check()
                    self.assertEqual(dialog.list.currentRow(),i)
                    self.assertIs(dialog.player.process,proc)
                    self.assertEqual(dialog.body.toPlainText(),AFTER)
                    host.blocked=True
                    dialog.guard()
                    self.assertFalse(dialog.rows)
                    self.assertIsNone(dialog.player.process)
                    self.assertFalse(dialog.body.toPlainText())
                    QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
                    self.assertFalse(isValid(proc))
                    seen.append(label)
                except BaseException as exc:
                    errors.append(exc)
                finally:
                    host.blocked=False
                    if dialog is not None:
                        dialog.reject()
            self.assertTrue(button.isEnabled(),label)
            timer=QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(inspect)
            timer.start(0)
            button.click()
            timer.stop()
            if errors:
                raise errors[0]
            self.assertIn(label,seen)

        with patch("windows.unlocked",return_value=True), \
             patch("recording_review.local_runtime",return_value=sys.executable), \
             patch("audio_evidence.PLAY_RANGES","import sys,time; sys.stdin.buffer.read(); time.sleep(60)"):
            event=EventMemoryPage(host,lambda *_:"")
            self.addCleanup(event.deleteLater)
            self.addCleanup(event.lock)
            event.end.setDate(QDate(LAST.year,LAST.month,LAST.day))
            event.range.setCurrentIndex(1)
            for kind,choice in event.sources.items():
                choice.setChecked(kind in KINDS)
            event.generate()
            i,j=next((i,j) for i,g in enumerate(event.groups,1) for j,piece in enumerate(g.event.pieces)
                     if piece.ref.key==(uid,))
            event.events.setCurrentRow(i)
            event.evidence.setCurrentRow(j)
            activate(event.segment_button,"event")
            events=event.draft.events
            event_sources.save(store,event_memory.SAVED+"四入口回归",
                event_memory.render_period(events,event.draft.first,event.draft.last),
                datetime.combine(LAST,datetime.min.time(),ZONE),events)
            library=event.library
            library.first.setDate(QDate(2025,12,25))
            library.last.setDate(QDate(2026,1,1))
            library.search()
            library.refs.setCurrentRow(next(i for i,ref in enumerate(library.result.refs) if ref.key==(uid,)))
            activate(library.segment_button,"saved-event")

            report=EvidenceReportPage(host)
            self.addCleanup(report.deleteLater)
            self.addCleanup(report.lock)
            report.first.setDate(QDate(FIRST.year,FIRST.month,FIRST.day))
            report.last.setDate(QDate(LAST.year,LAST.month,LAST.day))
            report.sources["audio"].setChecked(True)
            report.consent["audio"].setChecked(True)
            report.generate()
            report.number.setValue(next(i for i,r in enumerate(report.report.records,1) if r.ref.key==(uid,)))
            activate(report.segment_button,"report")

            entities=EntitiesPage(host)
            self.addCleanup(entities.close)
            entities.open_scoped()
            scope=entities.scoped
            self.addCleanup(scope.reject)
            scope.first.setDate(QDate(FIRST.year,FIRST.month,FIRST.day))
            scope.last.setDate(QDate(LAST.year,LAST.month,LAST.day))
            for kind,choice in scope.sources.items():
                choice.setChecked(kind in KINDS)
            scope.scan()
            scope.project.setCurrentIndex(scope.project.findData(pid))
            self.assertTrue(scope.project_review_button.isEnabled())
            def project():
                dialog=scope.project_dialog
                try:
                    self.assertIsNotNone(dialog)
                    dialog.refresh()
                    i=next(i for i in range(dialog.items.count())
                           if dialog.items.item(i).data(Qt.UserRole).key==("source","audio",(uid,)))
                    dialog.items.setCurrentRow(i)
                    activate(dialog.open,"project")
                except BaseException as exc:
                    errors.append(exc)
                finally:
                    if dialog is not None:
                        dialog.reject()
            QTimer.singleShot(0,project)
            scope.project_review_button.click()
            if errors:
                raise errors[0]
            self.assertEqual(seen,["event","saved-event","report","project"])
