import hashlib
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication,QEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid
import hub
import memory
import memory_page as page
from media_sync import Media
from vault import Vault, atomic_write, protect


class MemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Vault(Path(tmp.name))
        self.db = self.store.db
        self.addCleanup(self.db.close)
        self.media = Media(self.store)
        self.media.allow(True)
        self.host = SimpleNamespace(store=self.store, sync_page=SimpleNamespace(core=SimpleNamespace(media=self.media)),
                                    assistant_page=Mock(), confirm=Mock(return_value=True))
        self.page = page.MemoryPage(self.host)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.lock)
        self.enterContext(patch("windows.unlocked", return_value=True))
        self.enterContext(patch("recording_review.local_tools", return_value=(sys.executable,Path("build/whisper-tiny.pt"))))

    def add_clip(self, raw=b"synthetic", ms=2000):
        sha = hashlib.sha256(raw).hexdigest()
        now = datetime.now().astimezone()
        event = dict(kind="audio",v=1,device="test",id=sha,source="watch_audio",
                     start=now.isoformat(),end=(now+timedelta(milliseconds=ms)).isoformat(),
                     data=dict(duration_ms=ms,title="synthetic.m4a",transcript="",path=""))
        row = hub.validate(event)
        hub.commit(self.db,[row])
        atomic_write(self.media.clip(sha), protect(raw))
        with self.db:
            self.db.execute("INSERT INTO media_links VALUES (?,?,?)", (row[0],sha,".m4a"))
        return sha

    def wait_done(self, seconds=10):
        end = time.monotonic()+seconds
        while self.page.busy() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.02)
        self.assertFalse(self.page.busy())

    def test_daily(self):
        today = date.today()
        memory.note(self.db, "设计评审", "待办：核对样本。")
        hub.commit(self.db, [hub.validate(e) for e in hub.demo(today)])
        p = self.page
        p.generate()
        body = p.report.toPlainText()
        for word in ("¥21.70","手机前台","步数","录音合计","关键词","□  待办","周五前完成"):
            self.assertIn(word, body)
        p.save_daily()
        p.save_daily()
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes").fetchone()[0],2)
        p.generate()
        self.assertEqual(body,p.report.toPlainText())
        p.lock()
        self.assertFalse(p.report.toPlainText())

    def test_summary_confirmation(self):
        p = self.page
        dialog = p.dialog = page.SummaryDialog(p, "合成摘要")
        self.addCleanup(dialog.deleteLater)
        with patch("assistant_page.request_model", return_value={"message":{"content":"模型摘要"}}) as request:
            dialog.prepare()
            self.assertIn("合成摘要",dialog.output.toPlainText())
            dialog.mode.setCurrentText("GPT 问答")
            dialog.key.setText("synthetic")
            dialog.prepare()
            self.assertNotIn("synthetic",dialog.output.toPlainText())
            dialog.model.setText("other")
            dialog.submit()
            request.assert_not_called()
            dialog.mode.setCurrentText("Ollama 问答")
            dialog.prepare()
            raw = dialog.pending
            dialog.submit()
            self.wait_done()
            request.assert_called_once_with(dialog.url,raw,"")
            self.assertEqual(dialog.output.toPlainText(),"模型摘要")
            p.lock()
            self.assertFalse(dialog.output.toPlainText())

    def test_queue(self):
        p = self.page
        p.toggle_queue()
        key = self.add_clip()
        with patch("recording_review.WORKER", "import time; time.sleep(60)"):
            p.tick()
            self.assertTrue(p.busy())
            proc=p.process
            p.cancel_clip()
            self.assertFalse(p.busy())
            QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))
        with patch("recording_review.WORKER", "import sys; sys.exit(3)"):
            p.retry_clip()
            p.tick()
            self.wait_done()
        self.assertEqual(p.clips[key].state, "失败")
        with patch("recording_review.WORKER", "import sys; assert sys.stdin.buffer.read()==b'synthetic'; print('ok')"):
            p.retry_clip()
            p.tick()
            proc=p.process
            self.wait_done()
            if isValid(proc):
                QCoreApplication.sendPostedEvents(proc,QEvent.DeferredDelete)
            self.assertFalse(isValid(proc))
        self.assertEqual(p.editor.toPlainText(), "ok")
        self.assertFalse(self.db.execute("SELECT 1 FROM notes").fetchone())
        p.editor.setPlainText("校对")
        p.save_clip()
        p.lock()
        self.assertFalse(p.editor.toPlainText())
        self.assertFalse(p.scan.isActive())
        p.reload()
        self.assertEqual(p.current.state, "已保存")
        self.assertEqual(self.db.execute("SELECT body FROM notes").fetchone()[0], "校对")

    def test_locked_and_deleted(self):
        p = self.page
        self.add_clip()
        p.reload()
        self.assertFalse(p.busy())
        with patch("recording_review.WORKER","import time;time.sleep(60)"):
            p.toggle_queue()
            self.assertTrue(p.busy())
            p.lock()
            self.assertFalse(p.busy())
            p.reload()
            p.editor.setPlainText("临时")
            self.store.delete()
            p.save_clip()
            self.assertFalse(p.clips)
            self.assertFalse(self.db.execute("SELECT 1 FROM notes").fetchone())

    @unittest.skipUnless(os.getenv("LIFETRACE_TEST_WHISPER")=="1", "optional synthetic Whisper integration")
    def test_whisper(self):
        raw = Path("build/synth-v13.m4a").read_bytes()
        from media_sync import duration
        self.add_clip(raw, duration(raw,".m4a"))
        self.page.toggle_queue()
        self.wait_done(120)
        self.assertTrue(self.page.editor.toPlainText().strip(),self.page.message.text())
