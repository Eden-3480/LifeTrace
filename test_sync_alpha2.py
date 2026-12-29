"""Offline Qt device-management regression with a synthetic in-memory database."""
import os
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from datetime import date
from PySide6.QtWidgets import QApplication
from activity import Store
from sync_page import SyncPage
from sync_server import Trace
import hub
from main import button, label, row, table, fill


class DevicePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_local_detail_and_privacy(self):
        store = Store(":memory:")
        page = SyncPage(SimpleNamespace(store=store, confirm=lambda *_: False),
                        button, label, row, table, fill)
        try:
            core = page.core
            code = core.issue()
            status, pair = core.dispatch("POST","/api/v1/devices/pair","",
                dict(code=code, device="private_device_identifier", name="Private Name"))
            self.assertEqual(status, 200)
            auth = "Bearer "+pair["token"]
            event = dict(hub.demo(date.today())[1], device="private_device_identifier")
            self.assertEqual(core.dispatch("POST","/api/v1/sync/events",auth,
                dict(device=event["device"],events=[event]))[0],200)
            core.dispatch("POST","/api/v1/media/open",auth,{})
            page.refresh()
            self.assertEqual(page.devices.item(0,1).text(),"手机")
            self.assertNotIn(event["device"],page.devices.item(0,1).toolTip())
            page.devices.selectRow(0)
            self.assertTrue(page.details.isEnabled())
            self.assertIn("录音",page.hint.text())
            with patch("sync_server.time.monotonic",return_value=100):
                core.dispatch("POST","/api/v1/sync/clock",auth,dict(offset_ms=400000,uncertainty_ms=600))
            with patch("sync_server.time.monotonic",return_value=101):
                core.dispatch("POST","/api/v1/sync/clock",auth,dict(offset_ms=400000,uncertainty_ms=600))
                page.selection()
                self.assertIn("超过 5 分钟",page.hint.text())
                details=page.device_details(event["device"])
            with patch("sync_server.time.monotonic",return_value=702):
                page.selection()
                self.assertIn("未知",page.hint.text())
            self.assertIn("最近数据确认",details)
            self.assertIn("录音",details)
            page.core.history.append(Trace("secret-time", "secret-channel", 503, True, "secret-payload"))
            report=page.diagnostic_report()
            for secret in (pair["token"], code, event["device"], "Private Name", "secret-time",
                           "secret-channel", "secret-payload"):
                self.assertNotIn(secret,details)
                self.assertNotIn(secret,report)
            for phrase in ("配对步骤", "待发事件", "HTTP 403", "HTTP 503", "加密库与磁盘"):
                self.assertIn(phrase, report)
            with TemporaryDirectory() as folder:
                file = Path(folder)/"report.txt"
                with patch("sync_page.QFileDialog.getSaveFileName", return_value=(str(file), "")):
                    page.save_diagnostics(page, report)
                self.assertEqual(file.read_text(encoding="utf-8"), report+"\n")
        finally:
            page.clock_timer.stop()
            page.close()
            store.db.close()


if __name__=="__main__":
    unittest.main()
