"""Safe local review checkpoints and an explicit, metadata-only review list."""
from dataclasses import dataclass
from datetime import date
import sqlite3

import audio_segments as seg
from audio_evidence import original_stamp
import retention

TABLE="audio_review_progress"


@dataclass(frozen=True)
class Progress:
    source_revision: str
    transcript_revision: str | None
    start_ms: int
    end_ms: int


def _exists(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone())


def retained(store,src):
    row=store.db.execute("SELECT day FROM hub_events WHERE uid=?",src.key).fetchone()
    return bool(row and retention.cutoffs(retention.limits(store))["audio"]<=row[0]<=date.today().isoformat())


def marker(store,src):
    """Return a safe range only if this exact source and transcript are live."""
    db=store.db
    if seg.source(db,src.key)!=src or not retained(store,src) or not _exists(db):
        return None,False
    row=db.execute("SELECT source_revision,transcript_revision,start_ms,end_ms FROM audio_review_progress WHERE uid=?",
                   src.key).fetchone()
    if row is None:
        return None,False
    item=Progress(*row)
    if (item.source_revision!=src.revision or item.transcript_revision!=seg.version(db,src)
            or type(item.start_ms) is not int or type(item.end_ms) is not int
            or not 0<=item.start_ms<item.end_ms<=src.duration_ms):
        return None,True
    return item,False


def save(store,src,a,b,expected):
    """Write only an explicitly selected geometry/version, no body or authorization."""
    db=store.db
    if (db.in_transaction or seg.source(db,src.key)!=src or not retained(store,src)
            or expected!=seg.version(db,src) or type(a) is not int or type(b) is not int
            or not 0<=a<b<=src.duration_ms):
        raise ValueError("原件、保留期、片段版本或时间范围已变化。")
    record=Progress(src.revision,expected,a,b)
    if marker(store,src)[0]==record:
        return record
    existed=_exists(db)
    previous=(db.execute("SELECT * FROM audio_review_progress WHERE uid=?",src.key).fetchone()
              if existed else None)
    committed=False
    clean=getattr(store,"checkpoint",None)==db.total_changes
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS audio_review_progress(
                uid TEXT PRIMARY KEY,source_revision TEXT NOT NULL,transcript_revision TEXT,
                start_ms INTEGER NOT NULL,end_ms INTEGER NOT NULL)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS review_progress_delete AFTER DELETE ON hub_events
                BEGIN DELETE FROM audio_review_progress WHERE uid=OLD.uid; END""")
            db.execute("""INSERT INTO audio_review_progress VALUES(?,?,?,?,?)
                ON CONFLICT(uid) DO UPDATE SET source_revision=excluded.source_revision,
                transcript_revision=excluded.transcript_revision,start_ms=excluded.start_ms,end_ms=excluded.end_ms""",
                       (*src.key,src.revision,expected,a,b))
        committed=True
        store.flush()
    except BaseException:
        # Compensate exactly our local marker. SQLite deserialize following a
        # newly created table can leave its schema cache unusable for retries.
        if committed:
            with db:
                if not existed:
                    db.execute("DROP TRIGGER IF EXISTS review_progress_delete")
                    db.execute("DROP TABLE IF EXISTS audio_review_progress")
                elif previous:
                    db.execute("INSERT OR REPLACE INTO audio_review_progress VALUES(?,?,?,?,?)",tuple(previous))
                else:
                    db.execute("DELETE FROM audio_review_progress WHERE uid=?",src.key)
        if clean:
            store.checkpoint=db.total_changes
        raise
    return record


@dataclass(frozen=True)
class Entry:
    key: tuple[str]
    start: str
    title: str
    state: str
    progress: Progress | None
    available: bool


def entries(store,media,prepared,session,offset=0,limit=200):
    """No returned transcript/authorization. Full keys keep same-name sources separate."""
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=200:
        raise ValueError("无效分页")
    db=store.db
    first=retention.cutoffs(retention.limits(store))["audio"]
    rows=db.execute("""SELECT e.uid,json_extract(e.payload,'$.start'),
        json_extract(e.payload,'$.data.title') FROM hub_events e JOIN media_links m USING(uid)
        WHERE e.kind='audio' AND e.day>=? AND e.day<=? ORDER BY e.start DESC,e.uid LIMIT ? OFFSET ?""",
                    (first,date.today().isoformat(),limit+1,offset)).fetchall()
    result=[]
    for uid,start,title in rows[:limit]:
        key=(uid,)
        src=seg.source(db,key)
        progress,stale=marker(store,src) if src else (None,False)
        available=bool(src and original_stamp(media,src.digest) is not None)
        version=seg.version(db,src) if src else None
        if stale:
            state="版本已变"
        elif not available:
            state="原件缺失或不可用"
        elif version:
            # Only booleans/counts cross into this metadata-only list.
            checked,total=db.execute("""SELECT SUM(json_extract(j.value,'$[3]')=1),COUNT(*)
                FROM audio_segment_sets s,json_each(s.payload,'$.segments') j WHERE s.uid=?""",key).fetchone()
            state="已确认" if total and checked==total else "待校对"
        elif progress or session.get(uid):
            state="待校对"
        else:
            state="已收未处理" if prepared else "已收未处理 · 缺模型"
        result.append(Entry(key,start if isinstance(start,str) else "时间未知",
                            title if isinstance(title,str) else "录音",state,progress,available))
    return tuple(result),len(rows)>limit
