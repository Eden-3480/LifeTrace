"""Local-only reference index for explicitly saved report snapshots."""
import hashlib
import json
import sqlite3
import uuid
from datetime import date, datetime

from memory_digest import PERIOD
import retention
import review_sources

PREFIX=PERIOD+"证据报告 · "
TABLE="evidence_report_sources"


def _hash(row):
    return hashlib.sha256(json.dumps(tuple(row),ensure_ascii=False).encode()).hexdigest()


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
        db.execute("CREATE TABLE IF NOT EXISTS evidence_report_sources(note_id TEXT PRIMARY KEY, note_revision TEXT NOT NULL,payload TEXT NOT NULL)")
        db.execute("CREATE TRIGGER IF NOT EXISTS evidence_report_sources_cleanup AFTER DELETE ON notes BEGIN DELETE FROM evidence_report_sources WHERE note_id=OLD.id; END")
        existing=db.execute("SELECT n.id,n.day,n.stamp,n.title,n.body,r.note_revision FROM notes n JOIN evidence_report_sources r ON n.id=r.note_id WHERE n.title=? AND n.body=? AND r.payload=?",(title,body,payload)).fetchone()
        if existing and _hash(existing[:5])==existing[5]:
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
    data=json.loads(indexed[1])
    if (data["version"]!=1 or data["dates"]!=[scope.first.isoformat(),scope.last.isoformat()]
            or set(data["kinds"])!=scope.kinds or set(data["sensitive"])!=scope.sensitive):
        return ()
    return tuple(review_sources.Reference(k,tuple(key),rev,datetime.fromisoformat(end))
                 for k,key,rev,end in data["refs"] if k in scope.kinds)
