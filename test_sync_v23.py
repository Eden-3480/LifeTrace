"""v2.3 read-only per-recording receipts, actual UI and JVM transport on synthetic data."""
import base64
from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPushButton, QTableWidget
from main import button, fill, label, row, table
from media_sync import BLOCK
from sync_page import SyncPage
from sync_server import Listener, SyncCore
from test_media import synthetic
from vault import Vault

ROOT = Path(__file__).resolve().parent

class Receipts(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store=Vault(Path(folder.name))
        self.addCleanup(self.store.db.close)
        self.core=SyncCore(self.store)
        self.core.media.allow(True)
        self.auth=self.pair("watch",True)
        self.stamp=datetime.now().astimezone().replace(microsecond=0)

    def pair(self, key, watch=False):
        status,answer=self.core.dispatch("POST","/api/v1/devices/pair","",dict(
            device=key,name="Synthetic",code=self.core.issue(watch)))
        self.assertEqual(status,200)
        return "Bearer "+answer["token"]

    def manifest(self, raw, title="Private-clip.wav"):
        return dict(v=1,sha256=hashlib.sha256(raw).hexdigest(),size=len(raw),title=title,start=self.stamp.isoformat())

    def call(self, name, body, expected=200, auth=None):
        status,answer=self.core.dispatch("POST","/api/v1/media/"+name,auth or self.auth,body)
        self.assertEqual(expected,status,answer)
        return answer

    def query(self, manifest, **kw):
        return self.call("receipt",dict(manifest,awaiting=True),**kw)

    def chunk(self, m, raw, pos):
        return self.call("chunk",dict(sha256=m["sha256"],offset=pos,
            content=base64.b64encode(raw[pos:pos+BLOCK]).decode()))

    def send(self,m,raw):
        answer=self.call("open",m)
        if answer["done"]:
            return answer
        for pos in range(answer["offset"],len(raw),BLOCK):
            self.chunk(m,raw,pos)
        return self.call("finish",dict(sha256=m["sha256"]))

    def test_three_clips_interruption_lost_ack_and_conflict(self):
        a,b,c=(synthetic(n) for n in (220000,220010,220020))
        ma,mb,mc=(self.manifest(x,f"Private-{i}.wav") for i,x in enumerate((a,b,c)))
        self.assertEqual(self.query(ma),dict(ok=True,state="missing",offset=0))
        self.call("open",ma); self.chunk(ma,a,0)
        parts={p:p.read_bytes() for p in self.core.media.parts()}
        # Stop/reopen receiver, no transfer session kept; partial lookup must not mutate fragments.
        self.core.media.allow(False); self.core.media.allow(True)
        self.assertEqual(self.query(ma),dict(ok=True,state="partial",offset=BLOCK))
        self.assertFalse(self.core.media.sessions)
        self.assertEqual(parts,{p:p.read_bytes() for p in self.core.media.parts()})
        self.assertEqual(self.send(ma,a)["inserted"],1)
        self.assertEqual(self.send(mb,b)["inserted"],1)  # drop final reply on simulated device
        before=self.store.path.read_bytes(); snapshot=self.store.db.serialize()
        self.assertEqual(self.query(mb),dict(ok=True,state="received",offset=len(b)))
        self.assertEqual(before,self.store.path.read_bytes())
        self.assertEqual(snapshot,self.store.db.serialize())
        self.assertEqual(self.send(mb,b)["inserted"],0)
        # Existing identifier intentionally submitted with different bytes, digest check catches conflict.
        self.call("open",mc)
        forged=(bytes([c[0]^1])+c[1:])
        for pos in range(0,len(forged),BLOCK): self.chunk(mc,forged,pos)
        self.assertEqual(self.query(mc)["state"],"conflict")
        self.assertEqual(self.call("finish",dict(sha256=mc["sha256"]),422)["error"],"corrupt_audio")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM media_links").fetchone()[0],2)
        self.assertEqual(set(p.stem for p in self.core.media.root.glob("*.ltclip")),{ma["sha256"],mb["sha256"]})
        self.assertEqual(self.core.media.read(ma["sha256"]),a)
        self.assertEqual(self.core.media.read(mb["sha256"]),b)

    def test_scope_expiry_revoke_and_privacy(self):
        raw=synthetic(100); m=self.manifest(raw)
        self.send(m,raw)
        other=self.pair("phone")
        self.assertEqual(self.query(m,auth=other)["state"],"missing")
        self.assertEqual(self.query(dict(m,size=m["size"]+1))["state"],"conflict")
        self.assertEqual(self.query(dict(m,start=(self.stamp-timedelta(seconds=4)).isoformat()))["state"],"conflict")
        self.assertEqual(self.query(m)["state"],"received")
        before=self.core.devices["watch"]["last_media"]
        claims=self.core.source_status("watch")["recording"]["windows"]
        with patch("sync_server.time.monotonic",return_value=100): self.query(m)
        with patch("sync_server.time.monotonic",return_value=699): self.assertEqual(len(self.core.recording_status("watch")),1)
        with patch("sync_server.time.monotonic",return_value=700): self.assertFalse(self.core.recording_status("watch"))
        self.assertFalse(self.core.recording_checks.get("watch"))
        self.assertEqual(self.core.devices["watch"]["last_media"],before)
        self.assertEqual(self.core.source_status("watch")["recording"]["windows"],claims)
        self.core.revoke("watch")
        self.query(m,expected=401)
        self.auth=self.pair("watch",True)
        # Re-use device ID cannot read old ownership nor identify the global dedup file.
        self.assertEqual(self.query(m)["state"],"missing")
        self.core.clear_diagnostics()
        self.assertFalse(self.core.recording_status("watch"))

    def test_invalid_unverified_and_corruption(self):
        raw=synthetic(100); m=self.manifest(raw)
        for fields in ({"awaiting":1},{"v":True},{"device":"other"},{"title":"a/b.wav"}):
            result=self.core.dispatch("POST","/api/v1/media/receipt",self.auth,dict(dict(m,awaiting=True),**fields))
            self.assertIn(result[0],(400,415))
        self.send(m,raw)
        with patch.object(self.store,"checkpoint",-42): self.assertEqual(self.query(m)["state"],"unknown")
        self.core.media.clip(m["sha256"]).write_bytes(b"synthetic-damage")
        self.assertEqual(self.query(m)["state"],"unknown")
        self.core.media.allow(False)
        self.query(m,expected=403)
        self.assertFalse(self.core.recording_status("watch"))
        self.core.media.allow(True)
        self.assertFalse(self.core.recording_status("watch"))

    def test_bounded_volatile_checks_and_unreadable_partial(self):
        raw=synthetic();m=self.manifest(raw)
        self.call("open",m);self.chunk(m,raw,0)
        part=self.core.media.parts()[0];part.write_bytes(b"bad synthetic bytes")
        before=part.read_bytes()
        self.assertEqual(self.query(m)["state"],"unknown")
        self.assertEqual(part.read_bytes(),before)
        for i in range(25):
            self.query(dict(m,sha256=f"{i:064x}",title=f"Synthetic-{i}.wav"))
        rows=self.core.recording_status("watch")
        self.assertEqual(len(rows),20)
        self.assertEqual(rows[0]["title"],"Synthetic-5.wav")
        self.assertEqual(rows[-1]["title"],"Synthetic-24.wav")
        self.core.revoke("watch")
        self.assertFalse(self.core.recording_checks)

    def test_actual_jvm_new_and_legacy(self):
        android=ROOT/"android-bridge"; src=android/"src/main/java/local/lifetrace"
        with TemporaryDirectory() as folder:
            subprocess.run(["javac","-encoding","UTF-8","--release","17","-d",folder,
                src/"Transport.java",src/"MediaUpload.java",android/"checks/ReceiptProbe.java"],check=True,timeout=45)
            audio=Path(folder)/"synthetic.wav";audio.write_bytes(synthetic(100))
            for legacy in (False,True):
                self.core.media.allow(True)
                original=self.core.route
                posts=[]
                def legacy_route(method,path,auth,body):
                    if path.endswith("/receipt"):
                        posts.append(body)
                        return 404,dict(ok=False)
                    code,data=original(method,path,auth,body)
                    if path.endswith("/status"): data.pop("media_receipt",None)
                    return code,data
                if legacy: self.core.route=legacy_route
                listener=Listener(self.core,"127.0.0.1",0,None)
                try:
                    with subprocess.Popen(["java","-cp",folder,"local.lifetrace.ReceiptProbe",str(legacy).lower(),self.stamp.isoformat(),str(audio)],
                            stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as child:
                        child.stdin.write(listener.endpoint+"|"+self.core.issue(watch=True)+"\n"); child.stdin.close()
                        stop=time.monotonic()+20
                        while child.poll() is None and time.monotonic()<stop:
                            listener.pump();time.sleep(.01)
                        if child.poll() is None: child.kill(); self.fail("Java receipt probe timeout")
                        self.assertEqual(child.returncode,0,child.stdout.read())
                    self.assertFalse(posts)
                    self.assertTrue(self.core.devices["java-"+str(legacy).lower()]["last"])
                    checks=self.core.recording_status("java-"+str(legacy).lower())
                    self.assertEqual(len(checks),0 if legacy else 2)
                    if not legacy: self.assertEqual(checks[-1]["state"],"received")
                finally:
                    listener.close(); self.core.route=original

class WindowsWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])

    def test_real_details_button_and_stop_clears(self):
        with TemporaryDirectory() as folder:
            store=Vault(Path(folder))
            page=SyncPage(SimpleNamespace(store=store,confirm=lambda *_: False),button,label,row,table,fill)
            try:
                page.resize(900,640); page.start("127.0.0.1",0,None); page.audio.setChecked(True)
                core=page.core
                status,pair=core.dispatch("POST","/api/v1/devices/pair","",dict(device="watch",name="Private",code=core.issue(True)))
                self.assertEqual(status,200)
                title="PRIVATE-CLIP.wav"
                data=dict(v=1,size=10,sha256="a"*64,title=title,start=datetime.now().astimezone().isoformat(),awaiting=True)
                self.assertEqual(core.dispatch("POST","/api/v1/media/receipt","Bearer "+pair["token"],data)[0],200)
                page.refresh();page.devices.selectRow(0)
                seen=[]
                def inspect():
                    try:
                        tv=page.receipt_dialog.findChild(QTableWidget)
                        seen.append(tuple(tv.item(0,i).text() for i in range(4)))
                    finally: page.stop()
                def open_receipts():
                    btn=next(x for x in page.status_dialog.findChildren(QPushButton) if x.text()=="逐条录音收件")
                    QTimer.singleShot(5,inspect);btn.click()
                QTimer.singleShot(5,open_receipts);page.show_device_history()
                self.assertIn(title,seen[0][0]);self.assertIn("a"*12,seen[0][0])
                self.assertIn("缺少分片",seen[0][1]); self.assertIn("待确认",seen[0][2]); self.assertNotIn(title,page.diagnostic_report())
                self.assertFalse(core.recording_checks);self.assertIsNone(page.receipt_dialog)
            finally:
                page.stop();page.clock_timer.stop();page.close();store.db.close()
