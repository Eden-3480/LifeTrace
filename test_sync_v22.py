"""v2.2 synthetic receiver checks, Android wire compatibility, compact device UI."""
import base64
from datetime import date, datetime, timedelta
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QTableWidget

from activity import Store
from main import button, fill, label, row, table
from media_sync import BLOCK
from sync_page import SyncPage
from sync_server import Listener, SyncCore
from test_media import synthetic
from vault import Vault

ROOT = Path(__file__).resolve().parent


def summary(**sources):
    return dict(v=1, sources=sources)


def pair(core, key="device", watch=False):
    status, response = core.dispatch("POST", "/api/v1/devices/pair", "",
                                     dict(code=core.issue(watch), device=key, name="PRIVATE-NAME"))
    assert status == 200
    return "Bearer " + response["token"]


def event(source, key="device", days=0, uid="event"):
    start = datetime.combine(date.today()-timedelta(days=days), datetime.min.time()).astimezone()
    if source == "usage":
        return dict(v=1, kind="phone", source="android_usage", device=key, id=uid,
                    start=start.isoformat(), end=(start+timedelta(minutes=1)).isoformat(),
                    data=dict(app="PRIVATE-PACKAGE"))
    return dict(v=1, kind="health", source="health_connect", device=key, id=uid,
                start=start.isoformat(), end=start.isoformat(),
                data=dict(origin="PRIVATE-HEALTH-APP", metric=source, value=8976, unit="count"))


class Receiver(unittest.TestCase):
    def setUp(self):
        store = self.store = Store(":memory:")
        self.addCleanup(store.db.close)
        self.core = SyncCore(store)
        self.auth = pair(self.core)

    def call(self, route, data, status=200, *, auth=None, method="POST"):
        actual, result = self.core.dispatch(method,"/api/v1/"+route,
                                            self.auth if auth is None else auth,data)
        self.assertEqual(status, actual)
        return result

    def test_optional_read_only_and_private(self):
        before = self.store.db.serialize()
        first = self.call("sync/status",{},method="GET")
        self.assertEqual(first["self_check"],1)
        self.call("sync/self-check",summary(steps=dict(state="empty",queued=0,awaiting=0)))
        check = self.core.source_status("device")
        self.assertEqual(check["steps"]["device"].state,"empty")
        self.assertEqual(check["steps"]["device"].queued,0)
        self.assertIsNone(check["steps"]["windows"])
        self.assertIsNone(check["usage"]["device"])
        self.assertEqual({k:v for k,v in first.items() if k!="server_time"},
                         {k:v for k,v in self.call("sync/status",{},method="GET").items() if k!="server_time"})
        self.assertEqual(before,self.store.db.serialize())
        self.assertFalse(self.core.device_history("device"))
        restarted=SyncCore(self.store)
        self.assertIsNone(restarted.source_status("device")["steps"]["device"])

    def test_strict_shape_and_bounded_counts(self):
        safe = summary(steps=dict(state="read_failed"))
        self.call("sync/self-check", safe, 401, auth="Bearer wrong")
        for invalid in ({},summary(),dict(safe,v=True),dict(safe,v=2),dict(safe,device="external"),
                        dict(safe,sources=[]), summary(bill=dict(state="empty")),
                        summary(steps=dict(state="read_failed",health_value=123)),
                        summary(steps=dict(state="x")),summary(steps=dict(state=[])),
                        summary(steps=dict(state="unknown",queued=0)),
                        summary(steps=dict(state="not_authorized",queued=0)),
                        summary(steps=dict(state="ready",queued=True)),
                        summary(steps=dict(state="ready",queued=-1)),
                        summary(steps=dict(state="ready",queued=10001)),
                        summary(steps=dict(state="ready",awaiting=1)),
                        summary(steps=dict(state="ready",queued=2,awaiting=3))):
            self.call("sync/self-check", invalid, 400)
        self.assertFalse(self.core.self_checks)
        self.call("sync/self-check", safe)
        self.assertIsNone(self.core.source_status("device")["steps"]["device"].queued)
        self.call("sync/self-check", dict(safe,source="private"), 400)
        self.assertEqual(self.core.source_status("device")["steps"]["device"].state,"read_failed")

    def test_expiry_replacement_and_host_time(self):
        first=summary(steps=dict(state="ready",queued=4,awaiting=2))
        with patch("sync_server.time.monotonic", return_value=500):
            self.call("sync/self-check",first)
        with patch("sync_server.time.monotonic", return_value=1099):
            self.assertEqual(self.core.source_status("device")["steps"]["device"].awaiting,2)
        with patch("sync_server.time.monotonic", return_value=1100):
            step = self.core.source_status("device")["steps"]
            self.assertTrue(step["stale"])
            self.assertIsNone(step["device"])
            self.assertFalse(self.core.self_checks)
            self.call("sync/self-check",summary(usage=dict(state="empty")))
            current = self.core.source_status("device")
            self.assertIsNone(current["steps"]["device"])
            self.assertEqual(current["usage"]["device"].state,"empty")

    def test_watch_scope_revoke_and_listener_stop(self):
        watch = pair(self.core,"watch",True)
        self.call("sync/self-check",summary(steps=dict(state="ready")),403,auth=watch)
        self.call("sync/self-check",summary(recording=dict(state="ready",queued=2,awaiting=1)),auth=watch)
        self.assertEqual(list(self.core.source_status("watch")),["recording"])
        self.assertIsNone(self.core.source_status("device")["recording"]["device"])
        listener = Listener(self.core,"127.0.0.1",0,None)
        self.addCleanup(listener.close)
        listener.close()
        self.assertFalse(self.core.self_checks)
        self.assertIsNone(self.core.source_status("watch")["recording"]["device"])
        self.call("sync/self-check",summary(recording=dict(state="ready")),auth=watch)
        self.call("devices/unpair",{},auth=watch)
        self.assertFalse(self.core.self_checks)
        self.assertFalse(self.core.source_status("watch"))
        self.call("sync/self-check",summary(recording=dict(state="ready")),401,auth=watch)

    def test_per_source_receipts_remain_separate_from_claims(self):
        self.call("sync/self-check",summary(steps=dict(state="read_failed",queued=8),usage=dict(state="empty")))
        usage, health, expired = event("usage"), event("steps"), event("steps",days=40,uid="old")
        response = self.call("sync/events",dict(device="device",events=[usage,usage,health,expired]))
        self.assertEqual(response,dict(ok=True,inserted=2,duplicates=1,expired=1))
        result=self.core.source_status("device")
        self.assertEqual(result["steps"]["windows"],dict(state="confirmed",inserted=1,duplicates=0,expired=1))
        self.assertEqual(result["usage"]["windows"],dict(state="confirmed",inserted=1,duplicates=1,expired=0))
        self.assertEqual(result["usage"]["device"].state,"empty")
        self.assertIsNone(result["sleep"]["windows"])
        self.call("sync/self-check",summary(steps=dict(state="not_authorized"),usage=dict(state="ready")))
        response = self.call("sync/events",dict(device="device",events=[usage]))
        self.assertEqual(response,dict(ok=True,inserted=0,duplicates=1,expired=0))
        result=self.core.source_status("device")
        self.assertEqual(result["steps"]["device"].state,"not_authorized")
        self.assertEqual(result["steps"]["windows"]["inserted"],1)
        self.assertEqual(result["usage"]["windows"]["duplicates"],1)

    def test_failed_save_not_a_receipt(self):
        e=event("usage")
        with patch.object(self.store,"flush",side_effect=OSError):
            self.call("sync/events",dict(device="device",events=[e]),503)
        self.assertEqual(self.core.source_status("device")["usage"]["windows"],dict(state="error",status=503))
        reply=self.call("sync/events",dict(device="device",events=[e]))
        self.assertEqual(reply["duplicates"],1)
        self.assertEqual(self.core.source_status("device")["usage"]["windows"]["duplicates"],1)

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"),"JDK 17 required")
    def test_java_two_clients_http_tls_and_legacy_fallback(self):
        """Real Java wire and optional endpoint over loopback, no Android runtime."""
        android=ROOT/"android-bridge"
        source=android/"src/main/java/local/lifetrace"
        with TemporaryDirectory() as folder:
            subprocess.run(["javac","-encoding","UTF-8","--release","17","-d",folder,
                            source/"Transport.java",source/"DeviceCheck.java",
                            android/"checks/SelfCheckProbe.java"],check=True,timeout=45)
            for legacy in (False,True):
                ordinary=self.core.route
                unsupported_posts=[]
                def route(method,path,auth,body):
                    if path.endswith("/self-check"):
                        unsupported_posts.append(1)
                        return 404, {"ok": False}
                    status,result=ordinary(method,path,auth,body)
                    if path.endswith("/status"):
                        result.pop("self_check",None)
                    return status,result

                actual=self.core.route
                if legacy:
                    self.core.route=route
                try:
                    listener=Listener(self.core,"127.0.0.1",0,None)
                    try:
                        code=self.core.issue(watch=True)
                        with subprocess.Popen(["java","-cp",folder,"local.lifetrace.SelfCheckProbe",
                                               "old" if legacy else "new"],stdin=subprocess.PIPE,
                                               stdout=subprocess.PIPE,text=True) as proc:
                            proc.stdin.write(listener.endpoint+"|"+code+"\n")
                            proc.stdin.close()
                            deadline=time.monotonic()+15
                            while proc.poll() is None and time.monotonic()<deadline:
                                listener.pump()
                                time.sleep(.01)
                            if proc.poll() is None:
                                proc.kill()
                                self.fail("JVM probe timed out")
                            self.assertEqual(proc.returncode,0,proc.stdout.read())
                        name="qa-old" if legacy else "qa-new"
                        check=self.core.source_status(name)["recording"]["device"]
                        if legacy:
                            self.assertFalse(unsupported_posts)
                            self.assertIsNone(check)
                        else:
                            self.assertEqual((check.queued,check.awaiting),(10000,1))
                        self.assertEqual(self.core.devices[name]["last"],"")
                    finally:
                        listener.close()
                finally:
                    self.core.route=actual


class Recording(unittest.TestCase):
    def test_resume_lost_ack_disk_space_and_revoke(self):
        with TemporaryDirectory() as folder:
            store=Vault(Path(folder))
            self.addCleanup(store.db.close)
            core=SyncCore(store)
            auth=pair(core,"watch",True)
            core.media.allow(True)
            raw=synthetic()
            digest=hashlib.sha256(raw).hexdigest()

            def call(action,expect=200,**data):
                status,response=core.dispatch("POST","/api/v1/media/"+action,auth,dict(sha256=digest,**data))
                self.assertEqual(status,expect)
                return response

            meta=dict(v=1,size=len(raw),title="PRIVATE-RECORDING.wav",
                      start=datetime.now().astimezone().isoformat(timespec="seconds"))
            with patch("media_sync.shutil.disk_usage",return_value=SimpleNamespace(free=0)):
                call("open", 507, **meta)
            self.assertEqual(core.source_status("watch")["recording"]["windows"],dict(state="error",status=507))
            call("open",**meta)
            self.assertEqual(core.source_status("watch")["recording"]["windows"]["state"],"awaiting")
            first=raw[:BLOCK]
            call("chunk",offset=0,content=base64.b64encode(first).decode())
            core.media.allow(False)
            core.media.allow(True)
            self.assertEqual(call("open",**meta)["offset"],len(first))
            for offset in range(len(first),len(raw),BLOCK):
                call("chunk",offset=offset,content=base64.b64encode(raw[offset:offset+BLOCK]).decode())
            call("finish")  # Simulate response lost after commit.
            self.assertEqual(core.source_status("watch")["recording"]["windows"]["inserted"],1)
            self.assertEqual(call("open",**meta)["inserted"],0)
            self.assertEqual(core.source_status("watch")["recording"]["windows"]["duplicates"],1)
            self.assertEqual(core.media.read(digest),raw)
            self.assertEqual(list(core.media.root.glob("*.ltclip")),[core.media.clip(digest)])
            core.revoke("watch")
            call("open",401,**meta)
            self.assertFalse(core.source_receipts)


class DeviceWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_ui_and_report_hide_raw_values_and_stop_clears(self):
        store=Store(":memory:")
        self.addCleanup(store.db.close)
        page=SyncPage(SimpleNamespace(store=store, confirm=lambda *_: False),button,label,row,table,fill)
        self.addCleanup(page.close)
        self.addCleanup(page.clock_timer.stop)
        self.addCleanup(page.stop)
        page.resize(900,640)
        page.start("127.0.0.1",0,None)
        self.assertIsNotNone(page.listener)
        core=page.core
        auth=pair(core)
        self.assertEqual(core.dispatch("POST","/api/v1/sync/self-check",auth,
            summary(usage=dict(state="read_failed",queued=2,awaiting=1),steps=dict(state="not_authorized")))[0],200)
        data=dict(device="device",events=[event("usage")])
        self.assertEqual(core.dispatch("POST","/api/v1/sync/events",auth,data)[0],200)
        page.refresh()
        page.devices.selectRow(0)
        self.assertTrue(page.details.isEnabled())
        rows=page.source_rows("device")
        self.assertIn("已授权但读取失败",rows[0][1])
        self.assertIn("等待确认 1",rows[0][1])
        self.assertIn("已确认新增 1",rows[0][2])
        self.assertIn("未授权",rows[1][1])
        report=page.diagnostic_report()
        self.assertIn("复测清单",report)
        self.assertIn("已上报排队 2",report)
        self.assertIn("Windows 各设备末次结果 新增 1",report)
        self.assertIn("不能相减",report)
        for private in ("PRIVATE-NAME","PRIVATE-PACKAGE","PRIVATE-HEALTH-APP",auth,
                        "127.0.0.1",page.listener.endpoint.split("|")[-1],"8976"):
            self.assertNotIn(private,report)
        inspected=[]
        def stop():
            modal=page.status_dialog
            tv=modal.findChild(QTableWidget) if modal else None
            inspected.append(tv.item(0,2).text() if tv is not None and tv.rowCount() else "")
            page.stop()
        QTimer.singleShot(5,stop)
        page.show_device_history()
        self.assertTrue(inspected and "已确认新增 1" in inspected[0])
        self.assertIsNone(page.status_dialog)
        self.assertIsNone(page.listener)
        self.assertFalse(core.self_checks)
        self.assertFalse(core.source_receipts)
        store.set(sync_devices={})
        page.reset_after_restore()
        self.assertFalse(page.core.devices)
