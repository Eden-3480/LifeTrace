"""v2.4 exact cross-recording search regressions using temporary synthetic vaults."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QDate,QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import audio_segments as segments
from audio_review_page import CueSearchBoard
import cue_search as search
import project_relations as projects
from segment_page import ExactCueDialog,_SCOPED,_SCOPED_WAVE
import test_audio_segments as fixtures
from test_project_review import fixture as project_fixture
from vault import atomic_write,protect


ZONE=fixtures.LOCAL
BEGIN=fixtures.BEGIN
NIGHT=fixtures.NIGHT
FIRST=datetime(2025,12,22,tzinfo=ZONE)
UNTIL=datetime(2026,1,5,tzinfo=ZONE)
NEEDLE="核对接口"


class CueSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.f=fixtures.Desktop()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store,self.db,self.media=self.f.store,self.f.db,self.f.media
        self.store.set(days=0)
        self.scope=search.Scope(FIRST,UNTIL,text_allowed=True)

    def add(self,source,raw,when=BEGIN,ms=4000):
        src=fixtures.add(self.db,raw,source,start=when,ms=ms)
        path=self.media.clip(src.digest)
        if not path.exists():
            atomic_write(path,protect(raw))
        return src

    def setup_small(self):
        self.p=project_fixture(self.store)
        self.src=self.f.src
        raw=fixtures.wav([1]*200)
        self.second=self.add("watch-Q",raw,NIGHT+timedelta(hours=1))
        self.third=self.add("watch-third",raw,NIGHT+timedelta(days=1))
        first=(segments.Segment(200,500,NEEDLE+" 前日",True),
               segments.Segment(1500,2500,NEEDLE+" 跨界",True),
               segments.Segment(2625,2890,"现在"+NEEDLE+"。",True),
               segments.Segment(3000,3500,NEEDLE+" 未校对私密草稿"))
        self.doc=segments.save(self.store,self.src,first)
        for src,name in ((self.second,"Q 独有"),(self.third,"第三录音")):
            segments.save(self.store,src,(segments.Segment(0,500,NEEDLE+name,True),))
        self.ref=segments.confirmed_ref(self.db,self.src,2625,2890)
        self.qref=segments.confirmed_ref(self.db,self.second,0,500)
        self.assertTrue(projects.associate(self.store,self.p.node,self.ref))
        self.assertTrue(projects.associate(self.store,self.p.other,self.qref))

    def test_exact_scope_repeated_crossyear_and_relation_retirement(self):
        self.setup_small()
        before=self.db.serialize()
        with patch("audio_segments.get",side_effect=AssertionError("text loaded without grant")):
            self.assertTrue(search.search(self.db,self.media,replace(self.scope,text_allowed=False),NEEDLE).cancelled)
            self.assertTrue(search.search(self.db,self.media,self.scope,NEEDLE,active=lambda:False).cancelled)
        narrow=search.Scope(NIGHT,UNTIL,text_allowed=True)
        result=search.search(self.db,self.media,narrow,NEEDLE)
        self.assertFalse(result.truncated)
        self.assertEqual([h.ref.key for h in result.hits],[self.third.key,self.second.key,self.src.key])
        self.assertEqual(result.page(1,1)[0].ref,self.qref)
        self.assertEqual(result.page(2,1)[0].ref,self.ref)
        self.assertNotIn("私密",repr(result.hits))
        self.assertNotIn("跨界",repr(result.hits))
        p_scope=replace(narrow,project=self.p.node)
        p_hit,=search.search(self.db,self.media,p_scope,NEEDLE).hits
        q_hit,=search.search(self.db,self.media,replace(narrow,project=self.p.other),NEEDLE).hits
        self.assertEqual((p_hit.ref,p_hit.relation[-1]),(self.ref,self.p.node))
        self.assertEqual((p_hit.start,p_hit.end),(BEGIN+timedelta(milliseconds=2625),
                                                BEGIN+timedelta(milliseconds=2890)))
        self.assertNotEqual(dict(projects.choices(self.db))[self.p.node],dict(projects.choices(self.db))[self.p.other])
        self.assertIsNone(search.locate(self.db,self.media,p_scope,q_hit.ref,relation=q_hit.relation))
        self.assertIsNone(search.locate(self.db,self.media,p_scope,self.ref))
        self.assertEqual(search.locate(self.db,self.media,p_scope,self.ref,relation=p_hit.relation),p_hit)
        self.assertEqual(before,self.db.serialize())
        self.assertTrue(projects.disassociate(self.store,self.p.node,self.ref))
        self.assertTrue(projects.associate(self.store,self.p.node,self.ref))
        self.assertFalse(search.still_current(self.db,self.media,p_scope,p_hit))
        self.assertFalse(search.still_current(self.db,self.media,narrow,result.hits[-1]))
        self.assertFalse(search.data_current(self.db,result.hits))
        self.assertIsNone(search.locate(self.db,self.media,p_scope,self.ref,relation=p_hit.relation))
        fresh,=search.search(self.db,self.media,p_scope,NEEDLE).hits
        self.assertNotEqual(fresh.relation[0],p_hit.relation[0])

    def test_missing_original_same_size_replacement_and_edit_invalidate(self):
        self.setup_small()
        p_scope=replace(self.scope,project=self.p.node)
        hit,=search.search(self.db,self.media,p_scope,NEEDLE).hits
        path=self.media.clip(self.src.digest)
        ciphertext=path.read_bytes()
        stamp=path.stat()
        with path.open("r+b") as out:
            out.seek(-1,os.SEEK_END)
            out.write(bytes([ciphertext[-1]^1]))
        os.utime(path,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        self.assertEqual(path.stat().st_size,stamp.st_size)
        self.assertEqual(path.stat().st_mtime_ns,stamp.st_mtime_ns)
        self.assertFalse(search.still_current(self.db,self.media,p_scope,hit,data=False))
        self.assertIsNone(search.locate(self.db,self.media,p_scope,hit.ref,relation=hit.relation))
        now=search.search(self.db,self.media,p_scope,NEEDLE)
        self.assertFalse(now.hits)
        self.assertTrue(now.unavailable)
        atomic_write(path,ciphertext)
        self.assertFalse(search.still_current(self.db,self.media,p_scope,hit))
        again,=search.search(self.db,self.media,p_scope,NEEDLE).hits
        segments.save(self.store,self.src,tuple(
            replace(s,text="新版本"+s.text) if s.start_ms==2625 else s for s in self.doc.segments
        ),expected=self.doc.revision)
        self.assertFalse(search.data_current(self.db,(again,)))
        self.assertIsNone(search.locate(self.db,self.media,p_scope,again.ref,relation=again.relation))
        path.unlink()
        self.assertFalse(search.still_current(self.db,self.media,p_scope,again))

    def test_ten_thousand_cues_pagination_bounds_and_cancellation(self):
        raw=fixtures.wav([1]*2000)
        cues=tuple(segments.Segment(i*20,(i+1)*20,NEEDLE+str(i),True) for i in range(2000))
        for i in range(5):
            src=self.add(f"scale-{i}",raw,BEGIN+timedelta(minutes=i),40000)
            segments.save(self.store,src,cues)
        before=self.db.total_changes
        start=time.perf_counter()
        result=search.search(self.db,self.media,self.scope,NEEDLE)
        elapsed=time.perf_counter()-start
        self.assertLess(elapsed,15)
        self.assertEqual(len(result.hits),10000)
        self.assertFalse(result.truncated)
        self.assertEqual(len({h.ref for h in result.hits}),10000)
        self.assertEqual(result.page(9960)[-1],result.hits[-1])
        self.assertEqual(self.db.total_changes,before)
        with patch.object(search,"MAX_HITS",41):
            bounded=search.search(self.db,self.media,self.scope,NEEDLE)
            self.assertTrue(bounded.truncated)
            self.assertEqual((len(bounded.page()),len(bounded.page(40))), (40,1))
        token=[True]
        runner=search.search_steps(self.db,self.media,self.scope,NEEDLE,active=lambda:token[0])
        for _ in range(10):
            self.assertIsNone(next(runner))
        token[0]=False
        start=time.perf_counter()
        with self.assertRaises(StopIteration) as stop:
            next(runner)
        dropped=stop.exception.value
        abort=time.perf_counter()-start
        self.assertTrue(dropped.cancelled)
        self.assertFalse(dropped.hits)
        self.assertLess(abort,1)
        print(f"synthetic cue search: 10000 cues/5 originals {elapsed:.3f}s; next-checkpoint cancellation {abort:.4f}s")

    def test_snapshot_retirement_during_cooperative_scan_is_not_published(self):
        self.setup_small()
        scope=replace(self.scope,project=self.p.node)
        runner=search.search_steps(self.db,self.media,scope,NEEDLE)
        # Source and first cue checkpoint, then the last integrity pass starts.
        for _ in range(3):
            self.assertIsNone(next(runner))
        self.assertTrue(projects.disassociate(self.store,self.p.node,self.ref))
        with self.assertRaises(StopIteration) as ended:
            next(runner)
        self.assertTrue(ended.exception.value.cancelled)
        self.assertFalse(ended.exception.value.hits)

    def test_exact_wave_does_not_sample_unauthorized_parts_of_one_bin(self):
        import recording_review
        # First 20ms have signal; 20–80ms in the same 100ms bin are silent.
        raw=fixtures.wav([1,0,0,0,1])
        masked=subprocess.run([sys.executable,"-I","-c",_SCOPED_WAVE,"100","20","80"],
                              input=raw,capture_output=True,check=True,timeout=15)
        self.assertEqual(recording_review.parse_waveform(masked.stdout,100),((0,),()))
        audible=subprocess.run([sys.executable,"-I","-c",_SCOPED_WAVE,"100","0","20"],
                               input=raw,capture_output=True,check=True,timeout=15)
        self.assertGreater(recording_review.parse_waveform(audible.stdout,100)[0][0],1000)

    def wait_search(self,board):
        for _ in range(125):
            if board.runner is None:
                return
            QTest.qWait(20)
        self.fail("cooperative search did not complete")

    def test_real_transcription_entry_consent_exact_wave_play_and_lock(self):
        from memory_page import MemoryPage
        self.setup_small()
        self.f.host.assistant_page=Mock()
        page=MemoryPage(self.f.host)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.lock)
        page.tabs.setCurrentWidget(page.audio)
        errors=[]
        reached=[]
        encrypted=self.media.clip(self.src.digest).read_bytes()
        def inspect():
            board=page.cue_search_board
            try:
                self.assertIsInstance(board,CueSearchBoard)
                board.first.setDate(QDate(2025,12,22))
                board.last.setDate(QDate(2026,1,4))
                board.project.setCurrentIndex(board.project.findData(self.p.node))
                board.keyword.setText(NEEDLE)
                self.assertFalse(board.search_button.isEnabled())
                self.assertEqual(board.list.count(),0)
                board.text_ok.setChecked(True)
                board.start_search()
                self.wait_search(board)
                self.assertEqual(board.list.count(),1)
                self.assertEqual(board.visible[0].ref,self.ref)
                board.list.setCurrentRow(0)
                self.assertFalse(any(d.host is self.f.host for d in _SCOPED))
                def inspect_hit():
                    d=next((d for d in _SCOPED if d.host is self.f.host),None)
                    try:
                        self.assertIsInstance(d,ExactCueDialog)
                        self.assertEqual(d.body.toPlainText(),"现在"+NEEDLE+"。")
                        self.assertEqual(d.wave.selection,(2625,2890))
                        self.assertEqual((d.wave.left,d.wave.right),(2625,2890))
                        self.assertFalse(d.play_button.isEnabled())
                        self.assertFalse(d.wave_button.isEnabled())
                        self.assertIsNone(d.player.process)
                        with patch("recording_review.local_runtime",return_value=sys.executable), \
                             patch("audio_evidence.PLAY_RANGES","import sys,time;sys.stdin.buffer.read();time.sleep(30)"):
                            d.audio_ok.setChecked(True)
                            d.wave_button.click()
                            process=d.wave_process
                            self.assertIsNotNone(process)
                            self.assertTrue(process.waitForFinished(15000))
                            self.assertTrue(any(d.wave.peaks[26:29]))
                            self.assertFalse(any(d.wave.peaks[:26]+d.wave.peaks[29:]))
                            d.play_button.click()
                            player=d.player.process
                            self.assertIsNotNone(player)
                            self.assertEqual(json.loads(player.arguments()[-2]),[[2625,2890]])
                            self.store.save("unrelated","fixture.exe",100,110,10)
                            d.guard()
                            board.guard()
                            self.assertIs(d.player.process,player)
                            self.assertEqual(board.list.currentRow(),0)
                            d.audio_ok.setChecked(False)
                            self.assertIsNone(d.player.process)
                            self.assertFalse(d.wave.peaks)
                            d.audio_ok.setChecked(True)
                            d.play_button.click()
                            self.assertIsNotNone(d.player.process)
                            self.f.unlocked.return_value=False
                            d.guard()
                            board.guard()
                            self.assertIsNone(d.player.process)
                            self.assertFalse(d.body.toPlainText())
                            self.assertEqual(board.list.count(),0)
                            self.assertFalse(board.keyword.text())
                            reached.append(True)
                    except BaseException as exc:
                        errors.append(exc)
                    finally:
                        if d is not None:
                            d.reject()
                QTimer.singleShot(0,inspect_hit)
                board.open_hit()
            except BaseException as exc:
                errors.append(exc)
            finally:
                if board:
                    board.reject()
        QTimer.singleShot(0,inspect)
        page.cue_search_button.click()
        if errors:
            raise errors[0]
        self.assertEqual(reached,[True])
        self.assertEqual(self.media.clip(self.src.digest).read_bytes(),encrypted)

    def test_ui_cancel_and_approved_page_changes(self):
        board=CueSearchBoard(None,self.f.host,self.f.grant)
        self.addCleanup(board.reject)
        raw=fixtures.wav([1]*200)
        src=self.add("paging",raw,BEGIN)
        segments.save(self.store,src,tuple(segments.Segment(i*50,(i+1)*50,NEEDLE+str(i),True)
                                           for i in range(61)))
        board.first.setDate(QDate(2025,12,31))
        board.last.setDate(QDate(2026,1,1))
        board.keyword.setText(NEEDLE)
        board.text_ok.setChecked(True)
        board.start_search()
        board.cancel_button.click()
        self.assertIsNone(board.runner)
        self.assertIsNone(board.result)
        self.assertEqual(board.list.count(),0)
        board.start_search()
        self.wait_search(board)
        self.assertEqual(board.list.count(),40)
        board.list.setCurrentRow(39)
        board.down.click()
        self.assertEqual((board.offset,board.list.currentRow(),board.list.count()),(40,0,21))
        board.up.click()
        self.assertEqual((board.offset,board.list.currentRow()),(0,39))
        board.next.click()
        self.assertEqual(board.list.count(),21)
        board.text_ok.setChecked(False)
        self.assertEqual(board.list.count(),0)
        self.assertIsNone(board.result)
