import os
import tempfile
import unittest
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from main import Window, QApplication
from vault import Vault
import memory
from archive_page import backup


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_sync_lifecycle(self):
        with tempfile.TemporaryDirectory() as name:
            w=Window(Vault(Path(name)))
            self.addCleanup(w.close)
            p=w.sync_page
            self.assertIsNone(p.listener)
            p.start("127.0.0.1",0,None)
            p.audio.setChecked(True)
            self.assertTrue(p.core.media.enabled)
            p.issue(True)
            self.assertFalse(p.copy.isEnabled())
            self.assertTrue(p.core.code.isdigit())
            p.issue()
            self.assertTrue(p.copy.isEnabled())
            self.assertFalse(p.image.pixmap().isNull())
            code=p.core.code
            p.core.deadline=time.monotonic()-1
            p.tick()
            self.assertFalse(p.core.code)
            p.issue()
            self.assertNotEqual(code,p.core.code)
            p.core.pair(dict(code=p.core.code,device="test",name="Demo"))
            p.tick()
            self.assertEqual(p.devices.rowCount(),1)
            self.assertFalse(p.copy.isEnabled())
            p.issue()
            w.lock_tools()
            self.assertFalse(p.core.media.enabled)
            self.assertIsNone(p.listener)
            self.assertFalse(p.core.code)
            p.devices.selectRow(0)
            with patch.object(w,"confirm",return_value=True):
                p.revoke()
            self.assertFalse(p.core.devices)

    def test_review_is_local_until_saved(self):
        import hub
        from datetime import date
        from recording_review import Review,launch_assistant
        with tempfile.TemporaryDirectory() as name:
            w=Window(Vault(Path(name)))
            events=hub.demo(date.today())
            uid=hub.validate(events[6])[0]
            hub.commit(w.store.db,[hub.validate(e) for e in events])
            with w.store.db as db:
                db.execute("INSERT INTO media_links VALUES(?,?,?)",(uid,"a"*64,".wav"))
            dialog=Review(w,events[6],w.sync_page.core.media,"a"*64)
            dialog.related()
            self.assertTrue(dialog.context.toPlainText())
            dialog.text.setPlainText("synthetic review")
            self.assertEqual(db.execute("SELECT count(*) FROM notes").fetchone()[0],0)
            dialog.commit(True)
            self.assertEqual(db.execute("SELECT body FROM notes").fetchone()[0],"synthetic review")
            launch_assistant(w,events[6])
            self.assertEqual(w.assistant_page.mode.currentIndex(),0)
            self.assertFalse(w.assistant_page.send.isEnabled())
            w.close()

    def test_auto_archive(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            store=Vault(root)
            window=Window(store)
            window.timer.stop()
            window.maintenance.stop()
            page=window.archive_page
            password="synthetic-archive-2026"
            page.path.setText(name)
            page.secret.setText(password)
            def wait():
                end=time.monotonic()+15
                while page.busy() and time.monotonic()<end:
                    self.app.processEvents()
                    time.sleep(.01)
                self.assertFalse(page.busy())
                self.assertIsNotNone(page.identity,page.status.text())
            page.auto.setChecked(True)
            wait()
            page.tick()
            self.assertFalse(page.busy())
            memory.note(store.db,"synthetic-title","sample-note")
            page.tick()
            wait()
            window.lock_tools()
            self.assertFalse(page.auto.isChecked())
            self.assertEqual(page.secret.text(),"")
            store.delete()
            page.secret.setText(password)
            from PySide6.QtWidgets import QMessageBox
            with patch.object(QMessageBox,"question",return_value=QMessageBox.No) as ask:
                page.run(True)
                self.assertIn("新增",ask.call_args.args[2])
                self.assertIsNone(store.db.execute("SELECT body FROM notes").fetchone())
            with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
                page.run(True)
            self.assertEqual(store.db.execute("SELECT body FROM notes").fetchone()[0],"sample-note")
            window.close()
            s=Vault(root)
            self.assertEqual(s.db.execute("SELECT title FROM notes").fetchone()[0],"synthetic-title")
            s.db.close()

    def test_providers(self):
        with tempfile.TemporaryDirectory() as name:
            w=Window(Vault(Path(name)))
            memory.note(w.store.db,"example","test body")
            p=w.assistant_page
            p.sources[2].setChecked(True)
            for mode in ("DeepSeek 问答","GPT 问答","Ollama 问答"):
                p.mode.setCurrentText(mode)
                p.query.setText("example")
                p.key.setText("dummy-token")
                with patch("assistant_page.request_model",return_value={"choices":[{"message":{"content":"response"}}],"message":{"content":"response"}}) as req:
                    p.preview()
                    self.assertTrue(p.send.isEnabled())
                    req.assert_not_called()
                    p.submit()
                    time.sleep(.1)
                    p.poll()
                    self.assertIn("response",p.output.toPlainText())
                    self.assertEqual(req.call_args[0][2],"dummy-token" if "Ollama" not in mode else "")
            w.close()
