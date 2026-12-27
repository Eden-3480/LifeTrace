import base64
from datetime import datetime, timedelta
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

import hub
from media_sync import BLOCK, MAX_SIZE
from sync_server import SyncCore
from vault import Vault


def synthetic(frames=220000):
    buf=io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1,2,8000,0,"NONE",""))
        wav.writeframes(b"\x01\x02"*frames)
    return buf.getvalue()


class RecordingTransfer(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Vault(self.root)
        self.addCleanup(lambda:self.store.db.close())
        self.core=SyncCore(self.store)
        self.core.media.allow(True)
        self.auth=self.pair("test")
        self.stamp=datetime.now().astimezone().replace(microsecond=0)
        self.prepare(synthetic())

    def prepare(self, raw, title="Test.wav"):
        self.raw=raw
        self.sha=hashlib.sha256(raw).hexdigest()
        self.info=dict(v=1, size=len(raw), title=title, start=self.stamp.isoformat())

    def pair(self, name, watch=False):
        code=self.core.issue(watch)
        status,r=self.core.dispatch("POST","/api/v1/devices/pair","",dict(code=code,device=name,name=name))
        self.assertEqual(status,200)
        return "Bearer "+r["token"]

    def call(self, op, expected=200, auth=None, **values):
        body=dict(sha256=self.sha, **values)
        code,r=self.core.dispatch("POST","/api/v1/media/"+op,auth or self.auth,body)
        self.assertEqual(code,expected, r.get("error","unexpected response"))
        return r

    def chunk(self,pos,expected=200,auth=None):
        return self.call("chunk",expected,auth,offset=pos,
                         content=base64.b64encode(self.raw[pos:pos+BLOCK]).decode())

    def send(self, expected=200):
        r=self.call("open",**self.info)
        if r["done"]:
            return r
        for pos in range(r["offset"],len(self.raw),BLOCK):
            self.chunk(pos)
        return self.call("finish",expected)

    def test_restart_duplicate_and_retention(self):
        self.assertEqual(self.call("open",**self.info)["offset"],0)
        self.chunk(0)
        self.chunk(0,409)
        self.call("finish",409)
        self.assertNotIn(b"RIFF",self.core.media.parts()[0].read_bytes()[:20])
        self.store.db.close()
        self.store=Vault(self.root)
        self.core=SyncCore(self.store)
        self.call("open",403,**self.info)
        self.core.media.allow(True)
        self.assertEqual(self.call("open",**self.info)["offset"],BLOCK)
        self.assertEqual(self.send()["inserted"],1)
        self.assertEqual(self.send()["inserted"],0)
        self.assertEqual(self.core.media.read(self.sha),self.raw)
        self.assertEqual(len(list(self.core.media.root.glob("*.ltclip"))),1)
        self.assertFalse(self.core.media.parts())
        self.assertFalse(self.core.media.unused())
        self.store.prune(self.stamp.date()+timedelta(days=40),30)
        self.assertEqual(len(self.core.media.unused()),1)
        self.assertFalse(self.store.db.execute("SELECT * FROM media_links").fetchall())

    def test_reconnect_rejects_corrupt_partial_and_changed_timestamp(self):
        self.call("open",**self.info)
        self.chunk(0)
        part=self.core.media.parts()[0]
        part.write_bytes(b"synthetic damaged ciphertext")
        self.store.db.close()
        self.store=Vault(self.root)
        self.core=SyncCore(self.store)
        self.core.media.allow(True)
        self.assertEqual(self.call("open",**self.info)["offset"],0)
        self.assertFalse(self.core.media.parts())
        self.assertEqual(self.send()["inserted"],1)
        changed=dict(self.info,start=(self.stamp-timedelta(seconds=7)).isoformat())
        self.call("open",409,**changed)
        self.assertEqual(self.send()["inserted"],0)
        self.assertEqual(self.core.media.read(self.sha),self.raw)

    def test_partial_disk_failure_preserves_confirmed_offset(self):
        self.call("open",**self.info)
        self.chunk(0)
        with patch("media_sync.atomic_write",side_effect=OSError("synthetic disk failure")):
            self.chunk(BLOCK,503)
        self.assertEqual(self.call("open",**self.info)["offset"],BLOCK)
        self.assertEqual(self.send()["inserted"],1)

    def test_ownership_cancel_and_revoke(self):
        self.call("open",**self.info)
        self.chunk(0)
        b=self.pair("second",True)
        self.chunk(BLOCK,409,b)
        self.assertEqual(self.call("open",auth=b,**self.info)["offset"],0)
        self.chunk(0,auth=b)
        self.call("cancel",auth=b)
        self.assertEqual(len(self.core.media.parts()),1)
        self.core.revoke("test")
        self.assertFalse(self.core.media.parts())
        self.chunk(BLOCK,401)
        self.assertEqual(self.core.dispatch("GET","/api/v1/timeline",b,{})[0],403)
        self.assertEqual(self.core.dispatch("POST","/api/v1/sync/events",b,{})[0],403)
        self.assertFalse(self.store.db.execute("SELECT * FROM hub_events").fetchall())

    def test_authenticated_diagnostics_are_read_only(self):
        watch = self.pair("w", watch=True)
        for enabled in (False, True):
            self.core.media.allow(enabled)
            for token, device in [(watch, "w"), (self.auth, "test")]:
                before = self.store.db.total_changes
                code, data = self.core.dispatch("GET","/api/v1/sync/status",token,{})
                self.assertEqual(code, 200)
                self.assertEqual(data["device"], device)
                self.assertIs(data["media_enabled"], enabled)
                self.assertEqual(data["retention_days"], 30)
                self.assertLess(abs(datetime.now().timestamp()-data["server_time"]), 10)
                self.assertEqual(data["last"], "")
                self.assertEqual(self.store.db.total_changes,before)
                self.assertNotIn("owner", data)
                self.assertNotIn("digest", data)
        self.core.revoke("w")
        self.assertEqual(self.core.dispatch("GET","/api/v1/sync/status",watch,{})[0],401)

    def test_watch_limit(self):
        self.assertEqual(len(self.core.issue(True)),10)
        for _ in range(5):
            self.assertEqual(self.core.pair(dict(code="x"))[0],401)
        self.assertFalse(self.core.code)

    def test_repair_corrupt_local_copy(self):
        self.send()
        self.core.media.clip(self.sha).write_bytes(b"truncated")
        self.assertTrue(self.send()["done"])
        self.assertEqual(self.core.media.read(self.sha),self.raw)

    def test_archive_has_metadata_only(self):
        from archive_page import backup
        from activity import Store
        self.send()
        other=Store(":memory:")
        self.addCleanup(other.db.close)
        key="synthetic-recordings-2026"
        backup(self.store,self.root,key)
        backup(other,self.root,key,restore=True)
        self.assertEqual(other.db.execute("SELECT count(*) FROM hub_events").fetchone()[0],1)
        self.assertFalse(other.db.execute("SELECT * FROM media_links").fetchall())

    def test_validation_and_corruption(self):
        for code, values in [(400,dict(v=2)),(413,dict(size=MAX_SIZE+1)),(415,dict(title="../x.wav")),
                             (415,dict(title="x.exe")),(400,dict(path="x.wav")),
                             (400,dict(start=(self.stamp-timedelta(days=90)).isoformat()))]:
            self.call("open",code,**dict(self.info,**values))
        with patch("media_sync.shutil.disk_usage",return_value=shutil._ntuple_diskusage(1,1,0)):
            self.call("open",507,**self.info)
        self.call("open",**self.info)
        self.call("chunk",400,offset=0,content="not-base64")
        self.call("chunk",400,offset=0,content="YQ==")
        self.raw=self.raw[:-1]+b"X"
        self.send(422)
        self.prepare(synthetic()[:-40])
        self.send(422)
        self.assertFalse(list(self.core.media.root.iterdir()))
        self.assertFalse(self.store.db.execute("SELECT * FROM hub_events").fetchall())

    def test_existing_transcript_and_conflict(self):
        event=dict(kind="audio",v=1,device="test",id=self.sha,source="watch_audio",
                   start=self.info["start"],end=(self.stamp+timedelta(seconds=27.5)).isoformat(),
                   data=dict(duration_ms=27500,title="previous",transcript="synthetic note",path=""))
        row=hub.validate(event)
        hub.commit(self.store.db,[row])
        original_start=self.info["start"]
        self.info["start"]=(self.stamp-timedelta(seconds=5)).isoformat()
        self.send(409)
        self.assertFalse(self.core.media.link(row[0]))
        self.info["start"]=original_start
        self.assertEqual(self.send()["inserted"],0)
        self.assertEqual(self.core.media.link(row[0])[0],self.sha)
        self.assertEqual(self.store.db.execute("SELECT payload FROM hub_events").fetchone()[0],row[-1])
        self.assertEqual(self.core.dispatch("GET","/api/v1/timeline",self.auth,{})[1]["events"],[])

    @unittest.skipUnless(shutil.which("ffmpeg"),"optional ffmpeg for M4A generation")
    def test_synthetic_watch_m4a(self):
        path=self.root/"sample.m4a"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","sine=frequency=440:duration=2",
                        "-c:a","aac",str(path)],check=True,timeout=20)
        self.prepare(path.read_bytes(),path.name)
        self.assertTrue(self.send()["done"])
        record=json.loads(self.store.db.execute("SELECT payload FROM hub_events").fetchone()[0])
        self.assertAlmostEqual(record["data"]["duration_ms"],2000,delta=150)
        self.assertEqual(self.core.media.read(self.sha),path.read_bytes())

    @unittest.skipUnless(shutil.which("ffmpeg"),"optional ffmpeg for M4A generation")
    def test_tail_indexed_m4a_decoder(self):
        import sys
        import recording_review
        if subprocess.run([sys.executable,"-I","-c","import av"],stderr=subprocess.DEVNULL).returncode:
            self.skipTest("external PyAV unavailable")
        path=self.root/"long.m4a"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","sine=frequency=440:duration=18",
                        "-c:a","aac","-b:a","64k",str(path)],check=True,timeout=20)
        raw=path.read_bytes()
        self.assertGreater(raw.index(b"moov"),raw.index(b"mdat"))
        result=subprocess.run([sys.executable,"-I","-c",recording_review.DECODER+"\nprint(len(samples))"],
                              input=raw,capture_output=True,timeout=30,check=True)
        self.assertAlmostEqual(int(result.stdout)/32000,18,delta=.15)
