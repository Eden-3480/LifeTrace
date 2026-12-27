"""Local reference index for explicitly saved review notes. No network access."""

from dataclasses import dataclass, replace
from datetime import date, datetime
import hashlib
import json
import sqlite3
import uuid

import cross_review as review
import hub
import retention


TABLE = "review_note_sources"
PREFIX = review.TITLE
PAGE_SIZE = 100
MAX_NOTE = 100_000
MAX_RANGE_DAYS = 366


@dataclass(frozen=True)
class Note:
    uid: str
    day: str
    stamp: str
    title: str


@dataclass(frozen=True)
class Reference:
    kind: str
    key: tuple[str, ...]
    revision: str
    end: datetime
    blocked: bool = False


@dataclass(frozen=True)
class SavedReview:
    note: Note
    body: str
    references: tuple[Reference, ...]
    reference_status: str


@dataclass(frozen=True)
class Resolved:
    status: str
    item: review.Event | None = None
    body: str = ""


def _has_index(db):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (TABLE,)).fetchone() is not None


def _ensure_index(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS review_note_sources(
            note_id TEXT PRIMARY KEY, note_revision TEXT NOT NULL, payload TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS review_note_source_cleanup AFTER DELETE ON notes
        BEGIN DELETE FROM review_note_sources WHERE note_id=OLD.id; END"""
    )


def _note_revision(row):
    return hashlib.sha256(hub.dump(tuple(row)).encode("utf8")).hexdigest()


def _encode(items):
    return hub.dump(
        {"version": 1, "items": [[i.kind, list(i.key), i.revision.hex(), i.end.isoformat()] for i in items]}
    )


def _decode(payload):
    data = json.loads(payload)
    if data["version"] not in (1, 2) or not 2 <= len(data["items"]) <= review.MAX_BROWSE + 1:
        raise ValueError("引用版本或条数不受支持。")
    blocked = data.get("blocked", []) if data["version"] == 2 else []
    if not isinstance(blocked, list) or any(type(i) is not int or not 0 <= i < len(data["items"]) for i in blocked):
        raise ValueError("引用格式无效。")
    blocked = set(blocked)
    refs = []
    for index, (kind, key, revision, stamp) in enumerate(data["items"]):
        end = datetime.fromisoformat(stamp)
        if (
            kind not in review.LABELS
            or not isinstance(key, list)
            or len(key) != (2 if kind == "archive" else 1)
            or not all(isinstance(k, str) and 0 < len(k) <= 512 and chr(0) not in k for k in key)
            or not isinstance(revision, str)
            or len(bytes.fromhex(revision)) != 32
            or end.utcoffset() is None
        ):
            raise ValueError("引用版本或主键无效。")
        refs.append(Reference(kind, tuple(key), bytes.fromhex(revision).hex(), end, index in blocked))
    return tuple(refs)


def search(db, first, last, keyword="", *, page=0):
    """Only saved review notes in an explicit local date range; return a +1 sentinel."""
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    if not 0 <= (end - start).days < MAX_RANGE_DAYS or type(page) is not int or page < 0:
        raise ValueError("请选择不超过 366 天的有效日期范围。")
    if len(keyword) > 100:
        raise ValueError("搜索词最多 100 字。")
    keyword = keyword.strip()
    sql = """SELECT id,day,stamp,title FROM notes
             WHERE day BETWEEN ? AND ? AND substr(title,1,?)=?"""
    args = (start.isoformat(), end.isoformat(), len(PREFIX), PREFIX)
    if keyword:
        sql += " AND (instr(lower(title),lower(?))>0 OR instr(lower(body),lower(?))>0)"
        args += (keyword, keyword)
    sql += " ORDER BY day DESC,stamp DESC,id LIMIT ? OFFSET ?"
    return [Note(*r) for r in db.execute(sql, (*args, PAGE_SIZE + 1, page * PAGE_SIZE))]


def load(db, uid):
    row = db.execute(
        "SELECT id,day,stamp,title,body FROM notes WHERE id=? AND substr(title,1,?)=?",
        (uid, len(PREFIX), PREFIX),
    ).fetchone()
    if not row:
        return None
    note, body = Note(*row[:4]), row[4]
    entry = db.execute(
        "SELECT note_revision,payload FROM review_note_sources WHERE note_id=?", (uid,)
    ).fetchone() if _has_index(db) else None
    if not entry:
        return SavedReview(note, body, (), "无本机引用，可能由旧版生成或从归档恢复。")
    if entry[0] != _note_revision(row):
        return SavedReview(note, body, (), "笔记已修改，原引用与当前正文不再对应。")
    try:
        refs = _decode(entry[1])
    except (ValueError, TypeError, KeyError, OverflowError):
        return SavedReview(note, body, (), "引用格式不可读，笔记正文仍可查看。")
    return SavedReview(note, body, refs, "")


def resolve(db, ref):
    """Never substitute a lookalike or expose the current body of an edited source."""
    if ref.blocked:
        return Resolved("归档迁移时来源缺失、过期或版本不符，旧引用不可核验。")
    try:
        item, row = review.source_row(db, ref.kind, ref.key)
        if item is None:
            return Resolved("来源已删除或不在本机")
        if item.revision.hex() != ref.revision or (
            item.end < ref.end if item.kind == "local" else item.kind != "notes" and item.end != ref.end
        ):
            return Resolved("来源已修改，旧引用已失效")
        if item.kind == "local":
            item = replace(item, end=ref.end)
        elif item.kind == "notes":
            # Raw note revision binds its original wall time; preserve the
            # original interpretation when opening on a different time zone.
            item = replace(item, start=ref.end, end=ref.end)
        return Resolved("已核对原件", item, review.source_body(item, row))
    except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, OSError):
        return Resolved("来源无法读取")


def save(store, anchor, matches, body):
    """Atomically persist the exact shown draft plus location keys, only after UI confirmation."""
    if not 1 <= len(body) <= MAX_NOTE or "\0" in body:
        raise ValueError("回顾草稿须为 1 至 100000 字，例如取消部分勾选后再保存。")
    items = [anchor, *(m.item for m in matches)]
    if not 2 <= len(items) <= review.MAX_BROWSE + 1:
        raise ValueError("请先勾选要保存的依据。")
    if body != review.draft(anchor, matches):
        raise ValueError("回顾预览已变化，请重新核对后保存。")
    stamp = anchor.start.replace(tzinfo=None)
    day, time = stamp.date().isoformat(), stamp.strftime("%H:%M:%S")
    if stamp.date() > date.today() or day < retention.cutoffs(retention.limits(store))["notes"]:
        raise ValueError("日期超出保留期或晚于今天。")
    title = PREFIX + anchor.title[:70]
    payload = _encode(items)
    db = store.db
    # Re-check exact rows after the user's confirmation; new tracker end-only
    # extension is allowed but the durable reference retains the reviewed end.
    for item in items:
        review.original(db, item)
    created = False
    with db:
        _ensure_index(db)
        for row in db.execute(
            """SELECT n.id,n.day,n.stamp,n.title,n.body,r.note_revision FROM notes n
               JOIN review_note_sources r ON r.note_id=n.id
               WHERE n.day=? AND n.stamp=? AND n.title=? AND n.body=? AND r.payload=?""",
            (day, time, title, body, payload),
        ):
            if row[5] == _note_revision(row[:5]):
                uid = row[0]
                break
        else:
            uid = str(uuid.uuid4())
            row = (uid, day, time, title, body)
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?)", row)
            db.execute(
                "INSERT INTO review_note_sources VALUES(?,?,?)", (uid, _note_revision(row), payload)
            )
            created = True
    try:
        store.flush()
    except (OSError, ValueError, sqlite3.Error):
        if created:
            # The encrypted Vault snapshot is flushed after SQLite commits.
            # A failed flush must not leave a new note for the next auto-save.
            # Only the freshly generated UUID may be removed, never a duplicate.
            with db:
                db.execute("DELETE FROM notes WHERE id=?", (uid,))
        raise
    return uid
