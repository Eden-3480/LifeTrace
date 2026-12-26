import unittest
from unittest.mock import patch
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage
import capture_page as cp
from activity import Store, Tracker


class CaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_crop_and_skip(self):
        image = QImage(100, 200, QImage.Format_RGB32)
        image.fill(0)
        source = (42, 17, "demo.exe")
        with patch.object(cp, "client", return_value=image), patch.object(cp, "target", return_value=source), patch.object(cp.win, "unlocked", return_value=True), patch.object(cp.ocr, "recognize", return_value="abc") as recognize:
            job = cp.Scan(None, source, [10,20,30,40], None)
            job.run()
            result = QImage.fromData(recognize.call_args.args[0])
            self.assertEqual((result.width(), result.height()), (60,80))
            cp.Scan(None, source, job.margins, job.digest).run()
            recognize.assert_called_once()

    def test_stop_and_lock(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        tracker = Tracker(store)
        tracker.allowed = {"demo.exe"}
        w = SimpleNamespace(recording=True, tracker=tracker)
        page = cp.CapturePage(w)
        with patch.object(cp, "target", return_value=(42,17,"demo.exe")) as target, patch.object(cp.win, "unlocked", return_value=True), patch.object(cp.Scan, "start"), patch.object(cp, "client") as client:
            page.prepare()
            page.deadline = 0
            page.tick()
            self.assertFalse(page.active)
            page.toggle()
            self.assertTrue(page.active)
            for text in ["abc def", "abc  def"]:
                page.worker.text = text
                page.finish()
                page.next_scan = 0
                page.tick()
            self.assertEqual(page.draft.toPlainText().count("abc"), 1)
            target.return_value = (43,17,"demo.exe")
            page.tick()
            self.assertFalse(page.active)
            page.lock()
            page.worker.text = "discard"
            page.finish()
            self.assertFalse(page.draft.toPlainText())
            client.assert_not_called()
