"""Local-only reference index for explicitly saved report snapshots."""
import hashlib
import json
import sqlite3
import uuid
from datetime import date, datetime

from memory_digest import PERIOD
import retention
import hub
import review_sources

PREFIX=PERIOD+"证据报告 · "
TABLE="evidence_report_sources"


def _hash(row):
    return hashlib.sha256(json.dumps(tuple(row),ensure_ascii=False).encode()).hexdigest()


def decode_portable(payload):
    """Parse a local index or a portable index; the latter carries no grants."""
    from evidence_report import SOURCES, MAX_RECORDS
    if not isinstance(payload,str) or len(payload)>12_000_000:
        raise ValueError("报告引用索引超限。")
    data=json.loads(payload)
    version=data["version"]
    if type(version) is not int or version not in (1,2):
        raise ValueError("报告引用版本不可读取。")
    expected={"version","dates","kinds","refs", "sensitive" if version==1 else "blocked"}
    dates,kinds,items=data["dates"],data["kinds"],data["refs"]
    if (set(data)!=expected or not isinstance(dates,list) or len(dates)!=2
            or not isinstance(kinds,list) or not kinds or sorted(set(kinds))!=kinds
            or not set(kinds)<=SOURCES.keys() or not isinstance(items,list) or not len(items)<=MAX_RECORDS):
        raise ValueError("报告引用格式不可读取。")
    first,last=map(date.fromisoformat,dates)
    if [first.isoformat(),last.isoformat()]!=dates or not 0<=(last-first).days<=6:
        raise ValueError("报告日期不可读取。")
    blocked=data.get("blocked",[])
    if not isinstance(blocked,list) or any(type(i) is not int or not 0<=i<len(items) for i in blocked):
        raise ValueError("报告引用不可读取。")
    blocked=set(blocked)
    refs=[]
    for i,(kind,key,rev,stamp) in enumerate(items):
        if (kind not in kinds or not isinstance(key,list) or len(key)!=(2 if kind=="archive" else 1)
                or not all(isinstance(k,str) and 0<len(k)<=512 and "\0" not in k for k in key)
                or not isinstance(rev,str) or len(rev)!=64 or len(bytes.fromhex(rev))!=32):
            raise ValueError("报告原始引用主键或版本无效。")
        end=datetime.fromisoformat(stamp)
        if end.utcoffset() is None:
            raise ValueError("报告引用时间无时区。")
        refs.append(review_sources.Reference(kind,tuple(key),rev,end,i in blocked))
    return dates,kinds,tuple(refs)


def pack_portable(dates,kinds,refs):
    # Dates/sources describe the saved result, not authorization: refs()
    # requires a new valid scope. The old per-request consent list is omitted.
    return hub.dump({"version":2,"dates":dates,"kinds":kinds,
                    "refs":[[r.kind,list(r.key),r.revision,r.end.isoformat()] for r in refs],
                    "blocked":[i for i,r in enumerate(refs) if r.blocked]})


def _ensure(db):
    db.execute("CREATE TABLE IF NOT EXISTS evidence_report_sources(note_id TEXT PRIMARY KEY, note_revision TEXT NOT NULL,payload TEXT NOT NULL)")
    db.execute("CREATE TRIGGER IF NOT EXISTS evidence_report_sources_cleanup AFTER DELETE ON notes BEGIN DELETE FROM evidence_report_sources WHERE note_id=OLD.id; END")


def install_portable(db,row):
    note=db.execute("SELECT * FROM notes WHERE id=?",(row[0],)).fetchone()
    if not note or not note["title"].startswith(PREFIX) or _hash(note)!=row[1]:
        raise ValueError("报告版本已变化。")
    decode_portable(row[2])
    _ensure(db)
    db.execute("INSERT OR REPLACE INTO evidence_report_sources VALUES(?,?,?)",row)


def save(store,report,scope,body):
    db=store.db
    if db.in_transaction or not report.valid(db,scope):
        raise ValueError("报告或来源已变化。")
    if not 1<=len(body)<=100000 or "\0" in body:
        raise ValueError("报告过长，请缩小范围。")
    day=scope.last.isoformat()
    if day>date.today().isoformat() or day<retention.cutoffs(retention.limits(store))["notes"]:
        raise ValueError("报告日期不在笔记保留范围。")
    payload=json.dumps({"version":1,"dates":[scope.first.isoformat(),day],
                        "kinds":sorted(scope.kinds),"sensitive":sorted(scope.sensitive),
                        "refs":[[r.ref.kind,list(r.ref.key),r.ref.revision,r.ref.end.isoformat()]
                                for r in report.records]},ensure_ascii=False)
    title=PREFIX+str(scope.first)+" — "+day
    db.execute("BEGIN IMMEDIATE")
    try:
        _ensure(db)
        expected=decode_portable(payload)
        for existing in db.execute("SELECT n.id,n.day,n.stamp,n.title,n.body,r.note_revision,r.payload FROM notes n JOIN evidence_report_sources r ON n.id=r.note_id WHERE n.title=? AND n.body=?",(title,body)):
            if _hash(existing[:5])!=existing[5]:
                continue
            try:
                found=decode_portable(existing[6])
            except (ValueError,TypeError,KeyError,OverflowError):
                continue
            if existing[6]==payload or (json.loads(existing[6])["version"]==2 and
                    found==expected):
                db.rollback()
                return existing[0]
        uid=str(uuid.uuid4())
        row=(uid,day,datetime.now().strftime("%H:%M:%S"),title,body)
        db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",row)
        db.execute("INSERT INTO evidence_report_sources VALUES(?,?,?)",(uid,_hash(row),payload))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    try:
        store.flush()
    except (OSError,ValueError,sqlite3.Error):
        with db:
            db.execute("DELETE FROM notes WHERE id=?",(uid,))
        raise
    return uid


def refs(db,uid,scope):
    """Resolve index only when the original scope has been freshly authorized."""
    scope.check()
    row=db.execute("SELECT * FROM notes WHERE id=?",(uid,)).fetchone()
    if not row or not row["title"].startswith(PREFIX):
        return ()
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name=?",(TABLE,)).fetchone():
        return ()
    indexed=db.execute("SELECT note_revision,payload FROM evidence_report_sources WHERE note_id=?",(uid,)).fetchone()
    if not indexed or _hash(row)!=indexed[0]:
        return ()
    try:
        dates,kinds,result=decode_portable(indexed[1])
        data=json.loads(indexed[1])
        if (dates!=[scope.first.isoformat(),scope.last.isoformat()] or set(kinds)!=scope.kinds
                or data["version"]==1 and set(data["sensitive"])!=scope.sensitive):
            return ()
        return result
    except (ValueError,TypeError,KeyError,OverflowError):
        return ()
