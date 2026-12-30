"""Opt-in recording transfers. Server-generated names and DPAPI at rest, including partial data."""
from collection import retention_start
import base64
from datetime import date, datetime, timedelta
import hashlib
import io
import json
import re
import shutil
import time
import wave

from mutagen.mp4 import MP4
from mutagen import MutagenError
import hub
import retention
from vault import atomic_write, protect

BLOCK = 384 * 1024
MAX_SIZE = 32 * 1024 * 1024
DIGEST = re.compile("[0-9a-f]{64}")
PART = re.compile(r"[0-9a-f]{32}\.[0-9a-f]{64}\.[0-9]{3}\.ltpart")
CLIP = re.compile(r"[0-9a-f]{64}\.ltclip")


def duration(raw, ext):
    """Read duration from the bytes, never from a remote file path or client claim."""
    stream = io.BytesIO(raw)
    try:
        if ext == ".wav":
            with wave.open(stream) as audio:
                frames = audio.getnframes()
                frame_bytes = audio.getnchannels()*audio.getsampwidth()
                if len(audio.readframes(frames)) != frames*frame_bytes:
                    raise ValueError("truncated")
                ms = round(frames*1000/audio.getframerate())
        elif ext == ".m4a" and raw[4:8] == b"ftyp":
            ms = round(MP4(stream).info.length*1000)
        else:
            raise ValueError("format")
    except (wave.Error, MutagenError, EOFError, OSError, ArithmeticError, TypeError, IndexError) as exc:
        raise ValueError("invalid audio") from exc
    if not 0 < ms <= 86400000:
        raise ValueError("duration")
    return ms


def fail(code, reason):
    return code, dict(ok=False, error=reason)


def result(offset, done=False, **more):
    return 200, dict(ok=True, offset=offset, done=done, **more)


class Media:
    def __init__(self, store):
        self.store = store
        self.root = store.path.parent/"recordings" if hasattr(store, "path") else None
        self.enabled = False
        self.generation = 0
        self.sessions = {}
        self.progress = ""

    def allow(self, enabled):
        self.generation += 1
        self.enabled = False
        self.sessions.clear()
        self.progress = ""
        if enabled:
            if not self.root:
                raise ValueError("persistent library required")
            self.root.mkdir(exist_ok=True)
            if self.root.is_symlink() or self.root.is_junction():
                raise ValueError("unexpected media folder")
            for p in self.parts():
                if p.stat().st_mtime < time.time()-86400:
                    p.unlink(missing_ok=True)
            self.enabled = True

    def parts(self, owner="", digest=""):
        if not self.root or not self.root.exists():
            return []
        prefix = owner+"."+(digest+"." if digest else "") if owner else ""
        return sorted(p for p in self.root.glob("*.ltpart")
                      if PART.fullmatch(p.name) and p.name.startswith(prefix))

    def discard(self, owner, digest=""):
        current = self.sessions.get(owner)
        if current and (not digest or current["sha256"] == digest):
            self.sessions.pop(owner)
        for p in self.parts(owner, digest):
            p.unlink(missing_ok=True)

    def clip(self, digest):
        if not self.root or not DIGEST.fullmatch(digest):
            raise ValueError("invalid digest")
        return self.root/(digest+".ltclip")

    def read(self, digest):
        path = self.clip(digest)
        if path.stat().st_size > MAX_SIZE+65536:
            raise ValueError("oversize")
        raw = protect(path.read_bytes(), True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("damaged")
        return raw

    def link(self, uid):
        return self.store.db.execute("SELECT digest,ext FROM media_links WHERE uid=?", (uid,)).fetchone()

    def unused(self):
        if not self.root or not self.root.exists():
            return []
        used = {r[0] for r in self.store.db.execute("SELECT DISTINCT digest FROM media_links")}
        return [p for p in self.root.glob("*.ltclip") if CLIP.fullmatch(p.name) and p.stem not in used]

    def valid_day(self, start, source="audio"):
        today = date.today()
        return retention_start(today,retention.limits(self.store)[source]) <= start.date() <= today

    def request(self, action, device, data):
        if not self.enabled:
            return fail(403, "media_disabled")
        owner = device["owner"]
        digest = data.get("sha256")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            return fail(400, "invalid_digest")
        if action == "receipt":
            return self.receipt(device, digest, data)
        if action == "cancel":
            self.discard(owner, digest)
            self.progress = "已取消传输"
            return result(0)
        if action == "open":
            return self.begin(device, digest, data)
        job = self.sessions.get(owner)
        if not job or job["sha256"] != digest:
            return fail(409, "reopen_required")
        if action == "chunk":
            pos = data.get("offset")
            if type(pos) != int or pos != job["offset"] or pos >= job["size"]:
                return fail(409, "offset_mismatch")
            raw = base64.b64decode(hub.text(data.get("content"), BLOCK*4//3), validate=True)
            if len(raw) != min(BLOCK, job["size"]-pos):
                return fail(400, "invalid_block")
            path = self.root/f"{owner}.{digest}.{pos//BLOCK:03}.ltpart"
            atomic_write(path, protect(raw))
            job["offset"] += len(raw)
            self.progress = f'接收中   {job["offset"]*100//job["size"]}%'
            return result(job["offset"])
        if action == "finish":
            return self.finish(device, job)
        return fail(404, "unknown_route")

    def receipt(self, device, digest, data):
        """Read-only evidence for the authenticated pair; never opens an upload session."""
        if set(data) != {"v", "sha256", "size", "title", "start", "awaiting"} or type(data["awaiting"]) is not bool:
            return fail(400, "invalid_receipt_query")
        if type(data["v"]) is not int or data["v"] != 1:
            return fail(400, "unsupported_version")
        size = data["size"]
        if type(size) is not int or not 0 < size <= MAX_SIZE:
            return fail(413, "invalid_size")
        title = hub.text(data["title"], 180)
        ext = title[-4:].lower()
        if not title.isprintable() or any(c in title for c in "/\\:") or ext not in (".wav", ".m4a"):
            return fail(415, "expected_wav_or_m4a")
        start = hub.instant(data["start"])
        def answer(state, offset=None):
            out = dict(ok=True, state=state)
            if offset is not None:
                out["offset"] = offset
            return 200, out
        if not self.valid_day(start):
            return answer("unknown")
        owner = device["owner"]
        uid = hashlib.sha256(hub.dump(["audio", "watch_audio", device["device"], digest]).encode()).hexdigest()
        # Query only owned rows, not the globally deduplicated file, a previous pairing or another device.
        old = self.store.db.execute(
            "SELECT m.ext,m.digest,e.payload FROM sync_receipts r JOIN hub_events e USING(uid) "
            "LEFT JOIN media_links m USING(uid) WHERE r.uid=? AND r.owner=?", (uid, owner)).fetchone()
        if old:
            if old[1] != digest:
                return answer("unknown")
            if old[0] != ext or abs((hub.instant(json.loads(old[2])["start"])-start).total_seconds()) > 1:
                return answer("conflict")
            # Do not promote an in-memory insertion after a failed checkpoint to a durable receipt.
            if getattr(self.store, "checkpoint", self.store.db.total_changes) != self.store.db.total_changes:
                return answer("unknown")
            try:
                actual = self.read(digest)
                if len(actual) != size:
                    return answer("conflict")
                return answer("received", size)
            except (OSError, ValueError):
                return answer("unknown")
        job = self.sessions.get(owner)
        if job and job["sha256"] == digest and (job["size"] != size or job["ext"] != ext or
                abs((job["start"]-start).total_seconds()) > 1):
            return answer("conflict")
        offset = 0
        sha = hashlib.sha256()
        for i,p in enumerate(self.parts(owner, digest)):
            try:
                expected = min(size-offset, BLOCK)
                if (p.name.split(".")[2] != f"{i:03}" or expected <= 0 or p.stat().st_mtime < time.time()-86400 or
                        p.stat().st_size > BLOCK+65536):
                    return answer("unknown")
                raw = protect(p.read_bytes(), True)
                if len(raw) != expected:
                    return answer("unknown")
                sha.update(raw)
            except (OSError, ValueError):
                return answer("unknown")
            offset += expected
        if offset == size and sha.hexdigest() != digest:
            return answer("conflict")
        return answer("partial" if offset else "missing", offset)

    def begin(self, device, digest, data):
        if type(data.get("v")) != int or data["v"] != 1:
            return fail(400, "unsupported_version")
        if set(data) != {"v","sha256","size","title","start"}:
            return fail(400, "invalid_manifest")
        size = data["size"]
        if type(size) != int or not 0 < size <= MAX_SIZE:
            return fail(413, "invalid_size")
        title = hub.text(data["title"], 180)
        ext = title[-4:].lower()
        if not title.isprintable() or any(c in title for c in "/\\:") or ext not in (".wav", ".m4a"):
            return fail(415, "expected_wav_or_m4a")
        start = hub.instant(data["start"])
        if not self.valid_day(start):
            return fail(400, "outside_retention")
        owner = device["owner"]
        uid = hashlib.sha256(hub.dump(["audio","watch_audio",device["device"],digest]).encode()).hexdigest()
        old = self.store.db.execute(
            "SELECT m.ext,e.payload FROM media_links m JOIN sync_receipts r USING(uid) JOIN hub_events e USING(uid) "
            "WHERE m.uid=? AND r.owner=? AND m.digest=?", (uid,owner,digest)).fetchone()
        if old and self.clip(digest).exists():
            try:
                verified_size = len(self.read(digest))
            except (ValueError, OSError):
                pass  # A damaged local copy must be re-sent and validated.
            else:
                if (size != verified_size or old[0]!=ext or
                        abs((hub.instant(json.loads(old[1])["start"])-start).total_seconds())>1):
                    return fail(409, "metadata_conflict")
                self.store.flush()
                self.discard(owner, digest)
                self.progress = "已校验已有原件，无需重复发送"
                return result(size, True, inserted=0)
        if shutil.disk_usage(self.root).free < 2*size+8*1024*1024:
            return fail(507, "low_disk")
        parts = self.parts(owner)
        if any(p.name.split(".")[1] != digest for p in parts):
            self.discard(owner)
            parts = []
        offset = 0
        for i, p in enumerate(parts):
            try:
                expected=min(size-offset,BLOCK)
                if p.name.split(".")[2] != f"{i:03}" or expected<=0:
                    raise ValueError("invalid fragment order")
                if p.stat().st_size>BLOCK+65536 or len(protect(p.read_bytes(), True))!=expected:
                    raise ValueError("invalid fragment length")
            except (ValueError,OSError):
                # A corrupted or unreadable saved fragment must not be
                # advertised as an acknowledged offset on reconnect.
                self.discard(owner)
                offset=0
                break
            offset += expected
        self.sessions[owner] = dict(data, uid=uid, ext=ext, offset=offset, start=start)
        self.progress = "等待校验" if offset == size else f"已接收 {offset*100//size}%"
        return result(offset)

    def finish(self, device, job):
        owner, digest = device["owner"], job["sha256"]
        if job["offset"] != job["size"]:
            return fail(409, "incomplete")
        if not self.valid_day(job["start"]):
            return fail(400, "outside_retention")
        try:
            raw = b"".join(protect(p.read_bytes(), True) for p in self.parts(owner, digest))
            if len(raw) != job["size"] or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("bad digest")
            ms = duration(raw, job["ext"])
        except (OSError, ValueError):
            self.discard(owner)
            self.progress = "校验失败，已清理分片"
            return fail(422, "corrupt_audio")
        start = job["start"]
        event = dict(v=1, kind="audio", source="watch_audio", device=device["device"], id=digest,
                     start=start.isoformat(timespec="seconds"),
                     end=(start+timedelta(milliseconds=ms)).isoformat(timespec="seconds"),
                     data=dict(path="", title=job["title"], transcript="", duration_ms=ms))
        row = hub.validate(event)
        db = self.store.db
        previous = db.execute("SELECT payload FROM hub_events WHERE uid=?", (row[0],)).fetchone()
        if previous:
            old = json.loads(previous[0])
            if (abs(old["data"]["duration_ms"]-ms)>1100 or
                    abs((hub.instant(old["start"])-start).total_seconds())>1):
                return fail(409, "metadata_conflict")
        path = self.clip(digest)
        if path.exists():
            try:
                self.read(digest)
            except (ValueError, OSError):
                atomic_write(path, protect(raw))
        else:
            atomic_write(path, protect(raw))
        with db:
            if not previous:
                db.execute("INSERT INTO hub_events VALUES(?,?,?,?,?,?)", row)
                db.execute("INSERT INTO sync_receipts VALUES(?,?)", (row[0],owner))
            db.execute("INSERT OR REPLACE INTO media_links VALUES(?,?,?)", (row[0],digest,job["ext"]))
        device["inserted"] += int(not previous)
        device["duplicates"] += int(bool(previous))
        self.discard(owner)
        self.progress = "录音校验通过，已加密保存"
        return result(job["size"], True, inserted=int(not previous))
