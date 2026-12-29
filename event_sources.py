"""Durable local event-draft evidence. No network or original media copy."""
from dataclasses import dataclass, replace
from datetime import date, datetime
import json
import sqlite3
import uuid

import event_memory as event
import hub
import retention


TABLE = "event_note_sources"
PAGE_SIZE = 100
SOURCE_PAGE = 120
MAX_REFS = event.MAX_SOURCES * 7
MAX_PAYLOAD = 12_000_000


@dataclass(frozen=True)
class Note:
    uid: str
    day: str
    stamp: str
    title: str


@dataclass(frozen=True)
class Reference:
    group: int
    number: int
    kind: str
    key: tuple[str, ...]
    revision: str
    start: datetime
    end: datetime
    first: datetime
    last: datetime
    blocked: bool = False


@dataclass(frozen=True)
class Saved:
    note: Note
    body: str
    refs: tuple[Reference, ...]
    status: str


@dataclass(frozen=True)
class Resolved:
    status: str
    original: str = ""


def _has(db):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (TABLE,)).fetchone() is not None


def _ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS event_note_sources(
        note_id TEXT PRIMARY KEY, note_revision TEXT NOT NULL, payload TEXT NOT NULL)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS event_note_sources_cleanup AFTER DELETE ON notes
        BEGIN DELETE FROM event_note_sources WHERE note_id=OLD.id; END""")


def _pack(events):
    # Each reference keeps original source identity and its day-clipped slice,
    # so a weekly note can still locate evidence in the corresponding group.
    refs = [[g, n, p.ref.kind, list(p.ref.key), p.ref.revision,
             p.ref.start.isoformat(), p.ref.end.isoformat(), p.start.isoformat(), p.end.isoformat()]
            for g, e in enumerate(events, 1) for n, p in enumerate(e.pieces, 1)]
    if not 1 <= len(refs) <= MAX_REFS:
        raise ValueError("事件草稿的依据超出上限。")
    payload = hub.dump({"version": 1, "refs": refs})
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("事件引用过多，请缩小范围。")
    return payload


def _unpack(payload):
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("引用超出上限。")
    data = json.loads(payload)
    items = data["refs"]
    if data["version"] not in (1, 2) or not 1 <= len(items) <= MAX_REFS:
        raise ValueError("引用格式无效。")
    blocked = data.get("blocked", []) if data["version"] == 2 else []
    if not isinstance(blocked, list) or any(type(i) is not int or not 0 <= i < len(items) for i in blocked):
        raise ValueError("引用格式无效。")
    blocked = set(blocked)
    refs = []
    positions = set()
    for index, (group, number, kind, key, revision, start, end, first, last) in enumerate(items):
        times = [datetime.fromisoformat(t) for t in (start, end, first, last)]
        if (type(group) is not int or not 1 <= group <= event.MAX_EVENTS
                or type(number) is not int or not 1 <= number <= 128 or (group, number) in positions
                or kind not in event.SOURCES or not isinstance(key, list)
                or len(key) != (2 if kind == "archive" else 1)
                or not all(isinstance(k, str) and 0 < len(k) <= 512 and "\0" not in k for k in key)
                or not isinstance(revision, str) or len(bytes.fromhex(revision)) != 32
                or any(t.utcoffset() is None for t in times)
                or not times[0] <= times[2] <= times[3] <= times[1]):
            raise ValueError("引用格式无效。")
        positions.add((group, number))
        refs.append(Reference(group, number, kind, tuple(key), bytes.fromhex(revision).hex(), *times, index in blocked))
    return tuple(refs)


def search(db, first, last, keyword="", page=0, *, allowed_sources=None):
    first, last = date.fromisoformat(first), date.fromisoformat(last)
    if not 0 <= (last - first).days < 366 or type(page) is not int or page < 0 or len(keyword) > 100:
        raise ValueError("请选择最多 366 天的有效日期范围，搜索词不超过 100 字。")
    sql = "SELECT id,day,stamp,title FROM notes WHERE day BETWEEN ? AND ? AND substr(title,1,?)=?"
    args = (first.isoformat(), last.isoformat(), len(event.SAVED), event.SAVED)
    if keyword.strip():
        if allowed_sources is not None and _has(db):
            allowed = sorted(set(allowed_sources) & event.SOURCES.keys())
            # Exclude inaccessible snapshot matches before searching their text.
            placeholders = ",".join("?" for _ in allowed) or "NULL"
            sql += (" AND NOT EXISTS (SELECT 1 FROM event_note_sources r WHERE r.note_id=notes.id AND ("
                    "NOT json_valid(r.payload) OR EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(r.payload) "
                    "THEN r.payload ELSE '{}' END,'$.refs') x WHERE "
                    + (f"json_extract(x.value,'$[2]') NOT IN ({placeholders})" if allowed else "1")
                    + ")))" )
            args += tuple(allowed)
        sql += " AND (instr(lower(title),lower(?))>0 OR instr(lower(body),lower(?))>0)"
        args += (keyword.strip(), keyword.strip())
    return [Note(*row) for row in db.execute(sql + " ORDER BY day DESC,stamp DESC,id LIMIT ? OFFSET ?",
                                            (*args, PAGE_SIZE + 1, page * PAGE_SIZE))]


def permitted(db, uid, allowed_sources):
    """Check the saved reference index before exposing a snapshot title or body."""
    row = db.execute("SELECT payload FROM event_note_sources WHERE note_id=?", (uid,)).fetchone() if _has(db) else None
    if row is None:
        return True  # Legacy user-owned snapshot; no index to dereference.
    try:
        return all(ref.kind in allowed_sources for ref in _unpack(row[0]))
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return False


def load(db, uid):
    row = db.execute("SELECT id,day,stamp,title,body FROM notes WHERE id=? AND substr(title,1,?)=?",
                     (uid, len(event.SAVED), event.SAVED)).fetchone()
    if row is None:
        return None
    note, body = Note(*row[:4]), row[4]
    entry = db.execute("SELECT note_revision,payload FROM event_note_sources WHERE note_id=?",
                       (uid,)).fetchone() if _has(db) else None
    if not entry:
        return Saved(note, body, (), "没有本机引用索引。可能是旧版笔记或从归档恢复的快照。")
    if event._digest(tuple(row)) != entry[0]:
        return Saved(note, body, (), "保存的笔记已修改；旧引用与当前正文不再对应。")
    try:
        refs = _unpack(entry[1])
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return Saved(note, body, (), "引用格式无法读取，笔记正文仍可查看。")
    return Saved(note, body, refs, "")


def resolve(db, ref, *, bounds=None):
    if ref.blocked:
        return Resolved("归档迁移时来源缺失、过期或版本不符，旧引用不可核验。")
    try:
        item, body = event.current_source(db, ref.kind, ref.key)
        if item is None:
            return Resolved("来源已删除或不在本机。")
        # Note dates are legacy local wall times. The original raw revision
        # remains authoritative even if the computer moves time zones.
        if item.revision != ref.revision or (item.kind != "notes" and (
            item.start != ref.start or (item.end < ref.end if item.kind == "local" else item.end != ref.end)
        )):
            return Resolved("来源已修改，旧引用失效。")
        if bounds is not None and item.kind == "audio" and not (
                bounds[0] <= item.start.astimezone(event.UTC) <= item.end.astimezone(event.UTC) <= bounds[1]):
            return Resolved("跨所选日期范围的录音；不能精确截断全文转写，已隐藏原文。")
        extended = item.kind == "local" and item.end > ref.end
        item = replace(item, start=ref.start, end=ref.end)
        details = event.original_text(item, body)
        if extended:
            details += "\n当前记录已延长；此处按保存时核验的原始快照，不自动增加时长。"
        details += f"\n\n本草稿引用区间：{ref.first.isoformat(sep=' ')} — {ref.last.isoformat(sep=' ')}"
        return Resolved("已核对来源。", details)
    except (ValueError, TypeError, KeyError, OverflowError, OSError, sqlite3.Error):
        return Resolved("来源无法读取。")


def save(store, title, body, stamp, events):
    """Write note and referenced source snapshots together; caller confirms first."""
    if not title.startswith(event.SAVED) or len(title) > 256 or "\0" in title or not 1 <= len(body) <= 100_000 or "\0" in body:
        raise ValueError("草稿标题或正文超出有效范围。")
    events = tuple(events)
    if not 1 <= len(events) <= event.MAX_EVENTS:
        raise ValueError("请先选择要保留的事件。")
    payload = _pack(events)
    _unpack(payload)  # Check the shape we will later need to read.
    day, clock = stamp.date().isoformat(), stamp.strftime("%H:%M:%S")
    if stamp.date() > date.today() or day < retention.cutoffs(retention.limits(store))["notes"]:
        raise ValueError("日期超出笔记保留期或晚于今天。")
    db = store.db
    if db.in_transaction:
        raise ValueError("数据仍有待提交的本机事务，请稍后重试。")
    db.execute("BEGIN IMMEDIATE")
    created = False
    try:
        event.revalidate(db, [p.ref for e in events for p in e.pieces])
        _ensure(db)
        for row in db.execute(
            """SELECT n.id,n.day,n.stamp,n.title,n.body,r.note_revision FROM notes n
               JOIN event_note_sources r ON r.note_id=n.id
               WHERE n.day=? AND n.stamp=? AND n.title=? AND n.body=? AND r.payload=?""",
            (day, clock, title, body, payload)):
            if row[5] == event._digest(tuple(row[:5])):
                uid = row[0]
                break
        else:
            uid = str(uuid.uuid4())
            row = (uid, day, clock, title, body)
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?)", row)
            db.execute("INSERT INTO event_note_sources VALUES(?,?,?)",
                       (uid, event._digest(row), payload))
            created = True
        db.commit()
    except BaseException:
        db.rollback()
        raise
    try:
        store.flush()
    except (ValueError, OSError, sqlite3.Error):
        if created:
            # Vault flush occurs after SQLite commits to its memory DB.
            # Remove only this newly generated row and its index on failure.
            with db:
                db.execute("DELETE FROM notes WHERE id=?", (uid,))
        raise
    return uid
