"""Explicitly user-confirmed local tasks and decisions with revision history.

Notes are retention/ordinary-archive anchors. The editable task/history index is
local only. It neither infers a state nor calls any model or network service.
"""
from dataclasses import dataclass, replace
from datetime import date, datetime
import hashlib
import json
import sqlite3
import uuid

import cross_review as review
import review_sources
from memory_digest import DAILY, PERIOD
import retention
import hub

PREFIX = PERIOD + "用户确认 · "
TABLE = "memory_task_items"
HISTORY = "memory_task_history"
KINDS = {"task": "待办", "decision": "决定"}
STATES = {
    "task": {"open": "待完成", "done": "已完成"},
    "decision": {"active": "现行", "superseded": "已被取代"},
}
SOURCE_KINDS = {"notes", "local", "archive", "audio", "phone"}
PAGE_SIZE = 100
MAX_REFS = 12
MAX_HISTORY = 500


@dataclass(frozen=True)
class Draft:
    title: str
    detail: str = ""
    project: str = ""
    people: tuple[str, ...] = ()
    refs: tuple[review_sources.Reference, ...] = ()
    segment_origin: tuple | None = None
    segment_blocked: bool = False


@dataclass(frozen=True)
class Task:
    uid: str
    day: str
    kind: str
    state: str
    revision: int
    draft: Draft


@dataclass(frozen=True)
class View:
    uid: str
    day: str
    title: str
    body: str
    task: Task | None
    status: str = ""


@dataclass(frozen=True)
class Change:
    sequence: int
    stamp: str
    action: str
    state: str
    draft: Draft


def _has(db):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (TABLE,)).fetchone() is not None


def _ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS memory_task_items(
        note_id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
        revision INTEGER NOT NULL, note_revision TEXT NOT NULL, payload TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS memory_task_history(
        note_id TEXT NOT NULL, seq INTEGER NOT NULL, stamp TEXT NOT NULL,
        action TEXT NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(note_id,seq))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS memory_task_cleanup AFTER DELETE ON notes
        BEGIN
            DELETE FROM memory_task_history WHERE note_id=OLD.id;
            DELETE FROM memory_task_items WHERE note_id=OLD.id;
        END""")


def _text(value, limit, mandatory=False):
    if not isinstance(value,str) or len(value)>limit or "\0" in value or mandatory and not value.strip():
        raise ValueError("请核对内容与字数限制。")
    return value.strip()


def clean(draft):
    title=_text(draft.title,100,True)
    detail=_text(draft.detail,4000)
    project=_text(draft.project,80)
    if len(draft.people)>10 or len(draft.refs)>MAX_REFS:
        raise ValueError("最多 10 位关联人物和 12 项来源。")
    people=tuple(dict.fromkeys(_text(p,50,True) for p in draft.people))
    refs=tuple(draft.refs)
    if len({(r.kind,r.key) for r in refs})!=len(refs):
        raise ValueError("不能重复加入同一来源。")
    for r in refs:
        if (r.kind not in SOURCE_KINDS or len(r.key)!=(2 if r.kind=="archive" else 1)
            or not all(isinstance(k,str) and 0<len(k)<=512 and "\0" not in k for k in r.key)
            or len(bytes.fromhex(r.revision))!=32 or r.end.utcoffset() is None):
            raise ValueError("来源引用格式无效。")
    origin=draft.segment_origin
    if type(draft.segment_blocked) is not bool or draft.segment_blocked and origin is None:
        raise ValueError("片段项目任务绑定无效。")
    if origin is not None:
        from project_relations import validate_row
        origin=validate_row(origin)
        if len(refs)!=1 or refs[0].kind!="audio" or refs[0].key!=(origin[1],):
            raise ValueError("片段项目任务必须保留其唯一原件引用。")
    return Draft(title,detail,project,people,refs,origin,draft.segment_blocked)


def _pack(draft):
    data={"version":1,"title":draft.title,"detail":draft.detail,
          "project":draft.project,"people":list(draft.people),
          "refs":[[r.kind,list(r.key),r.revision,r.end.isoformat()] for r in draft.refs]}
    # Ordinary local tasks remain byte-compatible; only unavailable portable
    # citations carry a permanent marker, never a different source key.
    blocked=[i for i,r in enumerate(draft.refs) if r.blocked]
    if blocked:
        data.update(version=2,blocked=blocked)
    if draft.segment_origin is not None:
        data.update(version=3,segment_origin=list(draft.segment_origin),segment_blocked=draft.segment_blocked)
    return hub.dump(data)


def _unpack(raw):
    if len(raw)>100_000:
        raise ValueError("任务内容无法读取。")
    data=json.loads(raw)
    if data["version"] not in (1,2,3):
        raise ValueError("任务索引版本无法读取。")
    blocked=data.get("blocked",[]) if data["version"] in (2,3) else []
    if data["version"]==3:
        if not isinstance(data.get("segment_origin"),list) or type(data.get("segment_blocked")) is not bool:
            raise ValueError("片段项目任务索引不可读。")
        origin=tuple(data["segment_origin"]);segment_blocked=data["segment_blocked"]
    else:origin=None;segment_blocked=False
    if (not isinstance(blocked,list) or
            any(type(i) is not int or not 0<=i<len(data["refs"]) for i in blocked)):
        raise ValueError("任务引用不可读取。")
    refs=tuple(review_sources.Reference(k,tuple(key),bytes.fromhex(rev).hex(),datetime.fromisoformat(end),i in blocked)
               for i,(k,key,rev,end) in enumerate(data["refs"]))
    return clean(Draft(data["title"],data["detail"],data["project"],tuple(data["people"]),refs,origin,segment_blocked))


def _fingerprint(row):
    return hashlib.sha256(hub.dump(tuple(row)).encode("utf8")).hexdigest()


def reference(db, hit):
    """Capture only an explicitly shown, currently verified original record."""
    if hit.kind not in SOURCE_KINDS or hit.read(db) is None:
        raise ValueError("来源已变化、删除或类型不支持。")
    item,row=review.source_row(db,hit.kind,hit.uid)
    if item is None or (item.kind=="notes" and row[3].startswith((DAILY,PERIOD))):
        raise ValueError("不能以生成快照替代原始来源。")
    return review_sources.Reference(item.kind,item.key,item.revision.hex(),item.end)


def resolve(db, ref):
    return review_sources.resolve(db,ref)


def _verify(db, refs):
    for ref in refs:
        item=resolve(db,ref).item
        if item is None:
            raise ValueError("某项来源已修改或删除，请移除失效引用或重新选择。")
        if item.kind=="notes":
            row=db.execute("SELECT title FROM notes WHERE id=?",ref.key).fetchone()
            if not row or row[0].startswith((DAILY,PERIOD)):
                raise ValueError("不能以生成快照替代原始来源。")


def render(task):
    draft=task.draft
    return (
        f"用户手工确认{KINDS[task.kind]} · {STATES[task.kind][task.state]}\n"
        f"标题：{draft.title}\n关联项目：{draft.project or '未填写'}\n"
        f"关联人物：{'、'.join(draft.people) or '未填写'}\n记录日期：{task.day}\n"
        f"版本：{task.revision}\n\n{draft.detail}\n\n"
        f"原始来源引用：{len(draft.refs)} 项（需在待办与决策逐条核对；无原件不代表事实确定）\n"
        "此为用户确认的状态快照，不由自动推测决定。"
    )


def load(db, uid):
    row=db.execute("SELECT id,day,stamp,title,body FROM notes WHERE id=? AND substr(title,1,?)=?",
                   (uid,len(PREFIX),PREFIX)).fetchone()
    if row is None:
        return None
    entry=(db.execute("SELECT kind,state,revision,note_revision,payload FROM memory_task_items WHERE note_id=?",
                     (uid,)).fetchone() if _has(db) else None)
    state="无本机任务索引（旧版或恢复的笔记快照）。"
    task=None
    if entry:
        if _fingerprint(row)!=entry[3]:
            state="原笔记已另行编辑，当前快照与本机状态索引不再一致。"
        else:
            try:
                kind,status,rev=entry[:3]
                if kind not in STATES or status not in STATES[kind] or type(rev) is not int or not 1<=rev<=MAX_HISTORY:
                    raise ValueError("invalid state")
                task=Task(uid,row[1],kind,status,rev,_unpack(entry[4]))
                if row[3]!=PREFIX+task.draft.title or row[4]!=render(task):
                    raise ValueError("inconsistent note")
                state=""
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
                state="本机任务索引不可读，笔记正文仍可查看。"
    return View(uid,row[1],row[3],row[4],task,state)


def search(db, first, last, keyword="", *, kind="", state="", page=0):
    """Explicit creation-day scope. Only selected local facts, not inferred tasks."""
    a,b=date.fromisoformat(first),date.fromisoformat(last)
    if not 0<=(b-a).days<1096 or type(page) is not int or page<0 or len(keyword)>120:
        raise ValueError("请选择最多 1096 天的日期范围和有效关键词。")
    if kind and kind not in KINDS or state and state not in {s for values in STATES.values() for s in values}:
        raise ValueError("筛选无效。")
    args=(a.isoformat(),b.isoformat(),len(PREFIX),PREFIX)
    sql="SELECT n.id FROM notes n"
    if kind or state:
        if not _has(db):
            return []
        sql+=" JOIN memory_task_items t ON t.note_id=n.id"
    sql+=" WHERE n.day BETWEEN ? AND ? AND substr(n.title,1,?)=?"
    if keyword.strip():
        sql+=" AND (instr(lower(n.title),lower(?))>0 OR instr(lower(n.body),lower(?))>0)"
        args+=(keyword.strip(),keyword.strip())
    if kind:
        sql+=" AND t.kind=?"
        args+=(kind,)
    if state:
        sql+=" AND t.state=?"
        args+=(state,)
    sql+=" ORDER BY n.day DESC,n.stamp DESC,n.id"
    if not (kind or state):
        return [load(db,r[0]) for r in db.execute(sql+" LIMIT ? OFFSET ?",(*args,PAGE_SIZE+1,page*PAGE_SIZE))]
    # A changed/restored snapshot is not a valid match to a current-state filter.
    results=[]
    offset=page*PAGE_SIZE
    for i,row in enumerate(db.execute(sql,args)):
        if i>=50_000:
            raise ValueError("状态筛选候选超过 5 万条，请缩短日期范围。")
        view=load(db,row[0])
        if not view or not view.task or (kind and view.task.kind!=kind) or (state and view.task.state!=state):
            continue
        if offset:
            offset-=1
            continue
        results.append(view)
        if len(results)>PAGE_SIZE:
            break
    return results


def _history(db, task):
    try:
        entries=[]
        for seq,stamp,action,state,payload in db.execute(
            """SELECT seq,stamp,action,state,payload FROM memory_task_history
               WHERE note_id=? ORDER BY seq DESC""",(task.uid,)
        ):
            if (seq!=task.revision-len(entries) or state not in STATES[task.kind]
                    or action not in {"新建","修订",*STATES[task.kind].values()}
                    or datetime.fromisoformat(stamp).utcoffset() is None):
                raise ValueError("invalid historical state")
            entries.append(Change(seq,stamp,action,state,_unpack(payload)))
        initial="open" if task.kind=="task" else "active"
        if (len(entries)!=task.revision or not entries or entries[0].state!=task.state
                or entries[0].draft!=task.draft or entries[-1].action!="新建"
                or entries[-1].state!=initial):
            raise ValueError("incomplete history")
        for newer,older in zip(entries,entries[1:]):
            if (newer.draft.segment_origin,newer.draft.segment_blocked)!=(older.draft.segment_origin,older.draft.segment_blocked):
                raise ValueError("片段项目来源被重新绑定")
            if newer.action=="修订":
                if newer.state!=older.state or newer.draft==older.draft:
                    raise ValueError("invalid edit")
            elif (newer.action!=STATES[task.kind][newer.state] or newer.state==older.state
                    or newer.draft!=older.draft):
                raise ValueError("invalid transition")
        return tuple(entries)
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,sqlite3.Error) as exc:
        raise ValueError("变更历史不可读，不能继续修改；原笔记仍可查看。") from exc


def history(db, uid):
    view=load(db,uid)
    return _history(db,view.task) if view and view.task else ()


def _check_date(store, day):
    d=date.fromisoformat(day)
    if d>date.today() or day<retention.cutoffs(retention.limits(store))["notes"]:
        raise ValueError("记录日期晚于今天或超出笔记保留期。")


def create(store, kind, draft, day=None):
    if kind not in KINDS:
        raise ValueError("请选择待办或决定。")
    day=day or date.today().isoformat()
    _check_date(store,day)
    draft=clean(draft)
    if draft.segment_origin is not None:raise ValueError("片段项目任务仅能通过明确候选确认创建。")
    _verify(store.db,draft.refs)
    task=Task(str(uuid.uuid4()),day,kind,"open" if kind=="task" else "active",1,draft)
    return _write(store,task,"新建",None)


def _report_draft(ref, quote, segment_origin=None):
    # Only these types provide original action text to the report builder.
    if ref.kind not in {"notes", "audio"} or ref.blocked:
        raise ValueError("待办建议缺少可核对的原始来源。")
    return clean(Draft(quote[:100], quote, refs=(ref,),segment_origin=segment_origin))


def _matching_report_task(db, draft):
    """Match the initial confirmation, not the task's mutable current draft."""
    if not _has(db):
        return None
    ref=draft.refs[0]
    rows=db.execute("""
        SELECT n.id,h.payload FROM memory_task_items t
        JOIN memory_task_history h ON h.note_id=t.note_id AND h.seq=1
        JOIN notes n ON n.id=t.note_id
        WHERE t.kind='task' AND h.action='新建' AND h.state='open'
        AND substr(n.title,1,?)=?
        AND CASE WHEN json_valid(h.payload) THEN
            json_extract(h.payload,'$.version') IN (1,2,3)
            AND coalesce(json_array_length(h.payload,'$.blocked'),0)=0
            AND json_extract(h.payload,'$.detail')=?
            AND json_array_length(h.payload,'$.refs')=1
            AND json_extract(h.payload,'$.refs[0][0]')=?
            AND json_extract(h.payload,'$.refs[0][1]')=?
            AND json_extract(h.payload,'$.refs[0][2]')=?
        ELSE 0 END
        ORDER BY n.day,n.stamp,n.id
        """, (len(PREFIX),PREFIX,draft.detail,ref.kind,hub.dump(list(ref.key)),ref.revision))
    for uid,payload in rows:
        try:initial=_unpack(payload)
        except (ValueError,TypeError,KeyError):continue
        if initial.segment_origin==draft.segment_origin and not initial.segment_blocked:
            return load(db,uid)
    return None


def report_task(db, ref, quote):
    """Read-only lookup of an already confirmed report suggestion."""
    draft=_report_draft(ref,quote)
    _verify(db,draft.refs)
    return _matching_report_task(db,draft)


def create_report_task(store, ref, quote, *, segment_origin=None):
    """Confirm an authorized report suggestion, reusing an exact prior task."""
    day=date.today().isoformat()
    draft=_report_draft(ref,quote,segment_origin)
    _verify(store.db,draft.refs)
    if draft.segment_origin is not None:
        from project_relations import read_origin
        cue=read_origin(store.db,draft.segment_origin)
        if not cue or not cue.text or quote not in cue.text:raise ValueError("片段项目关联或候选原文已失效。")
    task=Task(str(uuid.uuid4()),day,"task","open",1,draft)
    result=_write(store,task,"新建",None,dedupe_report=True)
    return result,isinstance(result,Task)


def revise(store, uid, expected, draft):
    old=_current(store.db,uid,expected)
    if old.draft.segment_origin is not None:
        if tuple(draft.refs)!=old.draft.refs or draft.segment_origin not in (None,old.draft.segment_origin):
            raise ValueError("已确认片段项目任务不能改绑来源；请另建任务。")
        draft=replace(draft,segment_origin=old.draft.segment_origin,segment_blocked=old.draft.segment_blocked)
    elif draft.segment_origin is not None:raise ValueError("普通任务不能改绑片段项目来源。")
    draft=clean(draft)
    if old.draft.segment_origin is None:_verify(store.db,draft.refs)
    if draft==old.draft:
        return old
    return _write(store,replace(old,revision=old.revision+1,draft=draft),"修订",old)


def transition(store, uid, expected, state):
    old=_current(store.db,uid,expected)
    if state not in STATES[old.kind] or state==old.state:
        raise ValueError("状态转换无效。")
    # State is user-confirmed independently of source availability. Old links
    # remain marked invalid, without exposing a changed or deleted original.
    return _write(store,replace(old,revision=old.revision+1,state=state),
        STATES[old.kind][state],old)


def _current(db, uid, expected):
    v=load(db,uid)
    if not v or not v.task or v.task.revision!=expected:
        raise ValueError("记录已变化，请重新查找再确认。")
    _history(db,v.task)
    return v.task


def _write(store,task,action,old,*,dedupe_report=False):
    db=store.db
    if db.in_transaction:
        raise ValueError("本机事务尚未结束，请稍后重试。")
    _check_date(store,task.day)
    if task.revision>MAX_HISTORY:
        raise ValueError("此记录已满 500 次变更，请另建一项。")
    uid=task.uid
    before_note=before_index=None
    if old:
        _current(db,uid,old.revision)
        before_note=tuple(db.execute("SELECT * FROM notes WHERE id=?",(uid,)).fetchone())
        before_index=tuple(db.execute("SELECT * FROM memory_task_items WHERE note_id=?",(uid,)).fetchone())
    stamp=datetime.now().astimezone()
    title=PREFIX+task.draft.title
    row=(uid,task.day,before_note[2] if before_note else stamp.strftime("%H:%M:%S"),title,render(task))
    blob=_pack(task.draft)
    db.execute("BEGIN IMMEDIATE")
    try:
        if dedupe_report and task.draft.segment_origin is not None:
            from project_relations import read_origin
            cue=read_origin(db,task.draft.segment_origin)
            if cue is None or not cue.text or task.draft.detail not in cue.text:
                raise ValueError("片段项目关联或候选已失效。")
        # Re-check under the same write transaction as the insertion, without
        # writing a duplicate index or copying any extra source text to disk.
        if dedupe_report and (existing := _matching_report_task(db,task.draft)):
            db.rollback()
            return existing
        _ensure(db)
        if old:
            db.execute("UPDATE notes SET title=?,body=? WHERE id=?",(row[3],row[4],uid))
            db.execute("UPDATE memory_task_items SET state=?,revision=?,note_revision=?,payload=? WHERE note_id=?",
                       (task.state,task.revision,_fingerprint(row),blob,uid))
        else:
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",row)
            db.execute("INSERT INTO memory_task_items VALUES(?,?,?,?,?,?)",
                       (uid,task.kind,task.state,task.revision,_fingerprint(row),blob))
        db.execute("INSERT INTO memory_task_history VALUES(?,?,?,?,?,?)",
                   (uid,task.revision,stamp.isoformat(),action,task.state,blob))
        db.commit()
    except Exception:
        db.rollback()
        raise
    try:
        store.flush()
    except (OSError,ValueError,sqlite3.Error):
        with db:
            if old:
                db.execute("DELETE FROM memory_task_history WHERE note_id=? AND seq=?",(uid,task.revision))
                db.execute("UPDATE notes SET title=?,body=? WHERE id=?",(before_note[3],before_note[4],uid))
                db.execute("UPDATE memory_task_items SET state=?,revision=?,note_revision=?,payload=? WHERE note_id=?",
                           (*before_index[2:],uid))
            else:
                db.execute("DELETE FROM notes WHERE id=?",(uid,))
        raise
    return task
