"""Versioned, local-only recording segments on the original media timeline.

No title matching, raw file access, subprocesses, network, or session grants here.
Callers must revalidate current authorization before each read/play/export.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

import hub

TABLE = "audio_segment_sets"
MAX_MS = 1_800_000
MAX_SEGMENTS = 2000
MAX_TEXT = 100_000
MAX_JSON = 700_000
_DIGEST = re.compile(r"[a-f0-9]{64}")
UTC = timezone.utc


@dataclass(frozen=True)
class Source:
    key: tuple[str]
    revision: str
    digest: str
    start: datetime
    duration_ms: int

    @property
    def end(self):
        return self.start + timedelta(milliseconds=self.duration_ms)


@dataclass(frozen=True)
class Segment:
    start_ms: int
    end_ms: int
    text: str
    checked: bool = False


@dataclass(frozen=True)
class Transcript:
    source: Source
    revision: str
    segments: tuple[Segment, ...]


@dataclass(frozen=True)
class SegmentRef:
    # For the application only; remote clients must receive a per-session token.
    key: tuple[str]
    source_revision: str
    transcript_revision: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class Slice:
    start: datetime
    end: datetime
    text: str | None
    ref: SegmentRef | None


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("需要带时区的时间。")
    return value.astimezone(UTC)


def _key(value):
    return isinstance(value, tuple) and len(value) == 1 and _digest(value[0])


def source(db, key):
    """Resolve an existing received original by its complete hub UID."""
    if not _key(key):
        return None
    row = db.execute("""SELECT e.payload,m.digest,m.ext FROM hub_events e
        JOIN media_links m USING(uid) WHERE e.uid=? AND e.kind='audio'""", key).fetchone()
    if not row:
        return None
    payload, digest, ext = row
    try:
        e = json.loads(payload)
        uid, _, kind, _, _, canonical = hub.validate(e)
        if (uid != key[0] or kind != "audio" or e["source"] != "watch_audio"
                or not _digest(digest) or e["id"] != digest or ext not in (".wav", ".m4a")):
            return None
        ms = e["data"]["duration_ms"]
        if not 0 < ms <= MAX_MS:
            return None
        # The hub event end may be rounded to seconds. Relative timing belongs
        # to the verified media duration, not that rounded display endpoint.
        return Source(key, _hash(canonical), digest, _utc(hub.instant(e["start"])), ms)
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def _validated(items, duration):
    if not isinstance(items, (tuple, list)) or not 1 <= len(items) <= MAX_SEGMENTS:
        raise ValueError("片段数应在 1 至 2000 之间。")
    result = []
    left = chars = 0
    for item in items:
        if not isinstance(item, Segment):
            raise ValueError("无效片段。")
        a, b, body, checked = item.start_ms, item.end_ms, item.text, item.checked
        if (type(a) is not int or type(b) is not int or not left <= a < b <= duration
                or type(checked) is not bool or not isinstance(body, str) or "\0" in body
                or not body.strip() or len(body) > MAX_TEXT - chars):
            raise ValueError("片段必须按可信时间码顺序排列，不能重叠或超出原件。")
        try:
            body.encode("utf-8")
        except UnicodeError as exc:
            raise ValueError("片段含无效字元。") from exc
        result.append(item)
        left, chars = b, chars + len(body)
    return tuple(result)


def _encoded(src, items):
    return hub.dump({"v": 1, "digest": src.digest, "start": src.start.isoformat(),
                     "duration_ms": src.duration_ms, "segments": [
                         [x.start_ms, x.end_ms, x.text, x.checked] for x in items
                     ]})


def _decode(row, *, portable=False):
    if not isinstance(row, (tuple, list)) or len(row) != 4:
        raise ValueError("片段格式无效。")
    uid, source_revision, revision, raw = row
    if (not all(_digest(x) for x in (uid, source_revision, revision))
            or not isinstance(raw, str) or len(raw) > MAX_JSON or _hash(raw) != revision):
        raise ValueError("片段版本无效。")
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict)
                or set(data) != {"v", "digest", "start", "duration_ms", "segments"}
                or type(data["v"]) is not int or data["v"] != 1 or not _digest(data["digest"])):
            raise ValueError("片段格式无效。")
        ms = data["duration_ms"]
        if type(ms) is not int or not 0 < ms <= MAX_MS:
            raise ValueError("片段契约或原件时长无效。")
        src = Source((uid,), source_revision, data["digest"], _utc(hub.instant(data["start"])), ms)
        if not isinstance(data["segments"], list) or len(data["segments"]) > MAX_SEGMENTS:
            raise ValueError("片段列表无效。")
        items = _validated([Segment(*x) for x in data["segments"]
                            if isinstance(x, list) and len(x) == 4], ms)
        if (len(items) != len(data["segments"]) or _encoded(src, items) != raw
                or portable and not all(x.checked for x in items)):
            raise ValueError("归档片段必须为已校对的标准记录。")
    except (KeyError, TypeError, OverflowError, RecursionError) as exc:
        raise ValueError("片段格式无效。") from exc
    return Transcript(src, revision, items)


def validate_row(row):
    """Check an untrusted portable row before the archive touches a target."""
    _decode(row, portable=True)


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone()


def _row(db, key):
    if not _exists(db):
        return None
    row = db.execute("SELECT uid,source_revision,revision,payload FROM audio_segment_sets WHERE uid=?", key).fetchone()
    return tuple(row) if row else None


def _init(db):
    # Do not create a table merely opening/reading a legacy vault. Do not use
    # executescript: the archive owns the surrounding transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS audio_segment_sets (
        uid TEXT PRIMARY KEY, source_revision TEXT NOT NULL,
        revision TEXT NOT NULL, payload TEXT NOT NULL)""")
    for table, actions in (("hub_events", ("DELETE", "UPDATE", "INSERT")),
                           ("media_links", ("DELETE", "UPDATE"))):
        for action in actions:
            when = ""
            if action == "UPDATE":
                columns = ("uid", "kind", "payload") if table == "hub_events" else ("uid", "digest", "ext")
                when = "WHEN " + " OR ".join(f"NEW.{x} IS NOT OLD.{x}" for x in columns)
            row = "NEW" if action == "INSERT" else "OLD"
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS segments_{table}_{action}
                AFTER {action} ON {table} {when}
                BEGIN DELETE FROM audio_segment_sets WHERE uid={row}.uid; END""")


def version(db, src):
    """Return only the current transcript revision; no private text is read."""
    if not isinstance(src, Source) or source(db, src.key)!=src or not _exists(db):
        return None
    row=db.execute("SELECT revision FROM audio_segment_sets WHERE uid=? AND source_revision=?",
                   (src.key[0],src.revision)).fetchone()
    return row[0] if row and _digest(row[0]) else None


def get(db, src):
    """Load only the expected current media version."""
    if not isinstance(src, Source) or source(db, src.key) != src:
        return None
    row = _row(db, src.key)
    if row is None or row[1] != src.revision:
        return None
    transcript = _decode(row)
    return transcript if transcript.source == src else None


def save(store, src, segments, *, expected=None):
    """Compare-and-swap a user-reviewed draft; identical content is idempotent."""
    db = store.db
    if db.in_transaction:
        raise ValueError("尚有其他本机事务，请稍后重试。")
    if not isinstance(src, Source) or source(db, src.key) != src:
        raise ValueError("录音原件已改变或删除。")
    items = _validated(segments, src.duration_ms)
    raw = _encoded(src, items)
    revision = _hash(raw)
    old = _row(db, src.key)
    row = (src.key[0], src.revision, revision, raw)
    result = Transcript(src, revision, items)
    if old == row:
        return result
    if (old[2] if old else None) != expected:
        raise ValueError("已保存的片段版本已变化，请重新打开核对。")
    before = db.serialize()
    checkpoint_clean = getattr(store, "checkpoint", None) == db.total_changes
    try:
        with db:
            _init(db)
            db.execute("""INSERT INTO audio_segment_sets VALUES(?,?,?,?)
                ON CONFLICT(uid) DO UPDATE SET source_revision=excluded.source_revision,
                  revision=excluded.revision,payload=excluded.payload""", row)
        store.flush()
    except BaseException:
        db.deserialize(before)
        if checkpoint_clean:
            store.checkpoint = db.total_changes
        raise
    return result


def scoped(db, key, since, until, *, audio_allowed=False, text_allowed=False):
    """Half-open UTC range. Return private text only from a complete checked cue."""
    if audio_allowed is not True or not _key(key):
        return ()
    since, until = _utc(since), _utc(until)
    if until <= since:
        return ()
    src = source(db, key)
    if src is None or src.start >= until or src.end <= since:
        return ()
    clip = Slice(max(since, src.start), min(until, src.end), None, None)
    if text_allowed is not True:
        return (clip,)
    # A matching version is required for each read, not just for compilation.
    transcript = get(db, src)
    if transcript is None:
        return (clip,)
    result = []
    for cue in transcript.segments:
        start = src.start + timedelta(milliseconds=cue.start_ms)
        end = src.start + timedelta(milliseconds=cue.end_ms)
        if start >= until or end <= since:
            continue
        if cue.checked and since <= start < end <= until:
            result.append(Slice(start, end, cue.text, SegmentRef(
                src.key, src.revision, transcript.revision, cue.start_ms, cue.end_ms)))
        else:
            result.append(Slice(max(since, start), min(until, end), None, None))
    return tuple(result) or (clip,)


def confirmed_ref(db,src,start_ms,end_ms):
    """Exact checked segment, never a guessed title/time or unchecked body."""
    if type(start_ms) is not int or type(end_ms) is not int:
        return None
    doc=get(db,src)
    if doc is None or not any(c.checked and (c.start_ms,c.end_ms)==(start_ms,end_ms) for c in doc.segments):
        return None
    return SegmentRef(src.key,src.revision,doc.revision,start_ms,end_ms)


def validate_ref(db,ref):
    if not isinstance(ref,SegmentRef):
        return False
    src=source(db,ref.key)
    return bool(src and confirmed_ref(db,src,ref.start_ms,ref.end_ms)==ref)


def read(db, ref, since, until, *, audio_allowed=False, text_allowed=False):
    if not isinstance(ref, SegmentRef) or text_allowed is not True:
        return None
    return next((x for x in scoped(db, ref.key, since, until,
                                    audio_allowed=audio_allowed, text_allowed=text_allowed)
                 if x.ref == ref), None)


def export_rows(db):
    """Export only reviewed text, without a path, consent, or pending draft."""
    if not _exists(db):
        return []
    result = []
    for uid, src_rev, rev, raw in db.execute(
            "SELECT uid,source_revision,revision,payload FROM audio_segment_sets ORDER BY uid"):
        src = source(db, (uid,))
        if src is None or src.revision != src_rev:
            continue
        doc = _decode((uid, src_rev, rev, raw))
        if doc.source != src:
            continue
        checked = tuple(cue for cue in doc.segments if cue.checked)
        if checked:
            payload = _encoded(src, checked)
            result.append((uid, src_rev, _hash(payload), payload))
    return result


def classify_row(db, row):
    incoming = _decode(row, portable=True)
    src = incoming.source
    if source(db, src.key) != src:
        return "missing"
    old = _row(db, src.key)
    if old is None:
        return "new"
    existing = _decode(old)
    checked = tuple(cue for cue in existing.segments if cue.checked)
    return "same" if existing.source == src and checked == incoming.segments else "conflict"


def restore_row(db, row):
    """Part of the archive transaction; never commit/flush the caller's DB."""
    if not db.in_transaction:
        raise ValueError("片段还原必须在归档事务内运行。")
    status = classify_row(db, row)
    if status == "conflict":
        raise ValueError("录音片段存在不同校对版本，不能覆盖。")
    if status != "new":
        return False
    _init(db)
    db.execute("INSERT INTO audio_segment_sets VALUES(?,?,?,?)", row)
    return True


def split(segment, offset, left_text, right_text):
    """User provides both text selections and their explicit time boundary."""
    a, b = segment.start_ms, segment.end_ms
    return _validated((Segment(a, offset, left_text), Segment(offset, b, right_text)), b)


def merge(first, second):
    if not 0 <= first.start_ms < first.end_ms <= second.start_ms < second.end_ms:
        raise ValueError("只能合并相邻且有序的片段。")
    return _validated((Segment(first.start_ms, second.end_ms, first.text + "\n" + second.text),),
                      second.end_ms)[0]
