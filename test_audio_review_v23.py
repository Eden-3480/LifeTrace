"""v2.3 review progress, waveform and actual desktop interactions; synthetic only."""
from dataclasses import replace
from pathlib import Path
from datetime import datetime,timedelta
from types import SimpleNamespace
import hashlib
import os
import sys
import unittest
from unittest.mock import Mock,patch
import subprocess
import shutil

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QPoint,QTimer,Qt,QCoreApplication,QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication,QInputDialog
from shiboken6 import isValid

import audio_review as review
import audio_segments as seg
import audio_evidence
import recording_review as rr
from audio_review_page import ReviewBoard
from segment_page import SegmentEditor,ScopedDialog
import test_audio_segments as fixture
from test_audio_segments import CUES,NIGHT,add,wav
from vault import Vault,atomic_write,protect


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        f=fixture.Desktop()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f=f
        self.store,self.db,self.src,self.media=f.store,f.db,f.src,f.media
        self.store.set(days=0)
        self.store.flush()

    def editor(self,draft=()):
        x=SegmentEditor(None,self.f.host,self.src,draft,self.f.grant)
        self.addCleanup(x.reject)
        return x

    def test_explicit_progress_reopen_no_text_stale_retention_and_same_titles(self):
        x=self.editor()
        x.a.setValue(2600); x.b.setValue(2900); x.body.setPlainText("unsaved text sentinel")
        self.assertFalse(review._exists(self.db))
        self.f.host.confirm.return_value=False
        x.progress_button.click()
        self.assertFalse(review._exists(self.db))
        self.f.host.confirm.return_value=True
        x.progress_button.click()
        size=self.store.path.read_bytes()
        marker,changed=review.marker(self.store,self.src)
        self.assertFalse(changed)
        self.assertEqual((marker.start_ms,marker.end_ms),(2600,2900))
        self.assertNotIn("unsaved",repr(tuple(self.db.execute("SELECT * FROM audio_review_progress").fetchone())))
        other=add(self.db,self.f.raw,device="same-title-different-device")
        self.assertNotEqual(self.src.key,other.key)
        self.assertIsNone(review.marker(self.store,other)[0])
        self.assertEqual(len(review.entries(self.store,self.media,False,{})[0]),2)
        x.reject()
        target=Vault(self.store.path.parent)
        self.addCleanup(target.db.close)
        self.assertEqual(size,target.path.read_bytes())
        self.assertEqual(review.marker(target,self.src)[0],marker)
        y=self.editor()
        self.assertEqual((y.a.value(),y.b.value()),(2600,2900))
        self.assertFalse(y.body.toPlainText())
        doc=seg.save(self.store,self.src,CUES)
        y.guard()
        self.assertFalse(y.body.toPlainText())
        self.assertEqual(review.marker(self.store,self.src),(None,True))
        states={e.key:e.state for e in review.entries(self.store,self.media,False,{})[0]}
        self.assertEqual(states[self.src.key],"版本已变")
        self.assertIn("缺模型",states[other.key])
        from datetime import date
        import retention
        self.store.set(days=1)
        retention.prune(self.db,retention.limits(self.store),date.today())
        self.assertFalse(self.db.execute("SELECT 1 FROM audio_review_progress").fetchone())

    def test_progress_failure_atomic_and_confirmed_ref_exact(self):
        doc=seg.save(self.store,self.src,CUES)
        self.assertTrue(seg.validate_ref(self.db,ref:=seg.confirmed_ref(self.db,self.src,2600,2900)))
        self.assertIsNone(seg.confirmed_ref(self.db,self.src,3000,3500))
        self.assertFalse(seg.validate_ref(self.db,replace(ref,end_ms=2901)))
        self.assertFalse(review._exists(self.db))
        with patch.object(self.store,"flush",side_effect=OSError("simulated")):
            with self.assertRaises(OSError):
                review.save(self.store,self.src,2600,2900,doc.revision)
        self.assertFalse(review._exists(self.db))
        review.save(self.store,self.src,2600,2900,doc.revision)
        edited=tuple(replace(c,text="revised same span") if c.start_ms==2600 else c for c in CUES)
        seg.save(self.store,self.src,edited,expected=doc.revision)
        self.assertFalse(seg.validate_ref(self.db,ref))
        self.assertEqual(review.marker(self.store,self.src),(None,True))

    def test_waveform_real_worker_drag_keyboard_and_original_hash(self):
        x=self.editor(CUES)
        x.show()
        self.app.processEvents()
        raw_before=self.media.clip(self.src.digest).read_bytes()
        with patch("recording_review.local_runtime",return_value=sys.executable):
            x.wave_button.click()
            proc=x.wave_process
            self.assertIsNotNone(proc)
            self.assertTrue(proc.waitForFinished(15000))
            self.assertIsNone(x.wave_process)
        self.assertEqual(x.wave.active,((1000,3000),))
        self.assertEqual(len(x.wave.peaks),40)
        self.assertEqual(max(x.wave.peaks[:10]),0)
        self.assertGreater(max(x.wave.peaks[10:30]),1000)
        self.assertLessEqual(x.minimumSizeHint().width(),900)
        self.assertLessEqual(x.minimumSizeHint().height(),640)
        x.list.setCurrentRow(2)
        x.step(-1)
        self.assertEqual(x.list.currentRow(),1)
        QTest.keyClick(x,Qt.Key_Right,Qt.AltModifier)
        self.app.processEvents()
        self.assertEqual(x.list.currentRow(),2)
        x.zoom.setChecked(True)
        a=x.wave.x_at(2600);b=x.wave.x_at(2900)
        QTest.mousePress(x.wave,Qt.LeftButton,pos=QPoint(a,20))
        QTest.mouseMove(x.wave,QPoint(b,20))
        QTest.mouseRelease(x.wave,Qt.LeftButton,pos=QPoint(b,20))
        self.assertLessEqual(abs(x.a.value()-2600),500)
        self.assertLessEqual(abs(x.b.value()-2900),500)
        self.assertFalse(x.checked.isChecked())
        self.assertEqual(raw_before,self.media.clip(self.src.digest).read_bytes())
        with patch("recording_review.local_runtime",return_value=sys.executable), \
             patch("audio_evidence.PLAY_RANGES","import sys,time;sys.stdin.buffer.read();time.sleep(60)"):
            x.loop.setChecked(True)
            x.listen.click()
            player=x.player.process
            self.assertIsNotNone(player)
            self.assertEqual(player.arguments()[-1],"1")
            self.f.unlocked.return_value=False
            x.guard()
            self.assertIsNone(x.player.process)
            self.assertFalse(x.wave.peaks)
            self.assertFalse(x.body.toPlainText())
            QCoreApplication.sendPostedEvents(player,QEvent.DeferredDelete)
            self.assertFalse(isValid(player))

    def test_scoped_100_unrelated_writes_same_selected_cue(self):
        seg.save(self.store,self.src,CUES)
        x=ScopedDialog(None,self.f.host,self.src.key,NIGHT,NIGHT+timedelta(days=1),self.f.grant)
        self.addCleanup(x.reject)
        x.text_ok.setChecked(True);x.list.setCurrentRow(1);x.audio_ok.setChecked(True)
        with patch("recording_review.local_runtime",return_value=sys.executable), \
             patch("audio_evidence.PLAY_RANGES","import sys,time;sys.stdin.buffer.read();time.sleep(60)"):
            x.play_button.click()
            proc=x.player.process
            self.assertIsNotNone(proc)
            self.assertTrue(proc.waitForStarted(5000))
            with patch.object(self.media,"read",wraps=self.media.read) as read:
                for i in range(100):
                    self.store.save("other"+str(i),"other.exe",1800000000+i,1800000002+i,480)
                    x.guard()
                    x.player.check()
                    self.assertIs(x.player.process,proc)
                    self.assertEqual(x.list.currentRow(),1)
                read.assert_not_called()
            x.reject()
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))

    def test_project_ui_exact_reference_confirmation_and_undo(self):
        doc=seg.save(self.store,self.src,CUES)
        x=self.editor()
        x.list.setCurrentRow(2)
        linked=set()
        service=SimpleNamespace(choices=lambda db:(("id-a","同名 [a]"),("id-b","同名 [b]")),
            associations=lambda db,ref:tuple(linked),
            associate=Mock(side_effect=lambda store,pid,ref: linked.add(pid)),
            disassociate=Mock(side_effect=lambda store,pid,ref:linked.remove(pid)))
        ref=seg.confirmed_ref(self.db,self.src,2600,2900)
        with patch.dict(sys.modules,{"project_relations":service}), \
             patch.object(QInputDialog,"getItem",return_value=("同名 [b]",True)):
            self.f.host.confirm.return_value=False
            x.project_button.click()
            service.associate.assert_not_called()
            self.f.host.confirm.return_value=True
            x.project_button.click()
            service.associate.assert_called_once_with(self.store,"id-b",ref)
            self.assertEqual(linked,{"id-b"})
            x.unproject_button.click()
            service.disassociate.assert_called_once_with(self.store,"id-b",ref)
            self.assertFalse(linked)
            x.body.setPlainText("edited")
            self.assertFalse(x.project_button.isEnabled())

    @unittest.skipUnless(__import__("importlib.util").util.find_spec("project_relations"),"C worktree not integrated")
    def test_real_project_relation_ui_distinct_names_and_idempotence(self):
        import project_relations as relation
        from test_v22_shared import SharedV22,FIRST,LAST,KINDS,ZONE
        import entity_trends
        sample=SharedV22()
        self.addCleanup(sample.doCleanups)
        store,core,_,_,uid,_,pid,other,*_=sample.fixture()
        src=seg.source(store.db,(uid,))
        host=SimpleNamespace(store=store,confirm=Mock(return_value=True),
                             sync_page=SimpleNamespace(core=core))
        x=SegmentEditor(None,host,src,(),lambda:True)
        self.addCleanup(x.reject)
        x.list.setCurrentRow(1)
        ref=seg.confirmed_ref(store.db,src,660000,690000)
        choices=dict(relation.choices(store.db))
        self.assertIn(pid,choices)
        self.assertIn(other,choices)
        self.assertNotEqual(choices[pid],choices[other])
        with patch.object(QInputDialog,"getItem",return_value=(choices[pid],True)):
            x.project_button.click()
            x.project_button.click()
            self.assertEqual(relation.associations(store.db,ref),(pid,))
            scope=entity_trends.Scope(FIRST,LAST,KINDS,ZONE)
            self.assertEqual(len(relation.scoped(store.db,scope,pid)),1)
            self.assertFalse(relation.scoped(store.db,scope,other))
            x.unproject_button.click()
            self.assertFalse(relation.associations(store.db,ref))
            x.project_button.click()
            self.assertEqual(len(relation.scoped(store.db,scope,pid)),1)

    def test_real_memory_entry_authorizes_body_only_after_selection(self):
        from memory_page import MemoryPage
        self.f.host.assistant_page=Mock()
        page=MemoryPage(self.f.host)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.lock)
        doc=seg.save(self.store,self.src,CUES)
        review.save(self.store,self.src,2600,2900,doc.revision)
        errors=[]
        checked=[]
        def inspect():
            board=page.review_board
            try:
                self.assertIsInstance(board,ReviewBoard)
                self.assertEqual(board.list.count(),1)
                self.assertNotIn(CUES[2].text,board.list.item(0).text())
                board.list.setCurrentRow(0)
                self.f.host.confirm.return_value=False
                board.open.click()
                self.assertIsNone(board.editor)
                self.f.host.confirm.return_value=True
                def inspect_editor():
                    editor=board.editor
                    try:
                        self.assertEqual(editor.body.toPlainText(),CUES[2].text)
                        self.assertEqual(editor.list.currentRow(),2)
                        self.assertEqual((editor.a.value(),editor.b.value()),(2600,2900))
                        page.lock()
                        self.assertFalse(editor.body.toPlainText())
                        self.assertFalse(board.rows)
                        checked.append(True)
                    except BaseException as exc:errors.append(exc)
                    finally:
                        if editor:editor.reject()
                QTimer.singleShot(0,inspect_editor)
                board.open.click()
            except BaseException as exc:errors.append(exc)
            finally:board.reject()
        QTimer.singleShot(0,inspect)
        page.open_review_board()
        if errors:raise errors[0]
        self.assertEqual(checked,[True])


class CompactReviewLayout(unittest.TestCase):
    def test_real_transcribe_large_font_and_long_queue_status(self):
        from activity import Store
        import main
        app=QApplication.instance() or QApplication([])
        style=app.styleSheet()
        # Explicitly enlarge the normal app fonts rather than substitute a
        # smaller font to disguise width pressure.
        app.setStyleSheet(main.STYLE.replace("font: 14px","font: 20px").replace("font-size:13px","font-size:19px"))
        store=Store(":memory:")
        self.addCleanup(store.db.close)
        with patch("windows.register",return_value=False),patch("windows.unlocked",return_value=True), \
             patch("windows.current",side_effect=AssertionError("unexpected real capture")):
            w=main.Window(store)
            try:
                w.timer.stop()
                w.maintenance.stop()
                w.show()
                w.resize(900,640)
                w.navigation.go("transcribe")
                app.processEvents()
                page=w.navigation.active.subpage
                memory=w.memory_page
                self.assertIs(page,memory.audio)
                self.assertTrue(memory.progress.wordWrap())
                self.assertGreaterEqual(memory.progress.font().pixelSize(),19)
                memory.progress.setText("识别中 123456789 秒 · 排队 123456789 · 待校对 123456789 · 共 123456789 段")
                app.processEvents()
                self.assertEqual((w.width(),w.height()),(900,640))
                self.assertGreaterEqual(page.width(),page.minimumSizeHint().width())
                self.assertGreaterEqual(page.height(),page.minimumSizeHint().height())
                for widget in (memory.toggle,memory.review_button,memory.segment_button,memory.files,memory.editor):
                    self.assertTrue(widget.isVisible())
                    self.assertTrue(page.rect().contains(widget.mapTo(page,QPoint(0,0))))
                    self.assertTrue(page.rect().contains(widget.mapTo(page,QPoint(widget.width()-1,widget.height()-1))))
                inspected=[]
                def close_board():
                    board=memory.review_board
                    if board and board.isVisible():
                        inspected.append(True)
                        board.reject()
                QTimer.singleShot(0,close_board)
                QTest.mouseClick(memory.review_button,Qt.LeftButton)
                self.assertEqual(inspected,[True])
            finally:
                w.quit_app()
                w.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                app.setStyleSheet(style)


class WaveTests(unittest.TestCase):
    def decode(self,raw,ms):
        stdout=subprocess.run([sys.executable,"-I","-c",rr.WAVEFORM,str(ms)],input=raw,capture_output=True,
                              check=True,timeout=30).stdout
        return rr.parse_waveform(stdout,ms)

    def test_silent_and_continuous_wav_and_invalid_output(self):
        peaks,active=self.decode(wav([0]*50),1000)
        self.assertEqual(peaks,(0,)*10)
        self.assertFalse(active)
        peaks,active=self.decode(wav([1]*50),1000)
        self.assertEqual(active,((0,1000),))
        self.assertTrue(all(peaks))
        for malformed in (b'{"peaks":[-1],"active":[]}',b'{"peaks":[1],"active":[[0,1001]]}'):
            with self.assertRaises(ValueError):rr.parse_waveform(malformed,1000)

    @unittest.skipUnless(shutil.which("ffmpeg"),"optional M4A encoder")
    def test_m4a_waveform_time_tolerance(self):
        audio=wav([0]*25+[1]*50+[0]*25)
        raw=subprocess.run(["ffmpeg","-v","error","-i","pipe:0","-c:a","aac","-f","mp4",
                            "-movflags","frag_keyframe+empty_moov","pipe:1"],input=audio,capture_output=True,
                            check=True,timeout=30).stdout
        peaks,active=self.decode(raw,2000)
        self.assertEqual(len(peaks),20)
        self.assertEqual(len(active),1)
        self.assertLessEqual(abs(active[0][0]-500),500)
        self.assertLessEqual(abs(active[0][1]-1500),500)
