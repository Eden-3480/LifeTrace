"""Explicit project links for exact checked timed audio versions; no auto-association."""
from collections import Counter
import re
import uuid
from datetime import timedelta

import audio_segments as audio
import entity_trends as trend

TABLE='project_segment_relations'
RETIRED='project_segment_retired'
DELETE_MARKER='project_segment_retire_delete'
INSERT_GUARD='project_segment_retire_insert'
UPDATE_GUARD='project_segment_retire_update'
LIMIT=50000
_HEX=re.compile(r'[a-f0-9]{64}')
_ID=re.compile(r'[a-f0-9]{32}')


def _exists(db):
    return db.execute('SELECT 1 FROM sqlite_schema WHERE type=? AND name=?',('table',TABLE)).fetchone() is not None


def _retired_exists(db):
    return db.execute('SELECT 1 FROM sqlite_schema WHERE type=? AND name=?',('table',RETIRED)).fetchone() is not None


def validate_retired(row):
    if not isinstance(row,(tuple,list)) or len(row)!=1 or not isinstance(row[0],str) or not _ID.fullmatch(row[0]):
        raise ValueError('无效的片段项目退休标识。')
    return tuple(row)


def _init_retired(db):
    db.execute(f'CREATE TABLE IF NOT EXISTS {RETIRED}(id TEXT PRIMARY KEY NOT NULL)')
    if not _exists(db):return
    db.execute(f'''CREATE TRIGGER IF NOT EXISTS {DELETE_MARKER} AFTER DELETE ON {TABLE}
        BEGIN INSERT OR IGNORE INTO {RETIRED}(id) VALUES(OLD.id); END''')
    db.execute(f'''CREATE TRIGGER IF NOT EXISTS {INSERT_GUARD} BEFORE INSERT ON {TABLE}
        WHEN EXISTS(SELECT 1 FROM {RETIRED} WHERE id=NEW.id)
             OR EXISTS(SELECT 1 FROM {TABLE} WHERE id=NEW.id OR
                (uid=NEW.uid AND source_revision=NEW.source_revision AND transcript_revision=NEW.transcript_revision
                 AND start_ms=NEW.start_ms AND end_ms=NEW.end_ms AND project=NEW.project))
        BEGIN SELECT RAISE(ABORT,'retired or duplicate project segment identity'); END''')
    db.execute(f'''CREATE TRIGGER IF NOT EXISTS {UPDATE_GUARD} BEFORE UPDATE ON {TABLE}
        WHEN OLD.id IS NOT NEW.id OR OLD.uid IS NOT NEW.uid OR OLD.source_revision IS NOT NEW.source_revision
          OR OLD.transcript_revision IS NOT NEW.transcript_revision OR OLD.start_ms IS NOT NEW.start_ms
          OR OLD.end_ms IS NOT NEW.end_ms OR OLD.project IS NOT NEW.project
        BEGIN SELECT RAISE(ABORT,'immutable project segment identity'); END''')


def _stored(db,id):
    return bool(_retired_exists(db) and db.execute(f'SELECT 1 FROM {RETIRED} WHERE id=?',(id,)).fetchone())


def _active(db,id):
    row=db.execute(f'SELECT * FROM {TABLE} WHERE id=?',(id,)).fetchone() if _exists(db) else None
    return tuple(row) if row else None


def _legacy_origins(db,id=None):
    # Old v3 tasks created only from live relations can prove a prior ID. An
    # already blocked partial-archive task does NOT prove that ID was revoked.
    result=set()
    for table in ('memory_task_items','memory_task_history'):
        if not db.execute('SELECT 1 FROM sqlite_schema WHERE type=? AND name=?',('table',table)).fetchone():continue
        sql=f"SELECT DISTINCT CASE WHEN json_valid(payload) THEN json_extract(payload,'$.segment_origin[0]') END FROM {table} WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.version')=3 AND json_extract(payload,'$.segment_blocked')=0 ELSE 0 END"
        params=()
        if id is not None:
            sql+=" AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.segment_origin[0]')=? ELSE 0 END";params=(id,)
        for value, in db.execute(sql,params):
            if isinstance(value,str) and _ID.fullmatch(value):result.add(value)
    return result


def retired(db,id):
    (id,)=validate_retired((id,))
    if _stored(db,id):return True
    active=_active(db,id)
    if active is not None:
        return not _valid(db,_ref(active)) or active[-1] not in _names(db)
    return bool(_legacy_origins(db,id))


def retire_rows(db,*,include_inferred=True):
    ids={id for id, in db.execute(f'SELECT id FROM {RETIRED}')} if _retired_exists(db) else set()
    if include_inferred:
        active={}
        if _exists(db):
            active={r[0]:tuple(r) for r in db.execute(f'SELECT * FROM {TABLE}')}
            names=_names(db)
            ids.update(id for id,r in active.items() if r[-1] not in names or not _valid(db,_ref(r)))
        ids.update(_legacy_origins(db)-active.keys())
    return tuple((id,) for id in sorted(ids))


def retire_row(db,row):
    """Caller transaction: authenticated retirement wins for the same old ID."""
    if not db.in_transaction:raise ValueError('片段关系退休必须在事务中执行。')
    (id,)=validate_retired(row)
    _init_retired(db)
    changed=bool(db.execute(f'INSERT OR IGNORE INTO {RETIRED} VALUES(?)',(id,)).rowcount)
    if _exists(db):changed=bool(db.execute(f'DELETE FROM {TABLE} WHERE id=?',(id,)).rowcount) or changed
    return changed


def upgrade_index(db):
    """Install retirement guards before retention, collection or task deletion."""
    if not _exists(db) and not _retired_exists(db) and not _legacy_origins(db):return
    def apply():
        _init_retired(db)
        for row in retire_rows(db):
            if not _stored(db,row[0]) or _active(db,row[0]) is not None:retire_row(db,row)
    if db.in_transaction:apply()
    else:
        with db:
            db.execute('BEGIN IMMEDIATE')
            apply()


def _init(db):
    db.execute(f'''CREATE TABLE IF NOT EXISTS {TABLE} (
       id TEXT PRIMARY KEY, uid TEXT NOT NULL, source_revision TEXT NOT NULL,
       transcript_revision TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
       project TEXT NOT NULL, UNIQUE(uid,source_revision,transcript_revision,start_ms,end_ms,project))''')
    for action in ('DELETE','UPDATE'):
        where='' if action=='DELETE' else 'WHEN OLD.uid IS NOT NEW.uid OR OLD.source_revision IS NOT NEW.source_revision OR OLD.revision IS NOT NEW.revision'
        db.execute(f'''CREATE TRIGGER IF NOT EXISTS project_segment_transcript_{action} AFTER {action}
            ON audio_segment_sets {where} BEGIN DELETE FROM {TABLE} WHERE uid=OLD.uid; END''')
    # The ordinary project relation is the stable independently confirmed identity.
    for action in ('DELETE','UPDATE'):
        db.execute(f'''CREATE TRIGGER IF NOT EXISTS project_segment_anchor_{action} AFTER {action}
            ON {trend.TABLE} WHEN OLD.kind='项目' AND OLD.entity_id<>'' AND NOT EXISTS
            (SELECT 1 FROM {trend.TABLE} WHERE kind='项目' AND entity_id=OLD.entity_id)
            BEGIN DELETE FROM {TABLE} WHERE project=OLD.entity_id; END''')
    _init_retired(db)


def _names(db):
    if not trend.exists(db):return {}
    names={}
    for i,(project,name) in enumerate(db.execute(f"SELECT DISTINCT entity_id,name FROM {trend.TABLE} WHERE kind='项目' AND entity_id<>'' ORDER BY entity_id,name")):
        if i>=LIMIT:raise ValueError('项目关系超过上限。')
        names.setdefault(project,set()).add(name)
    return {k:' / '.join(sorted(v))[:100] for k,v in names.items()}


def choices(db):
    names=_names(db)
    counts=Counter(names.values())
    return tuple((k,name+(f' · {k[:8]}' if counts[name]>1 else '')) for k,name in sorted(names.items(),key=lambda p:(p[1],p[0])))


def _ref(row):return audio.SegmentRef((row[1],),row[2],row[3],row[4],row[5])


def _valid(db,ref):
    if not isinstance(ref,audio.SegmentRef):return False
    if hasattr(audio,'validate_ref'):
        try:return audio.validate_ref(db,ref)
        except (ValueError,TypeError,KeyError,OverflowError):return False
    src=audio.source(db,ref.key)
    if not src or src.revision!=ref.source_revision:return False
    trans=audio.get(db,src)
    return bool(trans and trans.revision==ref.transcript_revision and any(s.checked and s.start_ms==ref.start_ms and s.end_ms==ref.end_ms for s in trans.segments))


def validate_row(row):
    if not isinstance(row,(tuple,list)) or len(row)!=7:raise ValueError('无效片段项目关系。')
    r=tuple(row)
    if (not isinstance(r[0],str) or not _ID.fullmatch(r[0]) or any(not isinstance(x,str) or not _HEX.fullmatch(x) for x in r[1:4])
        or type(r[4]) is not int or type(r[5]) is not int or not 0<=r[4]<r[5]<=audio.MAX_MS
        or not isinstance(r[6],str) or not _ID.fullmatch(r[6])):raise ValueError('无效片段项目关系。')
    return r


def _logical(db,row):
    if not _exists(db):return None
    return db.execute(f'SELECT * FROM {TABLE} WHERE uid=? AND source_revision=? AND transcript_revision=? AND start_ms=? AND end_ms=? AND project=?',row[1:]).fetchone()


def _native_row(db,row):
    if _valid(db,_ref(row)):return row
    src=audio.source(db,(row[1],))
    if not src or src.revision!=row[2]:return None
    doc=audio.get(db,src)
    if doc is None:return None
    checked=tuple(c for c in doc.segments if c.checked)
    if not checked or audio._hash(audio._encoded(src,checked))!=row[3]:return None
    native=(*row[:3],doc.revision,*row[4:])
    return native if _valid(db,_ref(native)) else None


def classify_row(db,row,*,retiring_ids=()):
    """Classify against local rows; only a planned retirement can clear a tuple collision."""
    row=validate_row(row)
    if retired(db,row[0]):return 'retired'
    row=_native_row(db,row)
    if row is None or row[-1] not in _names(db):return 'missing'
    if _exists(db):
        same_id=db.execute(f'SELECT * FROM {TABLE} WHERE id=?',(row[0],)).fetchone()
        if same_id:return 'same' if tuple(same_id)==row else 'conflict'
    other=_logical(db,row)
    return 'conflict' if other is not None and other[0] not in retiring_ids else 'new'


def restore_row(db,row):
    state=classify_row(db,row)
    if state=='same':return False
    if state!='new':raise ValueError('片段关系已退休、来源缺失或冲突。')
    _init(db)
    db.execute(f'INSERT INTO {TABLE} VALUES(?,?,?,?,?,?,?)',_native_row(db,tuple(row)))
    return True


def export_rows(db):
    if not _exists(db):return ()
    portable={r[0]:r[2] for r in audio.export_rows(db)}
    return tuple((*r[:3],portable[r[1]],*r[4:]) for r in db.execute(f'SELECT * FROM {TABLE} ORDER BY id') if r[1] in portable and classify_row(db,tuple(r))=='same')


def _write(store,op):
    db=store.db
    if db.in_transaction:raise ValueError('本机事务尚未结束。')
    existed=_exists(db);retired_existed=_retired_exists(db)
    before=tuple(tuple(r) for r in db.execute(f"SELECT * FROM {TABLE}")) if existed else ()
    retired_before=retire_rows(db,include_inferred=False)
    guards=(DELETE_MARKER,INSERT_GUARD,UPDATE_GUARD)
    prior_guards={name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='trigger'") if name in guards}
    checkpoint_clean=getattr(store,"checkpoint",None)==db.total_changes
    initial_changes=db.total_changes
    initial_schema=db.execute("PRAGMA schema_version").fetchone()[0]
    committed=False
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            if not retired_existed or existed and DELETE_MARKER not in prior_guards:upgrade_index(db)
            result=op(db)
        committed=True
        schema_changed=db.execute("PRAGMA schema_version").fetchone()[0]!=initial_schema
        if schema_changed and hasattr(store,"checkpoint"):store.checkpoint=-1
        if result or db.total_changes!=initial_changes or schema_changed:store.flush()
        return result
    except BaseException:
        db.rollback()
        if committed:
            # Flush is outside the transaction; compensate this index without
            # accidentally retiring live rows during a failed local write.
            with db:
                db.execute('BEGIN IMMEDIATE')
                for name in guards:db.execute(f'DROP TRIGGER IF EXISTS {name}')
                if existed:
                    db.execute(f'DELETE FROM {TABLE}')
                    db.executemany(f'INSERT INTO {TABLE} VALUES(?,?,?,?,?,?,?)',before)
                elif _exists(db):
                    for action in ('DELETE','UPDATE'):
                        db.execute(f'DROP TRIGGER IF EXISTS project_segment_transcript_{action}')
                        db.execute(f'DROP TRIGGER IF EXISTS project_segment_anchor_{action}')
                    db.execute(f'DROP TABLE {TABLE}')
                if retired_existed:
                    db.execute(f'DELETE FROM {RETIRED}')
                    db.executemany(f'INSERT INTO {RETIRED} VALUES(?)',retired_before)
                elif _retired_exists(db):db.execute(f'DROP TABLE {RETIRED}')
                if prior_guards:
                    _init_retired(db)
                    for name in set(guards)-prior_guards:db.execute(f'DROP TRIGGER IF EXISTS {name}')
        if checkpoint_clean:store.checkpoint=db.total_changes
        raise


def associate(store,project_id,ref):
    if not _valid(store.db,ref):raise ValueError('仅能关联当前已校对片段。')
    row=(uuid.uuid4().hex,ref.key[0],ref.source_revision,ref.transcript_revision,ref.start_ms,ref.end_ms,project_id)
    row=validate_row(row)
    return _write(store,lambda db:False if _logical(db,row) and project_id in _names(db) else restore_row(db,row))


def disassociate(store,project_id,ref):
    if not _valid(store.db,ref):raise ValueError('当前片段版本已改变。')
    def op(db):
        if not _exists(db):return False
        return bool(db.execute(f'DELETE FROM {TABLE} WHERE uid=? AND source_revision=? AND transcript_revision=? AND start_ms=? AND end_ms=? AND project=?',(*ref.key,ref.source_revision,ref.transcript_revision,ref.start_ms,ref.end_ms,project_id)).rowcount)
    return _write(store,op)


def associations(db,ref):
    if not _exists(db) or not _valid(db,ref):return ()
    names=_names(db)
    return tuple(p for rid,p in db.execute(f'SELECT id,project FROM {TABLE} WHERE uid=? AND source_revision=? AND transcript_revision=? AND start_ms=? AND end_ms=? ORDER BY project',(*ref.key,ref.source_revision,ref.transcript_revision,ref.start_ms,ref.end_ms)) if p in names and not _stored(db,rid))


def scoped(db,scope,project_id=None):
    """Only exact confirmed versions overlapping the authorized half-open range."""
    if 'audio' not in scope.sources or not _exists(db):return ()
    lo,hi=scope.bounds();names=_names(db);out=[]
    sql=f'SELECT * FROM {TABLE}'+(' WHERE project=?' if project_id else '')+' ORDER BY id'
    for i,row in enumerate(db.execute(sql,(project_id,) if project_id else ())):
        if i>=LIMIT:raise ValueError('片段关系超过上限。')
        if row[-1] not in names or _stored(db,row[0]):continue
        ref=_ref(row);src=audio.source(db,ref.key)
        if not src or src.revision!=ref.source_revision:continue
        a=src.start+timedelta(milliseconds=ref.start_ms);b=src.start+timedelta(milliseconds=ref.end_ms)
        if a<hi and b>lo and _valid(db,ref):out.append((tuple(row),src,a,b,names[row[-1]]))
    return tuple(out)


def current_origin(db,row):
    """An exact native confirmed relation, never a portable or logical fallback."""
    row=validate_row(row)
    if not _exists(db) or _stored(db,row[0]):return None
    current=db.execute(f"SELECT * FROM {TABLE} WHERE id=?",(row[0],)).fetchone()
    if current is None or tuple(current)!=row or row[-1] not in _names(db) or not _valid(db,_ref(row)):
        return None
    return row


def read_origin(db,row,lo=None,hi=None):
    row=current_origin(db,row)
    if row is None:return None
    src=audio.source(db,(row[1],))
    a=src.start+timedelta(milliseconds=row[4]);b=src.start+timedelta(milliseconds=row[5])
    if lo is not None and (a<lo or b>hi):return None
    return audio.read(db,_ref(row),a,b,audio_allowed=True,text_allowed=True)


def native_origin(db,origin):
    """Archive-only verified native mapping of exact relation ID and approved cue."""
    origin=validate_row(origin)
    native=_native_row(db,origin)
    return current_origin(db,native) if native is not None else None


def portable_origin(db,origin):
    current=native_origin(db,origin)
    if current is None:return None
    src=audio.source(db,(current[1],))
    doc=audio.get(db,src)
    checked=tuple(c for c in doc.segments if c.checked)
    portable=audio._hash(audio._encoded(src,checked))
    return (*current[:3],portable,*current[4:])
