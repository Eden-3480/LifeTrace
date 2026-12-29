"""Only generated audio, local temporary stores and isolated child processes. No real sound."""
from datetime import datetime
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtCore import QCoreApplication,QEvent
from PySide6.QtWidgets import QApplication,QPlainTextEdit
from shiboken6 import isValid

import audio_evidence as evidence
import hub
import hub_audio
import knowledge
import memory
import recording_review
from media_sync import Media
from test_media import synthetic
from vault import Vault,atomic_write,protect


class Timings(unittest.TestCase):
    def test_bounded_unique_cues(self):
        body="[00:00:00.123] 首段\n[00:00:07.540] 目标片段\n09:00 结尾"
        self.assertEqual(evidence.locate(body,"…目标片段…",10000),7540)
        self.assertEqual(evidence.locate(body,"首段",500),123)
        self.assertIsNone(evidence.locate(body,"结尾",540000))
        self.assertIsNone(evidence.locate(body,"段",10000))
        self.assertIsNone(evidence.locate(body,"未命中",20000))
        self.assertIsNone(evidence.locate("纯文本","纯文本",900))
        self.assertIsNone(evidence.milliseconds("00:90:15"))
        self.assertEqual(evidence.display(3600100),"01:00:00.100")
        self.assertEqual(evidence.locate("00:00:04,250 --> 00:00:05,200\n目标","目标",5000),4250)

    def test_segment_formatter(self):
        worker = """import sys
out={"segments":[{"start":0.04,"text":"first"},{"start":4.28,"text":"  "},{"start":10.001,"text":"last"}]}
""" + recording_review.FORMAT_SEGMENTS
        result=subprocess.run([sys.executable,"-I","-c",worker],capture_output=True,timeout=20,check=True)
        self.assertEqual(result.stdout,b"[00:00:00.040] first\n[00:00:10.001] last")

    def test_clip_worker_without_audio_device(self):
        if subprocess.run([sys.executable,"-I","-c","import av"],stderr=subprocess.DEVNULL).returncode:
            self.skipTest("external PyAV unavailable")
        program=recording_review.DECODER+evidence.SLICE+"\nsys.stdout.buffer.write(buf.getvalue())"
        for offset,seconds in ((1000,15),(27000,.5)):
            result=subprocess.run([sys.executable,"-I","-c",program,str(offset)],input=synthetic(),
                                  capture_output=True,timeout=25,check=True)
            with wave.open(io.BytesIO(result.stdout)) as clip:
                self.assertEqual(clip.getnframes()/clip.getframerate(),seconds)


class Links(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Vault(self.root)
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.media=Media(self.store)
        self.media.allow(True)
        self.raw=synthetic()
        self.sha=hashlib.sha256(self.raw).hexdigest()
        self.start=datetime.now().astimezone().replace(microsecond=0)
        self.path=self.root/"test.wav"
        self.path.write_bytes(self.raw)

    def attach(self):
        self.path.with_suffix(".txt").write_text("[00:00:02.210] 联调录音",encoding="utf8")
        event=hub_audio.recording(self.path,self.start,"synthetic")
        event["data"]["path"]=""
        row=hub.validate(event)
        hub.commit(self.db,[row])
        atomic_write(self.media.clip(self.sha),protect(self.raw))
        with self.db:
            self.db.execute("INSERT INTO media_links VALUES (?,?,?)",(row[0],self.sha,".wav"))
        memory.note(self.db,"录音 "+self.sha[:10]+" · test.wav","[00:01] 独立笔记",self.start)
        return row[0]

    def test_wireless_link_and_note(self):
        uid=self.attach()
        note=knowledge.search(self.db,"独立笔记",["notes"]).hits[0]
        audio=knowledge.search(self.db,"联调录音",["audio"]).hits[0]
        for hit in (note,audio):
            target=evidence.resolve(self.db,hit)
            self.assertEqual(target.uid,uid)
            self.assertFalse(target.local)
        self.db.execute("DELETE FROM hub_events WHERE uid=?",(uid,))
        self.assertIsNone(evidence.resolve(self.db,note))
        self.assertIsNone(evidence.resolve(self.db,audio))
        self.assertTrue(note.read(self.db))

    def test_select_sentence_refines_position(self):
        self.attach()
        self.db.execute("UPDATE notes SET body=?",("[00:01] 第一段\n[00:09] 第二段",))
        hit=knowledge.search(self.db,"第二段",["notes"]).hits[0]
        bar=evidence.PlaybackBar(SimpleNamespace(store=self.store))
        self.addCleanup(bar.deleteLater)
        editor=QPlainTextEdit()
        self.addCleanup(editor.deleteLater)
        bar.track_selection(editor)
        editor.setPlainText(hit.read(self.db))
        bar.bind(hit)
        self.assertEqual(bar.offset,1000)
        self.assertTrue(editor.find("第二段"))
        self.assertEqual(bar.offset,9000)
        bar.clear()
        editor.selectAll()
        self.assertIsNone(bar.offset)

    def test_external_srt_requires_exact_audio_and_text(self):
        srt=self.path.with_suffix(".srt")
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n开头\n\n2\n00:00:05,600 --> 00:00:06,700\n关键段",encoding="utf8")
        event=hub_audio.recording(self.path,self.start,"synthetic")
        self.assertEqual(event["data"]["transcript"],"开头\n关键段")
        hub.commit(self.db,[hub.validate(event,True)])
        audio=knowledge.search(self.db,"关键段",["audio"]).hits[0]
        target=evidence.resolve(self.db,audio)
        self.assertTrue(target.local)
        self.assertEqual(evidence.local_clip(target,self.path,"关键段"),(self.raw,5600))
        srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n另一个文件",encoding="utf8")
        with self.assertRaises(ValueError):
            evidence.local_clip(target,self.path,"关键段")
        self.path.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            evidence.local_clip(target,self.path,"关键段")

    @patch("recording_review.local_runtime",return_value=sys.executable)
    @patch("audio_evidence.PLAY","import sys,time;sys.stdin.buffer.read();time.sleep(10)")
    @patch("windows.unlocked",return_value=True)
    def test_only_play_on_confirmation_and_stop_on_lock(self,unlocked,runtime):
        self.attach()
        host=SimpleNamespace(store=self.store,confirm=Mock(return_value=False),
                             sync_page=SimpleNamespace(core=SimpleNamespace(media=self.media)))
        bar=evidence.PlaybackBar(host)
        self.addCleanup(bar.deleteLater)
        self.addCleanup(bar.clear)
        hit=knowledge.search(self.db,"独立笔记",["notes"]).hits[0]
        with patch.object(self.media,"read",wraps=self.media.read) as reader:
            bar.bind(hit,"独立笔记")
            self.assertEqual(bar.offset,1000)
            bar.play()
            reader.assert_not_called()
            host.confirm.return_value=True
            bar.play()
            reader.assert_called_once_with(self.sha)
            proc=bar.process
            self.assertTrue(proc.waitForStarted(5000))
            unlocked.return_value=False
            bar.check()
            self.assertIsNone(bar.process)
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))
            self.assertIsNone(bar.hit)
            self.assertFalse(bar.status.text())
