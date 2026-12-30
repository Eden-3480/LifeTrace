"""v2.4 daily receipts: actual SyncCore, Qt device details and Java 17 TLS loopback."""
from datetime import date, datetime, timedelta, timezone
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
import daily_receipts as days
import hub
from main import button, fill, label, row, table
from sync_page import SyncPage
from sync_server import Handler, Listener, SyncCore
from vault import Vault

ROOT=Path(__file__).resolve().parent
DAY=date(2025,12,29)
ZONE=timezone(timedelta(hours=8))


class FixtureDate(date):
    @classmethod
    def today(cls):
        return DAY


def event(key,device="phone",app="Synthetic",*,offset=ZONE,metric=None,day=DAY):
    start=datetime.combine(day,datetime.min.time(),ZONE)+timedelta(hours=23,minutes=58)
    end=start+timedelta(minutes=5)
    if metric:
        kind,origin="health","health_connect"
        data=dict(metric=metric,origin="SyntheticSource",value=6500,unit=hub.METRICS[metric][1])
    else:
        kind,origin,data="phone","android_usage",dict(app=app)
    return dict(v=1,kind=kind,source=origin,device=device,id=key,
                start=start.astimezone(offset).isoformat(),end=end.astimezone(offset).isoformat(),data=data)


def request(items=(),*,source="usage",day=DAY,page=0,last=True,run=0,state="ready"):
    return dict(v=1,day=day.isoformat(),offset=480,source=source,run=f"{run:032x}",
                page=page,last=last,state=state,items=[days.fingerprint(x) for x in items])


def pair(core,key,watch=False):
    status,answer=core.dispatch("POST","/api/v1/devices/pair","",dict(
        device=key,name="Synthetic",code=core.issue(watch)))
    if status!=200:
        raise AssertionError(answer)
    return "Bearer "+answer["token"]


class DailyProtocol(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("sync_server.date",FixtureDate))
        self.enterContext(patch("daily_receipts.today",return_value=DAY))
        folder=self.enterContext(TemporaryDirectory())
        self.store=Vault(Path(folder))
        self.addCleanup(self.store.db.close)
        self.core=SyncCore(self.store)
        self.auth=pair(self.core,"phone")

    def send(self,events,key="phone",auth=None):
        status,answer=self.core.dispatch("POST","/api/v1/sync/events",auth or self.auth,
                                         dict(device=key,events=events))
        self.assertEqual(status,200,answer)
        return answer

    def check(self,body,code=200,auth=None):
        status,answer=self.core.dispatch("POST",days.ROUTE,auth or self.auth,body)
        self.assertEqual(status,code,answer)
        return answer

    def test_equal_totals_cross_midnight_offsets_conflict_and_ack_replay(self):
        a,b,c=(event(x) for x in "ABC")
        self.assertEqual(self.send([a,c])["inserted"],2)
        cipher,db=self.store.path.read_bytes(),self.store.db.serialize()
        history=list(self.core.device_history("phone"))
        equivalent=event("A",offset=timezone.utc)
        self.assertEqual(days.fingerprint(a),days.fingerprint(equivalent))
        self.assertEqual(self.check(request([equivalent,b])),
                         dict(ok=True,state="ready",states=["verified","missing"]))
        conflict=event("A",app="Changed")
        self.assertEqual(self.check(request([conflict,b],run=1))["states"],["conflict","missing"])
        self.assertEqual(db,self.store.db.serialize())
        self.assertEqual(cipher,self.store.path.read_bytes())
        self.assertEqual(history,self.core.device_history("phone"))
        self.assertEqual(self.send([b])["inserted"],1)
        self.assertEqual(self.send([b])["duplicates"],1)
        self.assertEqual(self.send([b])["inserted"],0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0],3)
        self.assertEqual(self.check(request([equivalent,b],run=2))["states"],["verified","verified"])
        self.check(request([b],day=DAY+timedelta(days=1),run=3),400)
        self.check(request([a],day=DAY-timedelta(days=7),run=4),400)

    def test_paging_interruption_retry_and_timeout_do_not_publish_partial_results(self):
        a,b,c=(event(x) for x in "ABC")
        self.send([a])
        stage=request([a,b],last=False)
        initial=self.check(stage)
        self.assertEqual(initial,dict(ok=True,state="partial",states=["verified","missing"]))
        self.assertIsNone(self.core.daily_status("phone")[0]["counts"])
        self.assertEqual(self.check(stage),initial)
        self.check(request([c],page=2),409)
        self.check(request([b],page=1),409)
        second=request([c],page=1)
        self.assertEqual(self.check(second),dict(ok=True,state="ready",states=["missing"]))
        self.assertEqual(self.check(second),dict(ok=True,state="ready",states=["missing"]))
        self.assertEqual(self.core.daily_status("phone")[0]["counts"],
                         dict(verified=1,missing=2,conflict=0,expired=0,unknown=0))
        self.check(request([c],run=1,last=False))
        with patch("daily_receipts.time.monotonic",return_value=time.monotonic()+days.RUN_AGE+1):
            self.check(request([a],run=1,page=1),409)
            self.assertIsNone(self.core.daily_status("phone")[0]["counts"])
        with patch("daily_receipts.time.monotonic",return_value=time.monotonic()+days.MAX_AGE+1):
            self.core.expire_checks()
            self.assertEqual(self.core.daily_status("phone"),())

    def test_health_unknown_no_counts_and_new_source_replaces_scope(self):
        a,steps=event("A"),event("Steps",metric="steps")
        self.send([a,steps])
        self.assertEqual(self.check(request([steps],source="steps"))["states"],["verified"])
        self.assertEqual(self.core.daily_status("phone")[0]["counts"]["verified"],1)
        before=self.store.db.serialize()
        denied=request(source="steps",run=1,state="unknown")
        self.assertEqual(self.check(denied),dict(ok=True,state="unknown",states=[]))
        self.assertIsNone(self.core.daily_status("phone")[0]["counts"])
        self.check(dict(denied,items=[days.fingerprint(steps)]),400)
        self.assertEqual(self.check(request([a],run=2))["states"],["verified"])
        self.assertEqual([x["source"] for x in self.core.daily_status("phone")],["usage"])
        self.assertEqual(self.store.db.serialize(),before)

    def test_other_and_repaired_phone_have_no_old_owner_or_global_oracle(self):
        a,b=event("A"),event("B")
        self.send([a])
        another=pair(self.core,"second")
        self.assertEqual(self.check(request([a,b]),auth=another)["states"],["unknown","unknown"])
        self.assertIsNone(self.core.daily_status("second")[0]["counts"])
        old=self.auth
        self.core.revoke("phone")
        self.check(request([a]),401,auth=old)
        self.assertEqual(self.core.daily_status("phone"),())
        self.auth=pair(self.core,"phone")
        self.assertEqual(self.check(request([a,b]))["states"],["unknown","unknown"])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0],1)
        self.send([b])
        unknown=event("Unknown")
        # An evidenced new scope does not reveal whether either unowned ID
        # exists globally or ever belonged to a revoked pairing.
        self.assertEqual(self.check(request([a,unknown,b],run=1))["states"],
                         ["missing","missing","verified"])
        self.assertEqual(self.check(request([a,unknown,b],run=1),auth=another)["states"],
                         ["unknown","unknown","unknown"])

    def test_retention_watch_and_bad_wire(self):
        self.store.set(days=1)
        old=DAY-timedelta(days=1)
        self.assertEqual(self.check(request([event("past",day=old)],day=old))["states"],["expired"])
        self.assertEqual(self.core.daily_status("phone")[0]["counts"]["expired"],1)
        watch=pair(self.core,"watch",True)
        self.check(request(),403,auth=watch)
        self.assertEqual(self.core.daily_status("watch"),())
        for changed in (dict(offset=841),dict(page=True),dict(last=1),dict(items=[["a","b"]]),
                        dict(source="recording"),dict(v=True),dict(raw="disallowed"),
                        dict(items=[days.fingerprint(event(str(i))) for i in range(days.PAGE+1)])):
            with self.subTest(changed=list(changed.keys())):
                self.check(dict(request(),**changed),400)
        self.core.clear_diagnostics()
        self.assertEqual(self.core.daily_status("phone"),())

    def test_sleep_uses_wake_day_not_start_day(self):
        startday=DAY-timedelta(days=1)
        a,b=(event(x,metric="sleep",day=startday) for x in "AB")
        for e in (a,b):
            e["data"]["value"]=5
        self.send([a])
        self.assertEqual(self.check(request([a,b],source="sleep"))["states"],["verified","missing"])
        self.assertEqual(self.check(request([a,b],source="sleep",day=startday,run=1))["states"],
                         ["unknown","unknown"])

    def test_actual_java_https_pages_fingerprint_and_lost_ack_plus_legacy(self):
        if not shutil.which("javac") or not shutil.which("java"):
            self.skipTest("JDK unavailable")
        java=ROOT/"android-bridge"/"src"/"main"/"java"/"local"/"lifetrace"
        probe=ROOT/"android-bridge"/"checks"/"DailyProbe.java"
        self.send([event("甲/one",app="甲应用/实验"),event("丙/three",app="丙应用/实验")])
        with TemporaryDirectory() as dest:
            subprocess.run(["javac","-encoding","UTF-8","--release","17","-d",dest,
                            str(java/"Transport.java"),str(java/"DailyReceipt.java"),str(probe)],
                           check=True,timeout=35,capture_output=True)
            for legacy in (False,True):
                with self.subTest(legacy=legacy):
                    posts,decoded,lost=[],[],[]
                    oldroute=self.core.route
                    def route(method,path,auth,body):
                        result=oldroute(method,path,auth,body)
                        if path.endswith("/status") and legacy:
                            result[1].pop("day_check",None)
                        if path==days.ROUTE:
                            posts.append((body["page"],body["last"],len(body["items"])))
                        if path.endswith("/sync/events"):
                            decoded.append([r["id"] for r in body["events"]])
                        return result
                    old_post=Handler.do_POST
                    def short_ack(handler):
                        if handler.path.endswith("/sync/events") and not lost:
                            code,data=handler.request_json()
                            raw=hub.dump(data).encode()
                            lost.append(data)
                            handler.send_response(code)
                            handler.send_header("Content-Type","application/json")
                            handler.send_header("Content-Length",str(len(raw)))
                            handler.end_headers()
                            handler.wfile.write(raw[:3])
                            handler.close_connection=True
                        else:
                            old_post(handler)
                    self.core.route=route
                    listener=Listener(self.core,"127.0.0.1",0,None)
                    try:
                        with patch.object(Handler,"do_POST",short_ack), subprocess.Popen(
                                ["java","-cp",dest,"local.lifetrace.DailyProbe",DAY.isoformat(),
                                 str(legacy).lower(),"phone"],stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as child:
                            child.stdin.write(listener.endpoint+"\n"+self.auth[7:]+"\n")
                            child.stdin.close()
                            stop=time.monotonic()+25
                            while child.poll() is None and time.monotonic()<stop:
                                listener.pump()
                                time.sleep(.01)
                            if child.poll() is None:
                                child.kill()
                                self.fail("JVM HTTPS daily probe timed out")
                            self.assertEqual(child.returncode,0,child.stderr.read())
                        if legacy:
                            self.assertEqual(posts,[])
                            self.assertEqual(decoded,[])
                        else:
                            self.assertEqual(posts,[(0,False,100),(0,True,2),(0,True,2)])
                            self.assertEqual(decoded,[["乙/two"],["乙/two"]])
                            self.assertEqual(lost,[dict(ok=True,inserted=1,duplicates=0,expired=0)])
                            self.assertEqual(self.core.daily_status("phone")[0]["counts"]["verified"],2)
                    finally:
                        listener.close()
                        self.core.route=oldroute
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0],3)


class DesktopWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_real_dates_button_displays_only_scope_and_stop_clears(self):
        with TemporaryDirectory() as folder, patch("sync_server.date",FixtureDate), \
                patch("daily_receipts.today",return_value=DAY):
            store=Vault(Path(folder))
            page=SyncPage(SimpleNamespace(store=store,confirm=lambda *_:False),button,label,row,table,fill)
            try:
                page.resize(900,640)
                page.start("127.0.0.1",0,None)
                core=page.core
                auth=pair(core,"phone")
                a,b,c=(event(x,app="PRIVATE-APP") for x in "ABC")
                core.dispatch("POST","/api/v1/sync/events",auth,dict(device="phone",events=[a,c]))
                self.assertEqual(core.dispatch("POST",days.ROUTE,auth,request([a,b]))[0],200)
                page.refresh()
                page.devices.selectRow(0)
                seen=[]
                def inspect():
                    try:
                        tv=page.daily_dialog.findChild(QTableWidget)
                        seen.append(tuple(tv.item(0,i).text() for i in range(4)))
                    finally:
                        page.stop()
                QTimer.singleShot(10,inspect)
                page.day_details.click()
                self.assertIn("2025-12-29 UTC+08:00",seen[0][0])
                self.assertIn("已核验 1",seen[0][2])
                self.assertIn("可补传 1",seen[0][2])
                self.assertNotIn("PRIVATE-APP"," ".join(seen[0]))
                self.assertNotIn("PRIVATE-APP",page.diagnostic_report())
                self.assertEqual(core.daily_status("phone"),())
                self.assertIsNone(page.daily_dialog)
            finally:
                page.stop()
                page.clock_timer.stop()
                page.close()
                store.db.close()
