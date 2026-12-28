import json
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from activity import Store
import hub
from sync_server import Handler, Listener, SyncCore, identity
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

    def test_mobile_timezone_replay_preserves_first_representation(self):
        from datetime import datetime,timezone
        auth=self.pair()
        start=datetime.combine(date.today(),datetime.min.time(),tzinfo=timezone.utc)+timedelta(hours=12)
        for kind, source, content in (
                ("health","health_connect",dict(metric="steps",origin="synthetic",value=12,unit="count")),
                ("phone","android_usage",dict(app="demo.local"))):
            event=dict(v=1,kind=kind,source=source,id="stable-id",device="a",
                start=start.isoformat(),end=(start+timedelta(minutes=3)).isoformat(),data=content)
            shifted=dict(event, start=start.astimezone(timezone(timedelta(hours=8))).isoformat(),
                end=(start+timedelta(minutes=3)).astimezone(timezone(timedelta(hours=8))).isoformat())
            body=dict(device="a",events=[event,shifted])
            self.assertEqual(self.call("sync/events",body,auth),
                dict(ok=True,inserted=1,duplicates=1,expired=0))
            self.assertEqual(self.call("sync/events",dict(device="a",events=[shifted]),auth)["duplicates"],1)
            uid=hub.validate(event)[0]
            self.assertEqual(json.loads(self.store.db.execute("SELECT payload FROM hub_events WHERE uid=?",(uid,)).fetchone()[0]),event)
            changed=dict(shifted,end=(start+timedelta(minutes=4)).isoformat())
            self.call("sync/events",dict(device="a",events=[dict(event,id="new-id"),changed]),auth,409)
            self.assertFalse(self.store.db.execute("SELECT 1 FROM hub_events WHERE uid=?",
                (hub.validate(dict(event,id="new-id"))[0],)).fetchone())
            changed_data=dict(content, **({"value":13} if kind=="health" else {"app":"other.local"}))
            self.call("sync/events",dict(device="a",events=[dict(shifted,data=changed_data)]),auth,409)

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

    def test_confirm_history_and_errors_scope(self):
        auth = self.pair()
        other = self.pair("b")
        data = dict(device="a", events=[self.event])
        self.call("sync/events", data, auth)
        d = self.core.devices["a"]
        first = d["last"]
        self.assertEqual(d["last_data"], first)
        self.assertNotIn("last_media", d)
        self.call("sync/events", {}, auth, 400)
        self.assertEqual(len(self.core.device_history("a")), 2)
        self.assertFalse(self.core.device_history("b"))
        self.call("sync/status", auth=other)
        self.assertFalse(self.core.device_history("b"))
        for i in range(14):
            self.call("sync/events", data, auth)
        self.assertEqual(len(d["deliveries"]), 12)
        self.assertTrue(all(set(item)=={"at","channel","inserted","duplicates","expired"}
                            for item in d["deliveries"]))
        self.core = SyncCore(self.store)
        self.assertEqual(len(self.core.device_history("a")), 12)
        self.assertFalse(self.core.advice("a"))
        self.assertFalse(self.core.device_history("b"))
        self.core.revoke("a")
        self.assertFalse(self.core.failures)
        self.assertNotIn("a", self.store.get("sync_devices", {}))

    def test_clock_estimates_compatibility_expiry_and_scope(self):
        auth = self.pair()
        old = dict(self.call("sync/status", auth=auth))
        self.assertEqual(old["clock_probe"], 1)
        sample = dict(offset_ms=400000, uncertainty_ms=600)
        self.assertIn("未知", self.core.clock_summary("a"))
        self.call("sync/clock", sample, status=401)
        for invalid in ({}, dict(sample, offset_ms=True), dict(sample, uncertainty_ms=0),
                        dict(sample, uncertainty_ms=4000), dict(sample, offset_ms=10**15),
                        dict(sample, time="private")):
            self.call("sync/clock", invalid, auth, 400)
        self.assertFalse(self.core.clocks)
        self.assertFalse(self.core.device_history("a"))
        with patch("sync_server.time.monotonic", return_value=100):
            self.call("sync/clock", sample, auth)
            self.call("sync/clock", sample, auth)
            self.assertIn("单次", self.core.clock_summary("a"))
        with patch("sync_server.time.monotonic", return_value=101):
            self.call("sync/clock", dict(sample, offset_ms=399800), auth)
            self.assertIn("超过 5 分钟", self.core.clock_summary("a"))
        with patch("sync_server.time.monotonic", return_value=102):
            self.call("sync/clock", dict(sample, offset_ms=-400000), auth)
            self.assertIn("不一致", self.core.clock_summary("a"))
        with patch("sync_server.time.monotonic", return_value=703):
            self.assertIn("未知", self.core.clock_summary("a"))
        latest = self.call("sync/status", auth=auth)
        for key in ("last", "inserted", "duplicates", "expired"):
            self.assertEqual(latest[key], old[key])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0], 0)
        self.assertFalse(self.core.device_history("a"))
        self.core.revoke("a")
        self.assertFalse(self.core.clocks)
        self.call("sync/clock", sample, auth, 401)

    def test_watch_clock_and_receipt(self):
        code = self.core.issue(watch=True)
        token = self.call("devices/pair", dict(device="watch-test", name="synthetic watch", code=code))["token"]
        auth = "Bearer "+token
        self.call("sync/clock", dict(offset_ms=0,uncertainty_ms=550),auth)
        self.call("sync/events", dict(device="watch-test", events=[]),auth,403)
        self.assertFalse(self.core.devices["watch-test"]["last"])
        self.assertIn("单次", self.core.clock_summary("watch-test"))

    def test_vault_restart(self):
        with tempfile.TemporaryDirectory() as d:
            store = Vault(Path(d))
            pin = identity(store)[1]
            core = SyncCore(store)
            _, obj = core.dispatch("POST","/api/v1/devices/pair","",dict(device="test",name="test",code=core.issue()))
            event = dict(self.event, device="test")
            auth = "Bearer "+obj["token"]
            self.assertEqual(core.dispatch("POST","/api/v1/sync/events",auth,
                dict(device="test",events=[event]))[0],200)
            before = store.db.total_changes
            self.assertEqual(core.dispatch("POST","/api/v1/sync/clock",auth,
                dict(offset_ms=400000,uncertainty_ms=600))[0],200)
            self.assertEqual(store.db.total_changes,before)
            store.db.close()
            store = Vault(Path(d))
            self.assertEqual(pin, identity(store)[1])
            core = SyncCore(store)
            status, summary = core.dispatch("GET","/api/v1/sync/status",auth,{})
            self.assertEqual(status,200)
            self.assertTrue(summary["last_data"])
            self.assertEqual(core.device_history("test")[0]["inserted"],1)
            self.assertIn("未知",core.clock_summary("test"))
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

    def test_receiver_close_rejects_queued_upload_and_reconnect(self):
        auth=self.pair()
        listener=self.listen()
        result=[]
        payload=dict(device="a", events=[self.event])
        # Emulate a request waiting on the UI owner; no LAN or real device.
        worker=threading.Thread(target=lambda:result.append(listener.submit(
            "POST","/api/v1/sync/events",auth,payload)),daemon=True)
        worker.start()
        deadline=time.monotonic()+2
        while listener.pending.empty() and time.monotonic()<deadline:
            time.sleep(.005)
        self.assertFalse(listener.pending.empty())
        before=time.monotonic()
        listener.close()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic()-before,2)
        self.assertEqual(result[0][0],503)
        self.assertEqual(listener.submit("POST","/api/v1/sync/events",auth,payload)[0],503)
        self.assertFalse(self.store.db.execute("SELECT * FROM hub_events").fetchall())
        # The same valid pairing may reconnect, but the interrupted upload is not silently committed.
        reopened=self.listen()
        worker=threading.Thread(target=lambda:result.append(reopened.submit(
            "POST","/api/v1/sync/events",auth,payload)),daemon=True)
        worker.start()
        deadline=time.monotonic()+2
        while worker.is_alive() and time.monotonic()<deadline:
            reopened.pump()
            time.sleep(.005)
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[-1][1]["inserted"],1)
        self.call("devices/unpair",{},auth)
        self.call("sync/events",payload,auth,401)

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
            dropped = set()

            class TruncatedAckHandler(Handler):
                def do_POST(self):
                    route = self.path.rsplit("/", 1)[-1]
                    if route not in ("events", "chunk", "finish") or route in dropped:
                        return super().do_POST()
                    status, response = self.request_json()
                    body = hub.dump(response).encode()
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    # Lose the acknowledgement after accepting the events or audio bytes.
                    if status == 200 and (route != "chunk" or response["offset"] == wav.stat().st_size):
                        dropped.add(route)
                        body = body[:-1]
                    self.wfile.write(body)

            with patch("sync_server.Handler", TruncatedAckHandler):
                listener = self.listen()
            with subprocess.Popen(["java","-cp",output,"local.lifetrace.SyncProbe","--media",str(wav),
                                   "--truncated-acks"],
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
                self.assertIn("event acknowledgement recovered", result)
                self.assertIn("revoked 401", result)
                self.assertIn("media resumed and deduplicated",result)
                self.assertIn("revoked recording cannot resume",result)
            self.assertEqual(dropped, {"events", "chunk", "finish"})
            self.assertFalse(self.core.devices)
            self.assertFalse(self.core.media.parts())
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM hub_events").fetchone()[0], 3)
            digest=self.store.db.execute("SELECT digest FROM media_links").fetchone()[0]
            self.assertEqual(self.core.media.read(digest),wav.read_bytes())
