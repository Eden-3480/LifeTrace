"""Scoped local relationship review and descriptive UTC-union trends."""
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import sqlite3
import uuid
import re

import knowledge as kb
import cross_review as review
from review_stats import foreground_totals
import memory_tasks
import entities

TABLE = 'entity_review_v21'
LOCAL_UPDATE = 'entity_review_v21_activity_intervals_revision'
LIMIT = 50000
PAGE = 100
UTC = timezone.utc
SOURCES = frozenset(kb.SOURCES)

@dataclass(frozen=True)
class Scope:
    first: date
    last: date
    sources: frozenset
    zone: object = None
    max_days: int = 1096

    def __post_init__(self):
        if self.max_days not in (1096,3650) or not 0 <= (self.last-self.first).days < self.max_days or not self.sources or not self.sources <= SOURCES:
            raise ValueError(f'请选择有效日期（最多 {self.max_days} 天）及明确授权的来源。')
        if self.first <= date.min + timedelta(days=35) or self.last >= date.max-timedelta(days=3):
            raise ValueError('日期超出范围。')

    def boundaries(self, day):
        return tuple(datetime.combine(d,time.min,tzinfo=self.zone).astimezone(UTC) for d in (day,day+timedelta(days=1)))

    def bounds(self):
        return self.boundaries(self.first)[0],self.boundaries(self.last)[1]

@dataclass(frozen=True)
class Ref:
    kind: str
    key: tuple
    day: str
    revision: bytes
    start: datetime
    end: datetime
    title: str

@dataclass(frozen=True)
class Candidate:
    ref: Ref
    kind: str
    alias: str
    marker: str
    quote: str

@dataclass(frozen=True)
class Edge:
    edge_id: str
    ref: Ref
    kind: str
    alias: str
    marker: str
    entity_id: str
    name: str


def _event(db, rec):
    event,_ = review.source_row(db,rec.kind,rec.uid)
    if event is None:
        raise ValueError('来源已删除。')
    # The stored relationship follows the local interval identity, not its
    # growing duration. A Ref still carries the exact current UTC endpoints,
    # so stale UI snapshots cannot be used as fresh review input.
    version = (hashlib.sha256(b'entity-review-v21/local\0' + event.revision + rec.day.encode()).digest()
               if rec.kind=='local' else kb.revision(rec))
    return Ref(rec.kind,rec.uid,rec.day,version,event.start.astimezone(UTC),event.end.astimezone(UTC),rec.title[:80])


def _inside(ref, scope):
    a,b=scope.bounds()
    return ref.kind in scope.sources and (a<=ref.start<b if ref.start==ref.end else ref.start<b and ref.end>a)


def _full(ref,scope):
    a,b=scope.bounds()
    return _inside(ref,scope) and a<=ref.start and ref.end<=b


def _visible(ref,scope,*,partial_audio=False):
    if _full(ref,scope):return ref
    # Foreground overlap may contribute clipped time if already confirmed, but
    # never offer out-of-range titles/text or new relation decisions.
    if (ref.kind in ('local','archive','phone') or partial_audio and ref.kind=='audio') and _inside(ref,scope):
        return replace(ref,title='跨授权日期边界 · 仅已确认项目时长')
    return None


def _verified_record(db,scope,ref):
    if not _inside(ref,scope) or ref.kind not in ('local','archive','phone') and not _full(ref,scope):
        raise ValueError('来源不在当前授权内。')
    if (ref.key,ref.day) not in _source_keys(db,scope,ref.kind,ref.key):
        raise ValueError("来源已变化或超出当前授权。")
    rec=next(kb.records(db,ref.kind,(ref.day,ref.day),ref.key),None)
    if rec is None or _visible(_event(db,rec),scope)!=ref:
        raise ValueError('来源已修改、删除或过期，请刷新。')
    return rec


def read(db,scope,ref):
    if not _full(ref,scope):
        raise ValueError('来源跨授权日期边界；扩大日期范围后才能核对原文。')
    return _verified_record(db,scope,ref)


def _source_keys(db,scope,source,key=None,*,partial_audio=False):
    """Select primary keys by exact date/UTC overlap before reading any body."""
    a,b=scope.bounds();lo,hi=int(a.timestamp()),int(b.timestamp())
    if source=='notes':
        sql='SELECT id,day FROM notes WHERE day BETWEEN ? AND ?'+(' AND id=?' if key else '')
        for uid,day in db.execute(sql,(scope.first.isoformat(),scope.last.isoformat(),*(key or ()))):
            yield (uid,),day
    elif source in ('local','archive'):
        table='activity_intervals' if source=='local' else 'archive'
        columns='id,day' if source=='local' else 'device,id,day'
        clause=(' AND id=?' if source=='local' else ' AND device=? AND id=?') if key else ''
        for row in db.execute(f'SELECT {columns} FROM {table} WHERE start<? AND end>?'+clause,(hi,lo,*(key or ()))):
            yield tuple(row[:-1]),row[-1]
    else:
        # Only timestamp fields are extracted from JSON here, never the transcript.
        # Stored hub epoch seconds are truncated; exact ISO offsets are decisive.
        import hub
        sql="SELECT uid,day,json_extract(payload,'$.start'),json_extract(payload,'$.end') FROM hub_events WHERE kind=? AND start<=? AND end>=?"+(' AND uid=?' if key else '')
        for uid,day,start,end in db.execute(sql,(source,hi,lo,*(key or ()))):
            x,y=hub.instant(start).astimezone(UTC),hub.instant(end).astimezone(UTC)
            overlap=(a<=x<b if x==y else x<b and y>a)
            if overlap and (source=='phone' or partial_audio and source=='audio' or a<=x and y<=b):yield (uid,),day


def refs(db,scope):
    """Fetch only authorized exact candidates; redact partial foreground references."""
    result=[]; scanned=0; chars=0
    for source in sorted(scope.sources):
        for key,day in _source_keys(db,scope,source):
            scanned+=1
            if scanned>LIMIT:
                raise ValueError('授权范围记录超过 5 万条，请缩小范围。')
            rec=next(kb.records(db,source,(day,day),key),None)
            if rec is None:continue
            chars+=len(rec.title)+len(rec.body)
            if chars>50000000:raise ValueError('授权范围文字超过 5 千万字，请缩小范围。')
            ref=_visible(_event(db,rec),scope)
            if ref is not None:result.append(ref)
    return sorted(result,key=lambda r:(r.start,r.kind,r.key),reverse=True)

def exists(db):
    return db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',('table',TABLE)).fetchone() is not None


def _install_local_update(db):
    # Continue only the same interval, as Tracker does. DELETE and INSERT
    # (including SQLite REPLACE), tag updates, and other sources stay strict.
    db.execute(f'''CREATE TRIGGER {LOCAL_UPDATE} AFTER UPDATE ON activity_intervals
        WHEN NEW.id IS NOT OLD.id OR NEW.day IS NOT OLD.day OR NEW.app IS NOT OLD.app
          OR NEW.start IS NOT OLD.start OR NEW.offset IS NOT OLD.offset OR NEW.end < OLD.end
        BEGIN DELETE FROM {TABLE} WHERE source='local' AND device='' AND uid=OLD.id; END''')


def upgrade_index(db):
    # Upgrade an existing 2.1 index before any collection or pruning.
    if not exists(db) or db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?", (LOCAL_UPDATE,)
    ).fetchone():
        return
    with entities.atomic(db):
        for (uid,) in db.execute(f"SELECT DISTINCT uid FROM {TABLE} WHERE source='local' AND device=''").fetchall():
            day = db.execute('SELECT day FROM activity_intervals WHERE id=?', (uid,)).fetchone()
            rec = next(kb.records(db, 'local', (day[0], day[0]), (uid,)), None) if day else None
            if rec is not None:
                # Do not reattach a relation already stale at upgrade time.
                old = kb.revision(rec)
                db.execute(f"DELETE FROM {TABLE} WHERE source='local' AND device='' AND uid=? AND revision<>?", (uid, old))
                db.execute(f"UPDATE {TABLE} SET revision=? WHERE source='local' AND device='' AND uid=?",
                           (_event(db,rec).revision, uid))
            else:
                db.execute(f"DELETE FROM {TABLE} WHERE source='local' AND device='' AND uid=?", (uid,))
        db.execute(f"UPDATE {TABLE} SET alias='' WHERE entity_id='' AND alias<>''")
        db.execute("DROP TRIGGER IF EXISTS entity_review_v21_activity_intervals_UPDATE")
        _install_local_update(db)


def _init(db):
    if exists(db):
        upgrade_index(db)
        return
    db.execute('''CREATE TABLE entity_review_v21(id TEXT PRIMARY KEY, source TEXT NOT NULL,device TEXT NOT NULL,uid TEXT NOT NULL,revision BLOB NOT NULL,kind TEXT NOT NULL,alias TEXT NOT NULL,marker TEXT NOT NULL,entity_id TEXT NOT NULL,name TEXT NOT NULL, UNIQUE(source,device,uid,kind,marker))''')
    for table,source in (("notes","'notes'"),("activity_intervals","'local'"),("tags","'local'"),("archive","'archive'"),("hub_events","{row}.kind")):
        for action in ('DELETE','UPDATE','INSERT'):
            if table=='activity_intervals' and action=='UPDATE':
                _install_local_update(db)
                continue
            row='NEW' if action=='INSERT' else 'OLD'
            device=row+'.device' if table=='archive' else "''"
            key=row+('.uid' if table=='hub_events' else '.id')
            db.execute(f'''CREATE TRIGGER entity_review_v21_{table}_{action} AFTER {action} ON {table} BEGIN DELETE FROM {TABLE} WHERE source={source.format(row=row)} AND device={device} AND uid={key}; END''')


def _key(ref):
    return (ref.kind,ref.key[0] if ref.kind=='archive' else '',ref.key[-1])


def _rows(db,ref):
    return db.execute(f'SELECT id,kind,alias,marker,entity_id,name FROM {TABLE} WHERE source=? AND device=? AND uid=? AND revision=?',(*_key(ref),ref.revision)).fetchall() if exists(db) else ()


def candidates(db,scope,ref):
    rec=read(db,scope,ref)
    seen={(r[1],r[3]) for r in _rows(db,ref)}
    result=[]
    for kind,alias in entities.suggest(rec):
        # Distinct occurrences of the same literal can be reviewed separately.
        joined=rec.title+'\n'+rec.body
        matches=list(re.finditer(re.escape(alias),joined))[:8]
        if not matches: matches=[None]
        for match in matches:
            pos=match.start() if match else -1
            marker=hashlib.sha256(f'{kind}\0{alias}\0{pos}'.encode()).hexdigest()
            if (kind,marker) in seen:continue
            quote=joined[max(0,pos-25):pos+len(alias)+25] if match else rec.project
            result.append(Candidate(ref,kind,alias,marker,quote))
            if len(result)>=80:return result
    return result


def manual(db,scope,ref,kind,alias):
    read(db,scope,ref)
    alias=entities.label(alias)
    if kind not in entities.KINDS:raise ValueError('关联类型无效。')
    return Candidate(ref,kind,alias,hashlib.sha256(f'manual\0{kind}\0{alias}'.encode()).hexdigest(),'用户手工核对')


def edges(db,scope,records=None):
    result=[]
    for ref in refs(db,scope) if records is None else records:
        _verified_record(db,scope,ref)
        for row in _rows(db,ref):
            eid,kind,alias,marker,node,name=row
            if node:result.append(Edge(eid,ref,kind,alias,marker,node,name))
    return result


def exact_ref(db, scope, kind, key, *, partial_audio=False):
    """A current scoped full-key reference, not a title-based match."""
    if kind not in scope.sources:
        return None
    located = next(_source_keys(db,scope,kind,key,partial_audio=partial_audio),None)
    if located is None or located[0]!=key:
        return None
    rec=next(kb.records(db,kind,(located[1],located[1]),key),None)
    if rec is None:
        return None
    ref=_event(db,rec)
    if kind=='notes' and scope.zone is not None:
        t=datetime.fromisoformat(rec.day+"T"+rec.stamp).replace(tzinfo=scope.zone).astimezone(UTC)
        ref=replace(ref,start=t,end=t)
    return _visible(ref,scope,partial_audio=partial_audio)


def project_edges(db, scope, node=None):
    """Read confirmed project edges only, checking each old version in place."""
    if not exists(db): return ()
    sql=f"""SELECT id,source,device,uid,revision,alias,marker,entity_id,name FROM {TABLE}
            WHERE kind='项目' AND entity_id<>'' AND source IN ({','.join('?' for _ in scope.sources)})"""
    args=tuple(sorted(scope.sources))
    if node is not None:
        sql+=' AND entity_id=?'; args+=(node,)
    cache={}
    result=[]
    for i,(eid,kind,device,uid,revision,alias,marker,entity_id,name) in enumerate(db.execute(sql+' ORDER BY id',args)):
        if i>=LIMIT:raise ValueError('项目关系超过 5 万条，请缩小范围。')
        key=(device,uid) if kind=='archive' else (uid,)
        if (kind,key) not in cache:
            cache[kind,key]=exact_ref(db,scope,kind,key,partial_audio=True)
        ref=cache[kind,key]
        if ref and ref.revision==revision:
            result.append(Edge(eid,ref,'项目',alias,marker,entity_id,name))
    return tuple(result)

def _change(store, operation):
    db=store.db
    if db.in_transaction:raise ValueError('本机事务尚未结束。')
    before=db.serialize()
    try:
        with db:
            _init(db); value=operation(db)
        store.flush()
        return value
    except BaseException:
        # A failed encrypted flush must not leave in-memory phantom links.
        db.rollback(); db.deserialize(before)
        raise


def decide(store,scope,candidate,name=None,entity_id=None):
    """None name means reject. New confirmations never merge by spelling."""
    read(store.db,scope,candidate.ref)
    current=candidates(store.db,scope,candidate.ref)
    if candidate not in current and candidate!=manual(store.db,scope,candidate.ref,candidate.kind,candidate.alias):
        raise ValueError('候选已失效或处理，请刷新。')
    if name is not None:name=entities.label(name)
    if entity_id:
        existing={(e.entity_id,e.kind,e.name) for e in edges(store.db,scope)}
        if (entity_id,candidate.kind,name) not in existing:
            raise ValueError('请从当前授权范围选择同类型已确认实体。')
    node=(entity_id or uuid.uuid4().hex) if name is not None else ''
    def op(db):
        read(db,scope,candidate.ref)
        db.execute(f'INSERT INTO {TABLE} VALUES(?,?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,*_key(candidate.ref),candidate.ref.revision,candidate.kind,candidate.alias if node else '',candidate.marker,node,name or ''))
        return node
    return _change(store,op)


def correct(store,scope,edge,name=None,entity_id=None):
    read(store.db,scope,edge.ref)
    valid=edges(store.db,scope)
    if edge not in valid:raise ValueError('关联已变化。')
    if name is not None:name=entities.label(name)
    if entity_id and not any(e.entity_id==entity_id and e.kind==edge.kind and e.name==name for e in valid):
        raise ValueError('目标实体不在当前范围。')
    def op(db):
        # Correct only the explicitly selected evidence edge; no hidden bulk update.
        if name is None: db.execute(f'DELETE FROM {TABLE} WHERE id=?',(edge.edge_id,))
        else:db.execute(f'UPDATE {TABLE} SET entity_id=?,name=? WHERE id=?',(entity_id or uuid.uuid4().hex,name,edge.edge_id))
    _change(store,op)


def union(intervals):
    out=[]
    for a,b in sorted(intervals):
        if a>=b:continue
        if out and a<=out[-1][1]:out[-1]=(out[-1][0],max(b,out[-1][1]))
        else:out.append((a,b))
    return sum((b-a).total_seconds() for a,b in out)


def trends(db,scope,node,confirmed=None):
    """Only explicit project associations; source identities deduped, no name join."""
    selected={e.ref for e in (edges(db,scope) if confirmed is None else confirmed) if e.kind=='项目' and e.entity_id==node}
    result=[]
    for idx in range((scope.last-scope.first).days+1):
        day=scope.first+timedelta(days=idx); a,b=scope.boundaries(day)
        dayrefs=[r for r in selected if (a<=r.start<b if r.start==r.end else r.start<b and r.end>a)]
        values=foreground_totals((r.kind,max(r.start,a),min(r.end,b)) for r in dayrefs)
        result.append((day,len(dayrefs),*(n/1_000_000 for n in values)))
    return result


def project_history(db,scope,node,confirmed):
    """Only saved events/tasks explicitly backed by current scoped project sources."""
    if 'notes' not in scope.sources:return []
    import event_sources
    selected={(e.ref.kind,e.ref.key) for e in confirmed if e.entity_id==node and e.kind=='项目'}
    allowed={(r.kind,r.key):r for r in refs(db,scope) if _full(r,scope)}
    lines=['关联事件与任务变更（仅有效、授权原件；不按名字推断）']
    for i,row in enumerate(db.execute('SELECT id FROM notes WHERE day BETWEEN ? AND ? AND substr(title,1,?)=?',(scope.first.isoformat(),scope.last.isoformat(),len(event_sources.event.SAVED),event_sources.event.SAVED))):
        if i>=LIMIT:raise ValueError('事件候选过多，请缩小日期范围。')
        saved=event_sources.load(db,row[0])
        if not saved or not saved.refs:continue
        keys={(r.kind,r.key) for r in saved.refs}
        if keys & selected and keys <= allowed.keys() and all(event_sources.resolve(db,r).original for r in saved.refs):
            lines.append(f'{saved.note.day} 关联事件 · {saved.note.title[:80]}')
    a,b=scope.bounds()
    for i,row in enumerate(db.execute('SELECT id FROM notes WHERE substr(title,1,?)=? AND day<=?',(len(memory_tasks.PREFIX),memory_tasks.PREFIX,scope.last.isoformat()))):
        if i>=LIMIT:raise ValueError('任务候选过多，请缩小日期范围。')
        view=memory_tasks.load(db,row[0])
        if not view or not view.task:continue
        for change in memory_tasks.history(db,row[0]):
            # The legacy trend view has no separate checked-fragment text grant.
            if change.draft.segment_origin is not None:continue
            stamp=datetime.fromisoformat(change.stamp).astimezone(UTC)
            keys={(r.kind,r.key) for r in change.draft.refs}
            if a<=stamp<b and keys & selected and keys <= allowed.keys() and all(memory_tasks.resolve(db,r).item is not None for r in change.draft.refs):
                lines.append(f'{stamp.astimezone(scope.zone).date()} {change.action} · {change.draft.title[:80]}')
    return lines[:501]+(['关联历史过多，仅展示前 500 条。'] if len(lines)>501 else [])
