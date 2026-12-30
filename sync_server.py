"""Opt-in LAN transport. Only the owner thread dispatches requests to SQLite."""
from concurrent.futures import Future, TimeoutError
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import queue
import re
import secrets
import socket
import sqlite3
import ssl
import tempfile
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
import daily_receipts
import hub
import retention
import sync_diagnostics as diagnostics
from media_sync import Media

MAX_BYTES = 1024 * 1024
DELIVERY_HISTORY = 12
CLOCK_MAX_AGE = 600
CLOCK_MAX_OFFSET = 365 * 86400 * 1000
NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")))
ROUTES = {"sync/events": ("phone", "health", "audio"), "sync/usage": ("phone",),
          "sync/health": ("health",), "sync/audio": ("audio",)}


def local_ip(ip):
    return any(ipaddress.IPv4Address(ip) in network for network in NETWORKS)


def addresses():
    try:
        hosts = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({addr[0] for *_, addr in hosts if local_ip(addr[0]) and not addr[0].startswith("127.")})


def identity(store):
    """Persist one pin across restarts and DHCP changes. Never write an unwrapped key."""
    pair = store.get("sync_tls", None)
    if not pair:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "LifeTrace")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .serial_number(x509.random_serial_number()).public_key(key.public_key())
                .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=1825))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
                .sign(key, hashes.SHA256()))
        password = secrets.token_urlsafe(32)
        pem = serialization.Encoding.PEM
        pair = dict(cert=cert.public_bytes(pem).decode(), password=password,
                    key=key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                          serialization.BestAvailableEncryption(password.encode())).decode())
        store.set(sync_tls=pair)
    store.flush()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory() as folder:
        bundle = Path(folder)/"server.pem"
        bundle.write_bytes((pair["cert"]+pair["key"]).encode())
        context.load_cert_chain(bundle, password=pair["password"])
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pair["cert"])).hexdigest()
    return context, pin


def error(status, reason):
    return status, {"ok": False, "error": reason}


@dataclass(frozen=True)
class Trace:
    stamp: str
    channel: str
    status: int
    retry: bool
    reason: str


REASONS = {400:"字段或日期无效",401:"认证失效",403:"权限不足",404:"版本或路径不符",
           409:"记录冲突",413:"数据过大",415:"类型不支持",422:"录音校验失败",
           503:"服务忙或存储错误",507:"磁盘空间不足"}


class SyncCore:
    def __init__(self, store):
        self.store = store
        self.devices = store.get("sync_devices", {})
        self.media = Media(store)
        self.cancel()
        self.version = 0
        self.history = deque(maxlen=50)
        self._failures = deque(maxlen=50)
        self.feedback = {}  # Last unresolved upload problem by authenticated device and channel.
        self.failures = {}  # Bounded authenticated errors, local runtime only.
        self.clocks = {}    # Explicit device estimates only; never infer from events.
        self.self_checks = {}  # Per-pair, never serialized.
        self.expired_checks = {}  # Only the fixed source codes after expiration.
        self.source_receipts = {}  # Current receiving session, separate from device claims.
        self.recording_checks = {}  # Explicit authenticated recording checks, local memory only.
        self.daily = daily_receipts.Daily()
        self.recording_generation = self.media.generation

    def issue(self, watch=False):
        self.watch = watch
        self.attempts = 5
        self.code = f"{secrets.randbelow(10**10):010}" if watch else secrets.token_urlsafe(24)
        self.deadline = time.monotonic()+(120 if watch else 300)
        return self.code

    def cancel(self):
        self.code = ""
        self.deadline = 0
        self.watch = False

    def save(self):
        self.store.set(sync_devices=self.devices)
        self.store.flush()
        self.version += 1

    def _confirm(self, device, channel, counts=None):
        # Persist bounded receipt summaries in the existing encrypted device setting.
        # No event content or identifiers are copied into the summaries.
        previous = dict(device)
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        device["last"] = at
        device["last_"+channel] = at
        entry = dict(at=at, channel=channel)
        if counts is not None:
            entry.update(counts)
            for key, n in counts.items():
                device[key] += n
        device["deliveries"] = (device.get("deliveries", []) + [entry])[-DELIVERY_HISTORY:]
        try:
            self.save()
        except (OSError, sqlite3.Error):
            device.clear()
            device.update(previous)
            self.store.set(sync_devices=self.devices)
            raise

    def _clock(self, device, data):
        # Capability is advertised in sync/status; only a foreground, explicitly
        # initiated diagnostic should send this derived estimate.
        if set(data) != {"offset_ms", "uncertainty_ms"}:
            return error(400, "invalid_clock_estimate")
        offset, uncertainty = data["offset_ms"], data["uncertainty_ms"]
        if (type(offset) is not int or abs(offset) > CLOCK_MAX_OFFSET or
                type(uncertainty) is not int or not 500 <= uncertainty <= 3500):
            return error(400, "invalid_clock_estimate")
        key = device["device"]
        now = time.monotonic()
        old = self.clocks.get(key, [])
        old = [sample for sample in old if 0 <= now-sample[0] < CLOCK_MAX_AGE]
        # Rapid repeated requests cannot count as a second estimate.
        if not old or now-old[-1][0] >= .2:
            old.append((now, offset, uncertainty))
            self.clocks[key] = old[-2:]
            self.version += 1
        return 200, {"ok": True}

    def clock_summary(self, key):
        now = time.monotonic()
        samples = [s for s in self.clocks.get(key, []) if 0 <= now-s[0] < CLOCK_MAX_AGE]
        if not samples:
            return "未知 · 在设备端检查电脑连接"
        if len(samples) < 2:
            return "单次估计 · 请再次检查"
        (_, a, ua), (_, b, ub) = samples
        low, high = max(a-ua, b-ub), min(a+ua, b+ub)
        if low > high:
            return "估计不一致 · 请检查时钟或网络"
        if min(a-ua,b-ub) > 300000 or max(a+ua,b+ub) < -300000:
            return ("设备钟偏快" if min(a-ua,b-ub)>300000 else "设备钟偏慢")+"超过 5 分钟 · 请核对系统时间"
        if max(abs(low), abs(high)) <= 300000:
            return "两次估计一致 · 未发现超过 5 分钟偏差"
        return "接近 5 分钟阈值 · 需再次检查"

    def _self_check(self, device, data):
        try:
            sources = diagnostics.validate(data, device.get("watch", False))
        except PermissionError:
            return error(403, "recordings_only")
        except ValueError:
            return error(400, "invalid_self_check")
        self.self_checks[device["device"]] = (time.monotonic(), sources)
        self.expired_checks.pop(device["device"], None)
        self.version += 1
        return 200, {"ok": True}

    def clear_diagnostics(self):
        self.self_checks.clear()
        self.expired_checks.clear()
        self.source_receipts.clear()
        self.recording_checks.clear()
        self.daily.clear()
        self.version += 1

    def source_status(self, key):
        """Paired identity and monotonic host receipt time, not device wall time."""
        d = self.devices.get(key)
        if d is None:
            return {}
        self.expire_checks(key)
        _, checks = self.self_checks.get(key, (None, {}))
        expired = self.expired_checks.get(key, ())
        names = ("recording",) if d.get("watch") else diagnostics.RECEIPT_SOURCES
        received = self.source_receipts.get(key, {})
        return {name: {"device": checks.get(name),
                       "stale": name in expired,
                       "windows": dict(received[name]) if name in received else None}
                for name in names}

    def recording_status(self, key):
        self.expire_checks(key)
        if not self.media.enabled or key not in self.devices:
            return ()
        return tuple(dict(row) for _,row in self.recording_checks.get(key, {}).values())

    def daily_status(self, key):
        """Latest authorized day/source summaries, never inferred from raw record totals."""
        if key not in self.devices or self.devices[key].get("watch"):
            return ()
        return self.daily.status(key)

    def _day_check(self, device, data):
        before = self.daily.version
        host_today = date.today()
        cutoffs = retention.cutoffs(retention.limits(self.store), host_today)
        answer = self.daily.check(self.store.db, device, data, cutoffs, host_today)
        if self.daily.version != before:
            self.version += 1
        return answer

    def _recording_check(self, device, data, answer):
        key = device["device"]
        self.expire_checks(key)
        rows = self.recording_checks.setdefault(key, {})
        digest = data["sha256"]
        rows.pop(digest, None)
        rows[digest] = (time.monotonic(), dict(title=data["title"], fingerprint=digest[:12], size=data["size"], awaiting=data["awaiting"],
                                               state=answer["state"], offset=answer.get("offset")))
        while len(rows)>diagnostics.RECEIPT_LIMIT:
            rows.pop(next(iter(rows)))
        self.version += 1

    def clear_recording_checks(self):
        self.recording_generation = self.media.generation
        self.recording_checks.clear()
        self.version += 1

    def expire_checks(self, key=None):
        before = self.daily.version
        self.daily.expire(key)
        if self.daily.version != before:
            self.version += 1
        if self.recording_generation != self.media.generation:
            self.clear_recording_checks()
        now = time.monotonic()
        for target in (tuple(self.recording_checks) if key is None else (key,)):
            rows = self.recording_checks.get(target, {})
            for digest,(at,_) in tuple(rows.items()):
                if not 0 <= now-at < diagnostics.CHECK_AGE:
                    rows.pop(digest)
                    self.version += 1
            if not rows:
                self.recording_checks.pop(target, None)
        for target in (tuple(self.self_checks) if key is None else (key,)):
            sample = self.self_checks.get(target)
            if sample and not 0 <= now-sample[0] < diagnostics.CHECK_AGE:
                _, sources = self.self_checks.pop(target)
                # Discard numbers and reported states even if the page isn't open.
                self.expired_checks[target] = frozenset(sources)
                self.version += 1

    def _receipt_summary(self, device, source, **result):
        self.source_receipts.setdefault(device["device"], {})[source] = result
        self.version += 1

    def device_history(self, key):
        device = self.devices[key]
        return sorted(list(reversed(device.get("deliveries", []))) + list(reversed(self.failures.get(key, ()))),
                      key=lambda item: item["at"], reverse=True)[:DELIVERY_HISTORY]

    def revoke(self, device):
        entry = self.devices.pop(device)
        self.feedback.pop(device,None)
        self.failures.pop(device,None)
        self.clocks.pop(device,None)
        self.self_checks.pop(device,None)
        self.expired_checks.pop(device,None)
        self.source_receipts.pop(device,None)
        self.recording_checks.pop(device,None)
        self.daily.clear(device)
        with self.store.db as db:
            db.execute("DELETE FROM sync_receipts WHERE owner=?", (entry["owner"],))
        self.save()
        self.media.discard(entry["owner"])

    def pair(self, data):
        code = data.get("code")
        if (time.monotonic() >= self.deadline or not isinstance(code, str) or not code.isascii()
                or not self.code or not hmac.compare_digest(self.code, code)):
            if self.watch:
                self.attempts -= 1
                if self.attempts <= 0:
                    self.cancel()
            return error(401, "invalid_pairing_code")
        device = hub.text(data.get("device"), 64)
        name = hub.text(data.get("name"), 64).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", device) or not name.isprintable():
            return error(400, "invalid_device")
        if device in self.devices or len(self.devices) >= 32:
            return error(409, "device_exists_or_limit")
        watch = self.watch
        self.cancel()
        token = secrets.token_urlsafe(32)
        self.devices[device] = dict(name=name, device=device, owner=secrets.token_hex(16), watch=watch,
                                    digest=hashlib.sha256(token.encode()).hexdigest(),
                                    inserted=0, duplicates=0, expired=0, last="")
        try:
            self.save()
        except (OSError, sqlite3.Error):
            self.devices.pop(device)
            self.store.set(sync_devices=self.devices)
            raise
        return 200, {"token": token, "device": device}

    def dispatch(self, method, path, auth, data):
        try:
            result = self.route(method, path, auth, data)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            result = error(400, "invalid_request")
        except (OSError, sqlite3.Error):
            result = error(503, "storage_error")
        if method == "POST" and path.startswith("/api/v1/media/") and path != diagnostics.RECEIPT_ROUTE:
            device = self._authorized(auth)
            if device:
                status, answer = result
                if status >= 400:
                    if answer.get("error") == "outside_retention":
                        self._receipt_summary(device, "recording", state="expired", expired=1)
                    else:
                        self._receipt_summary(device, "recording", state="error", status=status)
                elif answer.get("done"):
                    added = answer["inserted"]
                    self._receipt_summary(device, "recording", state="confirmed",
                                          inserted=added, duplicates=1-added, expired=0)
                elif path.endswith("/cancel"):
                    self._receipt_summary(device, "recording", state="cancelled")
                else:
                    self._receipt_summary(device, "recording", state="awaiting")
        self._trace(method,path,auth,data,*result)
        return result

    def advice(self,device):
        return "   ·   ".join(self.feedback.get(device,{}).values())

    def _delivery(self,auth,channel,status,answer):
        if status==401:
            return
        device = self._authorized(auth)
        if not device:
            return
        key = device["device"]
        if status>=400:
            hint = {403:"检查接收开关和设备权限",409:"核对设备和原记录，勿更改发送时间",
                    413:"减小文件或批次",415:"选择 WAV 或 M4A",422:"核对原件",
                    503:"检查磁盘，稍后重试",507:"释放空间后重试"}.get(status,"核对来源、日期和版本")
            if answer.get("error")=="outside_retention":
                hint = "核对录音日期和保留期"
            stamp = datetime.now().strftime("%H:%M")
            self.feedback.setdefault(key,{})[channel] = f"{stamp} {channel} {status} · {hint}"
            failed = self.failures.setdefault(key, deque(maxlen=DELIVERY_HISTORY))
            entry = dict(at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         channel="media" if channel=="录音" else "data", status=status, hint=hint)
            if not failed or failed[-1] != entry:
                failed.append(entry)
            self.version += 1
        elif channel=="数据" or answer.get("done"):
            if self.feedback.get(key,{}).pop(channel,None):
                self.version += 1
                if not self.feedback[key]:
                    del self.feedback[key]

    def _authorized(self,auth):
        match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43})", auth)
        digest = hashlib.sha256(match[1].encode()).hexdigest() if match else ""
        return next((d for d in self.devices.values() if hmac.compare_digest(d["digest"], digest)), None)

    def _trace(self,method,path,auth,data,status,answer):
        """Bounded, in-memory history. Never keep raw input, endpoint or credential."""
        channel = ("录音" if path.startswith("/api/v1/media/") and path != diagnostics.RECEIPT_ROUTE else
                   "配对" if path=="/api/v1/devices/pair" else
                   "数据" if path[8:] in ROUTES else "状态")
        if method=="POST" and channel in ("数据","录音") and (status>=400 or self.feedback):
            self._delivery(auth,channel,status,answer)
        failed = status>=400
        resumed = (path=="/api/v1/media/open" and not failed and
                   not answer.get("done") and answer.get("offset",0)>0)
        retry = False
        if method=="POST" and channel in ("数据","录音") and (failed or self._failures):
            # Volatile, process-local fingerprints for identical retries only.
            try:
                key = hash((auth,path,hub.dump(data)))
            except (TypeError,ValueError,RecursionError,OverflowError):
                key = None
            if key is not None:
                retry = key in self._failures
                if retry:
                    self._failures.remove(key)
                if failed:
                    self._failures.append(key)
        if failed or retry or resumed:
            reason = REASONS.get(status,"请求失败") if failed else "断点续传" if resumed else "重试成功"
            if answer.get("error")=="outside_retention":
                reason = "日期超出保留期"
            self.history.append(Trace(datetime.now().strftime("%H:%M:%S"),channel,status,
                                      retry or resumed,reason))

    def _mobile_replays(self, events):
        """Treat only exact instant-equivalent mobile replays as duplicates.

        Android encodes the currently selected time-zone offset when scanning
        historical events. Travel/time-zone changes can thus produce a distinct
        ISO string for the same event. Preserve the first stored representation;
        never alter, merge or shift actual event times or payloads.
        """
        earliest={}
        normalized=[]
        for event in events:
            if ((event["kind"],event.get("source")) not in
                    (("phone","android_usage"),("health","health_connect"))):
                normalized.append(event)
                continue
            uid=hub.validate(event)[0]
            old=earliest.get(uid)
            if old is None:
                stored=self.store.db.execute("SELECT payload FROM hub_events WHERE uid=?",(uid,)).fetchone()
                old=json.loads(stored[0]) if stored else event
                earliest[uid]=old
            # Canonical equality of all non-time fields, including units/origin.
            # Only lexical ISO offset differences at the exact same two instants
            # qualify; differing values or times continue through strict conflict validation.
            former={k:v for k,v in old.items() if k not in ("start","end")}
            current={k:v for k,v in event.items() if k not in ("start","end")}
            if (hub.dump(former)==hub.dump(current) and
                    hub.instant(old["start"])==hub.instant(event["start"]) and
                    hub.instant(old["end"])==hub.instant(event["end"])):
                normalized.append(old)
            else:
                normalized.append(event)
        return normalized

    def route(self, method, path, auth, data):
        if not path.startswith("/api/v1/") or not isinstance(data, dict):
            return error(400, "invalid_request")
        route = path[8:]
        if method == "POST" and route == "devices/pair":
            return self.pair(data)
        d = self._authorized(auth)
        if not d:
            return error(401, "unauthorized")
        if method == "POST" and route.startswith("media/"):
            status, answer = self.media.request(route[6:], d, data)
            if status == 200 and path == diagnostics.RECEIPT_ROUTE:
                self._recording_check(d, data, answer)
            elif status == 200 and answer.get("done"):
                self._confirm(d, "media")
            return status, answer
        if method == "POST" and route == "sync/self-check":
            return self._self_check(d, data)
        if d.get("watch") and route not in ("devices/unpair", "sync/status", "sync/clock"):
            return error(403, "recordings_only")
        if method == "POST" and path == daily_receipts.ROUTE:
            return self._day_check(d, data)
        if method == "GET" and route == "sync/status":
            result = {k: d[k] for k in ("device", "name", "last", "inserted", "duplicates", "expired")}
            result.update(media_enabled=self.media.enabled, retention_days=self.store.get("days", 30),
                          server_time=int(time.time()), clock_probe=1, self_check=1, media_receipt=1)
            if not d.get("watch"):
                result["day_check"] = 1
            # Optional fields are understood by Alpha2 clients only.
            result.update(last_data=d.get("last_data", ""), last_media=d.get("last_media", ""))
            return 200, result
        if method == "POST" and route == "sync/clock":
            return self._clock(d, data)
        if method == "GET" and route == "timeline":
            records = self.store.db.execute(
                "SELECT payload FROM hub_events JOIN sync_receipts USING(uid) "
                "WHERE owner=? ORDER BY start DESC LIMIT 50", (d["owner"],))
            events, size = [], 20
            for (payload,) in records:
                size += len(payload.encode())+1
                if size > MAX_BYTES:
                    break
                events.append(json.loads(payload))
            return 200, {"events": events}
        if method == "POST" and route == "devices/unpair":
            self.revoke(d["device"])
            return 200, {"ok": True}
        if method != "POST" or route not in ROUTES:
            return error(404, "unknown_route")
        events = data.get("events")
        if data.get("device") != d["device"] or not isinstance(events, list) or not 1 <= len(events) <= 200:
            return error(400, "invalid_batch")
        if any(not isinstance(e, dict) or e.get("device") != d["device"]
               or e.get("kind") not in ROUTES[route] for e in events):
            return error(400, "wrong_device_or_kind")
        today = date.today()
        first = retention.cutoffs(retention.limits(self.store),today)
        normalized = self._mobile_replays(events)
        rows, expired = hub.stage(normalized, first, today.isoformat())
        by_source = diagnostics.received_batch(self.store.db, normalized, rows, first)
        try:
            try:
                inserted = hub.commit(self.store.db, rows, owner=d["owner"])
            except ValueError:
                for source in by_source:
                    self._receipt_summary(d, source, state="error", status=409)
                return error(409, "event_conflict")
            counts = dict(inserted=inserted, duplicates=len(events)-expired-inserted, expired=expired)
            self._confirm(d, "data", counts)
        except (OSError, sqlite3.Error):
            for source in by_source:
                self._receipt_summary(d, source, state="error", status=503)
            raise
        for source, summary in by_source.items():
            self._receipt_summary(d, source, state="confirmed", **summary)
        return 200, dict(ok=True, **counts)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Never log URLs, tokens or personal data.

    def request_json(self):
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Authorization", [])) > 1:
            return error(400, "bad_headers")
        data = {}
        if self.command == "POST":
            if self.headers.get_content_type() != "application/json":
                return error(415, "expected_json")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not re.fullmatch("[0-9]{1,10}", lengths[0]):
                return error(400, "invalid_length")
            n = int(lengths[0])
            limit = (4096 if self.path in (diagnostics.CHECK_ROUTE, diagnostics.RECEIPT_ROUTE) else
                     daily_receipts.MAX_BYTES if self.path == daily_receipts.ROUTE else MAX_BYTES)
            if n > limit:
                return error(413, "batch_too_large")
            try:
                data = json.loads(self.rfile.read(n).decode("utf-8"))
            except (ValueError, RecursionError):
                return error(400, "invalid_json")
        return self.server.listener.submit(self.command, self.path, self.headers.get("Authorization", ""), data)

    def do_POST(self):
        status, obj = self.request_json()
        body = hub.dump(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST


class Server(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True
    block_on_close = False

    def verify_request(self, request, addr):
        return local_ip(addr[0]) and self.slots.acquire(blocking=False)

    def process_request_thread(self, request, addr):
        try:
            request.settimeout(8)
            with self.context.wrap_socket(request, server_side=True) as tls:
                self.finish_request(tls, addr)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)
            self.slots.release()


class Listener:
    """Network workers enqueue bounded requests. The owning thread must call pump()."""
    def __init__(self, core, host, port=47831, discovery=47832):
        if not local_ip(host):
            raise ValueError("private IPv4 required")
        self.core = core
        self.pending = queue.Queue(maxsize=12)
        self.closed = threading.Event()
        context, pin = identity(core.store)
        server = self.server = Server((host, port), Handler)
        server.listener, server.context, server.slots = self, context, threading.BoundedSemaphore(12)
        self.endpoint = f"LT12|{host}|{server.server_port}|{pin}"
        self.udp = None
        if discovery is not None:
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                udp.bind((host if host.startswith("127.") else "0.0.0.0", discovery))
                udp.settimeout(.25)
                self.udp = udp
                threading.Thread(target=self.discover, daemon=True).start()
            except OSError:
                udp.close()
        threading.Thread(target=server.serve_forever, args=(.08,), daemon=True).start()

    def discover(self):
        while not self.closed.is_set():
            try:
                data, addr = self.udp.recvfrom(128)
                if data == b"LIFETRACE_DISCOVER_12" and local_ip(addr[0]):
                    self.udp.sendto(self.endpoint.encode(), addr)
            except socket.timeout:
                continue
            except OSError:
                break

    def submit(self, *args):
        if self.closed.is_set():
            return error(503, "unavailable")
        result = Future()
        try:
            self.pending.put_nowait((result, args))
            if not self.closed.is_set():
                return result.result(timeout=12)
            result.cancel()
        except (queue.Full, TimeoutError):
            result.cancel()
        return error(503, "unavailable")

    def pump(self):
        self.core.expire_checks()
        for _ in range(3):
            try:
                result, args = self.pending.get_nowait()
            except queue.Empty:
                break
            if result.set_running_or_notify_cancel():
                response = error(503, "unavailable") if self.closed.is_set() else self.core.dispatch(*args)
                result.set_result(response)

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        self.core.media.allow(False)
        self.core.cancel()
        self.core.clear_diagnostics()
        if self.udp:
            self.udp.close()
        self.server.shutdown()
        # Resolve waiting callers without executing queued requests. Closing
        # on the UI owner thread must not wait for client network timeouts.
        while not self.pending.empty():
            self.pump()
        self.server.server_close()
