import json
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from activity import Store
import hub
from sync_server import Listener, SyncCore, identity
from vault import Vault


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.core = SyncCore(self.store)
        self.event = dict(hub.demo(date.today())[1], device="a")

    def call(self, path, body=None, auth="", status=200):
        code, obj = self.core.dispatch("GET" if body is None else "POST", "/api/v1/"+path, auth, body or {})
        self.assertEqual(code, status, obj.get("error", "unexpected response"))
        return obj

    def pair(self, device="a"):
        data = dict(name="Synthetic", device=device, code=self.core.issue())
        token = self.call("devices/pair", data)["token"]
        self.call("devices/pair", data, status=401)
        self.assertNotIn(token, json.dumps(self.store.get("sync_devices", {})))
        return "Bearer "+token

    def test_pair_expiry_limit_and_revoke(self):
        data = dict(name="test", device="a", code=self.core.issue())
        self.core.deadline = time.monotonic()-1
        self.call("devices/pair", data, status=401)
        auth = self.pair()
        data["code"] = self.core.issue()
        self.call("devices/pair", data, status=409)
        self.call("sync/status", auth=auth[:-1], status=401)
        self.call("devices/unpair", {}, auth)
        self.call("sync/status", auth=auth, status=401)

    def test_validation_retention_and_atomicity(self):
        auth = self.pair()
        event = self.event
        other = dict(event, device="b")
        bad = dict(event, id="new", data={})
        for events in ([], [other], [event, bad], [event]*201, [dict(event, kind="bill")]):
            self.call("sync/events", {"device":"a", "events":events}, auth, 400)
        self.call("sync/usage", dict(device="a", events=[event]), auth, 400)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0], 0)
        old = dict(hub.demo(date.today()-timedelta(days=40))[1], device="a")
        response = self.call("sync/health", dict(device="a", events=[old,event,event]), auth)
        self.assertEqual(response, dict(ok=True, inserted=1, duplicates=1, expired=1))
        conflict = dict(event, data=dict(event["data"], value=2))
        self.call("sync/events", dict(device="a", events=[dict(event,id="x"),conflict]), auth, 409)
        self.assertEqual(self.call("timeline", auth=auth)["events"], [event])
        self.assertEqual(self.call("sync/status", auth=auth)["inserted"], 1)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM sync_receipts").fetchone()[0], 1)
        self.store.delete()
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM sync_receipts").fetchone()[0], 0)

    def test_scope_and_audio(self):
        auth = self.pair()
        other = self.pair("b")
        clip = dict(hub.demo(date.today())[6], device="a")
        unsafe = dict(clip, data=dict(clip["data"], path="private.wav"))
        self.call("sync/audio", dict(device="a", events=[unsafe]), auth, 400)
        self.call("sync/audio", dict(device="a", events=[clip]), auth)
        self.assertEqual(self.call("timeline", auth=other)["events"], [])
        self.assertEqual(self.call("timeline", auth=auth)["events"], [clip])
        self.core.revoke("a")
        self.assertEqual(self.call("timeline", auth=self.pair())["events"], [])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0], 1)

    def test_authenticated_delivery_feedback(self):
        auth = self.pair()
        self.pair("b")
        data = dict(device="a",events=[self.event])
        self.call("sync/events",data,auth[:-1],401)
        self.assertFalse(self.core.feedback)
        self.call("sync/events",{},auth,400)
        self.assertIn("数据",self.core.advice("a"))
        self.assertFalse(self.core.advice("b"))
        self.call("sync/status",auth=auth)
        self.assertTrue(self.core.advice("a"))
        self.call("media/open",{},auth,403)
        self.assertIn("接收",self.core.advice("a"))
        self.call("sync/events",data,auth)
        self.assertNotIn("数据",self.core.advice("a"))
        self.assertIn("录音",self.core.advice("a"))
        self.core.revoke("a")
        self.assertFalse(self.core.feedback)

    def test_lost_ack(self):
        auth = self.pair()
        data = dict(device="a", events=[self.event])
        with patch.object(self.store, "flush", side_effect=OSError()):
            self.call("sync/events", data, auth, 503)
        self.assertEqual(self.call("sync/status",auth=auth)["last"], "")
        self.assertEqual(self.call("sync/events", data, auth)["duplicates"], 1)
        self.assertTrue(self.call("sync/status",auth=auth)["last"])
        self.assertFalse(self.core.feedback)

    def test_vault_restart(self):
        with tempfile.TemporaryDirectory() as d:
            store = Vault(Path(d))
            pin = identity(store)[1]
            core = SyncCore(store)
            _, obj = core.dispatch("POST","/api/v1/devices/pair","",dict(device="test",name="test",code=core.issue()))
            store.db.close()
            store = Vault(Path(d))
            self.assertEqual(pin, identity(store)[1])
            core = SyncCore(store)
            self.assertEqual(core.dispatch("GET","/api/v1/sync/status","Bearer "+obj["token"],{})[0], 200)
            core.revoke("test")
            store.db.close()
            store = Vault(Path(d))
            self.assertFalse(SyncCore(store).devices)
            store.db.close()

    def test_upgrade_preserves_unowned_rows(self):
        with tempfile.TemporaryDirectory() as d:
            store = Vault(Path(d))
            hub.commit(store.db, [hub.validate(self.event)])
            store.db.executescript("DROP TRIGGER sync_cleanup; DROP TABLE sync_receipts;")
            store.flush()
            store.db.close()
            store = Vault(Path(d))
            try:
                self.assertEqual(store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0], 1)
                self.assertFalse(store.db.execute("SELECT * FROM sync_receipts").fetchall())
            finally:
                store.db.close()

    def listen(self):
        listener = Listener(self.core, "127.0.0.1", 0, 0)
        self.addCleanup(listener.close)
        return listener

    def test_discovery_and_http_limits(self):
        with self.assertRaises(ValueError):
            Listener(self.core, "0.0.0.0")
        listener = self.listen()
        code = self.core.issue()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(3)
            udp.sendto(b"LIFETRACE_DISCOVER_12", listener.udp.getsockname())
            result = udp.recv(256).decode()
            self.assertEqual(result, listener.endpoint)
            self.assertNotIn(code, result)
        ctx = ssl.create_default_context(cadata=self.store.get("sync_tls", {})["cert"])
        with socket.create_connection(listener.server.server_address, timeout=3) as sock:
            with ctx.wrap_socket(sock, server_hostname="LifeTrace") as tls:
                tls.sendall(b"POST /api/v1/sync/events HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: 1048577\r\n\r\n")
                self.assertIn(b" 413 ", tls.recv(1024))

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "JDK 17 required")
    def test_android_transport(self):
        base = Path(__file__).resolve().parent/"android-bridge"
        with tempfile.TemporaryDirectory() as output:
            from test_media import synthetic
            wav = Path(output)/"probe.wav"
            wav.write_bytes(synthetic())
            subprocess.run(["javac","-encoding","UTF-8","--release","17","-d",output,
                            "src/main/java/local/lifetrace/MediaUpload.java",
                            "src/main/java/local/lifetrace/Transport.java","checks/SyncProbe.java"],
                           cwd=base, check=True, timeout=45)
            self.core.media.root=Path(output)/"recordings"
            self.core.media.allow(True)
            listener = self.listen()
            with subprocess.Popen(["java","-cp",output,"local.lifetrace.SyncProbe","--media",str(wav)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
                proc.stdin.write(listener.endpoint+"|"+self.core.issue()+"\n")
                proc.stdin.close()
                deadline = time.monotonic()+35
                while proc.poll() is None and time.monotonic()<deadline:
                    listener.pump()
                    time.sleep(.01)
                if proc.poll() is None:
                    proc.kill()
                    self.fail("Java probe timed out")
                result = proc.stdout.read()
                self.assertEqual(proc.returncode, 0, result)
                self.assertIn("revoked 401", result)
                self.assertIn("media resumed and deduplicated",result)
            self.assertFalse(self.core.devices)
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0], 3)
            digest=self.store.db.execute("SELECT digest FROM media_links").fetchone()[0]
            self.assertEqual(self.core.media.read(digest),wav.read_bytes())
