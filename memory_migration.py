"""Versioned, opt-in portable indexes. No settings, credentials, grants or rejected labels."""
from collections import Counter
from dataclasses import replace
from contextlib import closing
import json

import entity_trends as relations
import evidence_migration as evidence
import evidence_report_sources as reports
import knowledge as kb
import memory_tasks as tasks

TASKS = "portable_tasks_v1"
PROJECTS = "portable_projects_v1"
REPORTS = "portable_reports_v1"
SEGMENTS = "portable_segments_v1"
SEGMENT_PROJECTS = "portable_segment_projects_v1"
RETIREMENTS = "portable_segment_revocations_v1"
RETIRE_ACTIVE = "retirement_active"
RETIRED_SKIP = "retired_skip"
COMPONENTS = {"tasks": TASKS, "projects": PROJECTS, "reports": REPORTS, "segments": SEGMENTS,
              "segment_projects": SEGMENT_PROJECTS}
TABLES = dict.fromkeys((*COMPONENTS.values(),RETIREMENTS), 1)
LABELS = {TASKS: "任务及决定", PROJECTS: "项目关系", REPORTS: "报告引用", SEGMENTS: "校对片段",
          SEGMENT_PROJECTS: "片段项目关系", RETIREMENTS: "片段关系撤销标记",
          RETIRE_ACTIVE: "本机同 ID 活动关系将撤销", RETIRED_SKIP: "已退休关系（跳过）"}


def selection(values):
    options = frozenset(values)
    if not options <= COMPONENTS.keys():
        raise ValueError("无效的完整记忆归档选项")
    return options


def version(options):
    return 2 if "segment_projects" in options else 1


def chosen(options):
    tables={COMPONENTS[k] for k in options}
    if "segment_projects" in options:
        tables.add(RETIREMENTS)
    return tables


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _clean_text(s, maxlen=512):
    return isinstance(s, str) and 0 < len(s) <= maxlen and "\0" not in s


def _hash(s):
    return isinstance(s,str) and len(s)==64 and all(ch in "0123456789abcdef" for ch in s)


def _revision(db, source, device, uid):
    """Use the same source version as the relation query, including ongoing PC tracking."""
    keys = (device, uid) if source == "archive" else (uid,)
    record = next(kb.records(db, source, ("0001-01-01","9999-12-31"), keys), None)
    if record is not None:
        return relations._event(db,record).revision.hex()


def _parent(table, row):
    if table in (TASKS,REPORTS):
        return "notes",row[0]
    if table == SEGMENTS:
        return "hub_events",row[0]
    if table == SEGMENT_PROJECTS:
        return "hub_events",row[1]
    _,source,device,uid,*_ = row
    if source == "archive":
        return "archive",device,uid
    return {"local":"activity_intervals","notes":"notes"}.get(source,"hub_events"),uid


def protected_notes(db, incoming):
    """Existing indexed snapshots are indivisible, independent of archive options.

    The ordinary notes section always participates in a restore, even if its
    optional indexes were not selected or are absent from that archive format.
    Read actual destination rows, not only the selection-dependent export,
    including stale indexes that must never be accidentally destroyed.
    """
    conflicts=set()
    for table in ("memory_task_items",reports.TABLE):
        if not exists(db,table):
            continue
        for note in db.execute(f"SELECT n.* FROM notes n JOIN {table} i ON i.note_id=n.id"):
            key=("notes",note[0])
            if key in incoming and tuple(note)!=tuple(incoming[key]):
                conflicts.add(key)
    return conflicts


def _task_rows(db):
    # Iterate the existing table, not snapshots of every note.
    if not tasks._has(db):
        return
    for entry in db.execute("SELECT * FROM memory_task_items"):
        uid=entry[0]
        history=[list(r) for r in db.execute("SELECT * FROM memory_task_history WHERE note_id=? ORDER BY seq",(uid,))]
        yield uid,list(entry),history


def _report_rows(db):
    if exists(db,reports.TABLE):
        yield from map(tuple,db.execute("SELECT note_id,note_revision,payload FROM evidence_report_sources"))


def _project_rows(db, *, confirm_only):
    if not relations.exists(db):
        return
    where = " WHERE kind='项目' AND entity_id<>''" if confirm_only else ""
    for row in db.execute("SELECT * FROM entity_review_v21"+where):
        yield (*row[:4],bytes(row[4]).hex(),*row[5:])


def _replace_task_refs(row, filter_refs, filter_origin=lambda draft:draft):
    uid,item,history=row
    def convert(raw):
        draft=tasks._unpack(raw)
        return tasks._pack(filter_origin(replace(draft,refs=filter_refs(draft.refs))))
    return uid,[*item[:-1],convert(item[-1])],[[*v[:-1],convert(v[-1])] for v in history]


def _replace_report_refs(row, filter_refs):
    dates,kinds,refs=reports.decode_portable(row[2])
    return row[0],row[1],reports.pack_portable(dates,kinds,filter_refs(refs))


def _blocked(ref, ordinary, retained, final, current=None):
    # A target-only lookalike must never rehabilitate an unavailable source;
    # even an identical historical copy on the new device cannot do so.
    key=evidence.source_key(ref)
    def valid(rows):
        source=rows.get(key)
        return (source is not None
                and not (ref.kind=="notes" and source[3].startswith((tasks.DAILY,tasks.PERIOD)))
                and evidence.valid(reports.TABLE,rows,ref))
    return replace(ref,blocked=ref.blocked or not all(map(valid,(ordinary,retained,final)))
                   or (current is not None and key in current and not valid(current)))


def _origin(draft):
    return getattr(draft,"segment_origin",None)


def _portable_origin(db,origin):
    from project_relations import portable_origin
    return portable_origin(db,origin)


def _retired_portable_origin(db,origin):
    """Normalize a retired origin for equality/export only, never for access.

    A source with an unchecked cue has a native transcript hash distinct from
    its reviewed-only portable hash. After revocation the relation resolver
    must refuse it, but an unchanged exact native version still proves the
    portable representation. Keep every other origin field unchanged and
    leave a version we cannot verify untouched (fail-closed conflict).
    """
    import audio_segments as audio
    from project_relations import retired
    if not retired(db,origin[0]):
        return origin
    src=audio.source(db,(origin[1],))
    if src is None or src.revision!=origin[2]:
        return origin
    doc=audio.get(db,src)
    if doc is None or doc.revision!=origin[3]:
        return origin
    checked=tuple(c for c in doc.segments if c.checked)
    if not any((c.start_ms,c.end_ms)==origin[4:6] for c in checked):
        return origin
    return (*origin[:3],audio._hash(audio._encoded(src,checked)),*origin[4:])


def _canonical_origin(db,origin):
    return _portable_origin(db,origin) or _retired_portable_origin(db,origin)


def _block_origin(draft,origin):
    # The legacy whole-audio reference is structural only. A permanently
    # blocked exact segment must never leave an independently readable
    # whole-source reference, even through a generic resolver.
    return replace(draft,segment_origin=origin,segment_blocked=True,
                   refs=tuple(replace(ref,blocked=True) for ref in draft.refs))


def _project_ids(rows):
    return {row[8] for key,row in rows.items() if key[0]==PROJECTS and len(row)>8}


def _has_origin(rows,origin,projects):
    """Match the entire authenticated tuple and all its bundled dependencies."""
    relation_id,uid,source_rev,transcript_rev,_,_,project=origin
    segment=rows.get((SEGMENTS,uid))
    return (rows.get((SEGMENT_PROJECTS,relation_id))==tuple(origin) and
            segment is not None and segment[1:3]==(source_rev,transcript_rev) and
            ("hub_events",uid) in rows and ("media_links",uid) in rows and
            project in projects)


def dependency_order(key):
    # Projects/approved cues must be installed before relation and then task
    # origins. Reports/ordinary source references have no such dependency.
    return {RETIREMENTS:-1,SEGMENT_PROJECTS:1,TASKS:2}.get(key[0],0)


def export(db,ordinary,options,*,freeze):
    # Precompute the optional, actually selected parent rows. Don't infer
    # availability from a destination or source DB relationship not in this pack.
    dependencies={}
    if "projects" in options:
        for row in _project_rows(db,confirm_only=True):
            if _parent(PROJECTS,row) in ordinary and _revision(db,*row[1:4])==row[4]:
                dependencies[(PROJECTS,row[0])]=row
    if "segments" in options:
        from audio_segments import export_rows
        for row in export_rows(db):
            dependencies[(SEGMENTS,row[0])]=tuple(row)
    if "segment_projects" in options:
        from project_relations import export_rows, retire_rows
        # Opaque random IDs only, and only with this explicit component.
        # These are revocations, not source records; they have no date/parent.
        for row in retire_rows(db,include_inferred=freeze):
            dependencies[(RETIREMENTS,row[0])]=tuple(row)
        for row in export_rows(db):
            dependencies[(SEGMENT_PROJECTS,row[0])]=tuple(row)
    yield from dependencies.items()
    # Only dependency/source records are needed; avoid copying the entire
    # ordinary archive for packs without a task origin.
    from collections import ChainMap
    selected=ChainMap(dependencies,ordinary)
    project_ids=_project_ids(dependencies)
    portable_cache={}
    retired_cache={}
    def blocked_version(origin):
        if origin not in retired_cache:
            retired_cache[origin]=_retired_portable_origin(db,origin)
        return retired_cache[origin]
    def pack_origin(draft):
        origin=_origin(draft)
        if origin is None:
            return draft
        if draft.segment_blocked:
            return _block_origin(draft,blocked_version(origin))
        if origin not in portable_cache:
            portable_cache[origin]=_portable_origin(db,origin)
        portable=portable_cache[origin]
        if (portable and _has_origin(selected,portable,project_ids)
                and not any(ref.blocked for ref in draft.refs)):
            return replace(draft,segment_origin=portable)
        return _block_origin(draft,portable or blocked_version(origin))

    if "tasks" in options:
        for row in _task_rows(db):
            uid=row[0]
            view=tasks.load(db,uid)
            if view and view.task and tasks.history(db,uid):
                if freeze:
                    row=_replace_task_refs(row,lambda refs:tuple(_blocked(r,ordinary,ordinary,ordinary) for r in refs),pack_origin)
                yield (TASKS,uid),row
    if "reports" in options:
        for row in _report_rows(db):
            note=ordinary.get(_parent(REPORTS,row))
            if note and note[3].startswith(reports.PREFIX) and reports._hash(note)==row[1]:
                filter_refs=(lambda refs:tuple(_blocked(r,ordinary,ordinary,ordinary) for r in refs)) if freeze else tuple
                yield (REPORTS,row[0]),_replace_report_refs(row,filter_refs)


def _validate(table,row,previous):
    if table==RETIREMENTS:
        from project_relations import validate_retired
        validate_retired(row)
        return
    if len(row)!={TASKS:3,PROJECTS:10,REPORTS:3,SEGMENTS:4,SEGMENT_PROJECTS:7}[table] or not _clean_text(row[0]):
        raise ValueError("无效的完整记忆身份")
    parent=_parent(table,row)
    if parent not in previous:
        raise ValueError("完整记忆索引缺少原始条目")
    origin=previous[parent]
    if table==TASKS:
        uid,item,history=row
        n,kind,state,rev,note_revision,payload=item
        if (n!=uid or kind not in tasks.STATES or state not in tasks.STATES[kind]
                or type(rev) is not int or not 1<=rev<=tasks.MAX_HISTORY
                or len(history)!=rev or tasks._fingerprint(origin)!=note_revision
                or not origin[3].startswith(tasks.PREFIX)
                or any(len(v)!=6 or v[0]!=uid or type(v[1]) is not int or v[1]!=i
                       for i,v in enumerate(history,1))):
            raise ValueError("任务快照或版本历史已变化")
        task=tasks.Task(uid,origin[1],kind,state,rev,tasks._unpack(payload))
        if origin[3]!=tasks.PREFIX+task.draft.title or origin[4]!=tasks.render(task):
            raise ValueError("任务笔记与索引版本不匹配")
        for version in history:
            tasks._unpack(version[-1])
    elif table==PROJECTS:
        _,source,device,uid,revision,kind,alias,marker,identity,name=row
        if (source not in kb.SOURCES or not _clean_text(uid) or
                (not _clean_text(device) if source=="archive" else device!="")
                or not _hash(revision) or kind!="项目" or not _hash(marker)
                or not _clean_text(identity,128)
                or relations.entities.label(alias)!=alias or relations.entities.label(name)!=name):
            raise ValueError("项目关系格式无效")
    elif table==REPORTS:
        if not origin[3].startswith(reports.PREFIX) or reports._hash(origin)!=row[1]:
            raise ValueError("报告快照版本不匹配")
        reports.decode_portable(row[2])
    elif table==SEGMENT_PROJECTS:
        from project_relations import validate_row
        validate_row(row)
    else:
        from audio_segments import validate_row
        validate_row(row)


def _without_block(refs):
    return tuple(replace(ref,blocked=False) for ref in refs)


def _same_task(db,a,b):
    cache={}
    def canonical(draft):
        origin=_origin(draft)
        if origin is None:
            return draft
        if origin not in cache:
            cache[origin]=_canonical_origin(db,origin)
        return replace(draft,segment_origin=cache[origin],segment_blocked=False)
    return _replace_task_refs(a,_without_block,canonical)==_replace_task_refs(b,_without_block,canonical)


def _same_report(a,b):
    return _replace_report_refs(a,_without_block)==_replace_report_refs(b,_without_block)


def install(db,table,row):
    """Install only into a transaction controlled by the complete restore."""
    if table==RETIREMENTS:
        from project_relations import retire_row
        retire_row(db,row)
    elif table==TASKS:
        uid,item,history=row
        draft=tasks._unpack(item[-1])
        origin=_origin(draft)
        if origin is not None and not draft.segment_blocked:
            from project_relations import native_origin
            if native_origin(db,origin)!=origin or any(ref.blocked for ref in draft.refs):
                raise ValueError("任务的片段项目来源已变化")
        tasks._ensure(db)
        db.execute("INSERT OR REPLACE INTO memory_task_items VALUES (?,?,?,?,?,?)",item)
        db.execute("DELETE FROM memory_task_history WHERE note_id=?",(uid,))
        db.executemany("INSERT INTO memory_task_history VALUES (?,?,?,?,?,?)",history)
        if not tasks.history(db,uid):
            raise ValueError("任务或决定历史不可核验")
    elif table==PROJECTS:
        if _revision(db,*row[1:4])!=row[4]:
            raise ValueError("项目原始来源已变化")
        relations._init(db)
        db.execute("INSERT INTO entity_review_v21 VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (*row[:4],bytes.fromhex(row[4]),*row[5:]))
    elif table==REPORTS:
        reports.install_portable(db,row)
    elif table==SEGMENTS:
        from audio_segments import restore_row
        if not restore_row(db,row) and not _same_segment(db,row):
            raise ValueError("校对片段原件已变化")
    elif table==SEGMENT_PROJECTS:
        from project_relations import restore_row, classify_row
        if not restore_row(db,row) and classify_row(db,row)!="same":
            raise ValueError("片段项目关系已变化")


def _same_segment(db,row):
    from audio_segments import classify_row
    return classify_row(db,row)=="same"


def stage(db,current,previous,retained,options,merge):
    """Preview via an isolated copy; return a restore plan with dependency checks.

    Never rely on a target-side match when the archive did not include the exact
    original or policy excluded it. Keep missing task/report citations blocked.
    """
    import sqlite3
    selected=chosen(options)
    incoming={k:r for k,r in previous.items() if k[0] in selected}
    if not incoming:
        return dict(retained),0,0,0,()
    final=evidence._projected(current,retained)
    output=dict(retained)
    conflicts=expired=unavailable=0
    counts=Counter()
    archive_projects=_project_ids(previous)
    restored_projects=None
    retiring_ids=set()
    with closing(sqlite3.connect(":memory:")) as shadow:
        shadow.row_factory=sqlite3.Row
        shadow.deserialize(db.serialize())
        shadow.execute("PRAGMA temp_store=MEMORY")
        shadow.execute("PRAGMA trusted_schema=OFF")
        merge(shadow,current,retained)
        shadow.execute("BEGIN")
        existing_tasks={r[0]:r for r in _task_rows(db)} if "tasks" in options else {}
        existing_reports={r[0]:r for r in _report_rows(db)} if "reports" in options else {}
        existing_projects={r[0]:r for r in _project_rows(db,confirm_only=False)} if "projects" in options else {}
        markers={(*r[1:4],r[5],r[7]):r for r in existing_projects.values()}
        for key,row in sorted(incoming.items(),key=lambda item: dependency_order(item[0])):
            table,uid=key
            _validate(table,row,previous)
            if table==RETIREMENTS:
                # Revocation wins over an identical active ID, but cannot
                # delete its raw source, private task, or a new relation ID.
                counts[RETIREMENTS]+=1
                if (SEGMENT_PROJECTS,uid) in current:
                    counts[RETIRE_ACTIVE]+=1
                if current.get(key)!=row:
                    install(shadow,table,row)
                # Only authenticated, explicitly selected archive markers count.
                # A removal caused by ordinary merge is not equivalent.
                retiring_ids.add(uid)
                output[key]=row
                continue
            parent=_parent(table,row)
            if parent not in retained:
                expired+=1
                continue
            counts[table]+=1
            if table in (TASKS,REPORTS) and parent in current and current[parent]!=previous[parent]:
                conflicts+=1
                continue
            if table==TASKS:
                if restored_projects is None:
                    restored_projects=_project_ids(output)
                old=existing_tasks.get(uid)
                if old and not _same_task(db,old,row):
                    conflicts+=1
                    continue
                # Non-revivable flags are monotone across repeated restores.
                old_refs=set()
                old_origins=set()
                if old:
                    for raw in (old[1][-1],*(v[-1] for v in old[2])):
                        draft=tasks._unpack(raw)
                        old_refs.update(replace(r,blocked=False) for r in draft.refs if r.blocked)
                        if _origin(draft) is not None and draft.segment_blocked:
                            if not old_origins:
                                old_origins.add(_canonical_origin(db,draft.segment_origin))
                blocked_refs=set()
                blocked_origins=set()
                native_cache={}
                def restore_origin(draft):
                    origin=_origin(draft)
                    if origin is None:
                        return draft
                    # The source tuple has to occur verbatim in the authenticated
                    # archive AND the dependency-checked restore output. A local
                    # lookalike, even with the same hub UID, is insufficient.
                    from project_relations import native_origin
                    if (not draft.segment_blocked and origin not in old_origins
                            and not any(ref.blocked for ref in draft.refs)
                            and _has_origin(previous,origin,archive_projects) and _has_origin(output,origin,restored_projects)):
                        if origin not in native_cache:
                            native_cache[origin]=native_origin(shadow,origin)
                        if native_cache[origin] is not None:
                            return replace(draft,segment_origin=native_cache[origin])
                    blocked_origins.add(origin)
                    result=_block_origin(draft,origin)
                    blocked_refs.update(result.refs)
                    return result
                def change(refs):
                    result=tuple(replace(r,blocked=True) if replace(r,blocked=False) in old_refs else
                                 _blocked(r,previous,retained,final,current) for r in refs)
                    blocked_refs.update(r for r in result if r.blocked)
                    return result
                ready=_replace_task_refs(row,change,restore_origin)
                unavailable+=len(blocked_refs)+len(blocked_origins)
            elif table==REPORTS:
                old=existing_reports.get(uid)
                if old and not _same_report(old,row):
                    conflicts+=1
                    continue
                before=reports.decode_portable(old[2])[2] if old else ()
                older={replace(r,blocked=False) for r in before if r.blocked}
                def change(refs):
                    return tuple(replace(r,blocked=True) if replace(r,blocked=False) in older else
                                 _blocked(r,previous,retained,final,current) for r in refs)
                ready=_replace_report_refs(row,change)
                unavailable+=sum(r.blocked for r in reports.decode_portable(ready[2])[2])
            elif table==PROJECTS:
                old=existing_projects.get(uid)
                marker=(*row[1:4],row[5],row[7])
                # Check the target before ordinary record replacement can fire cleanup triggers.
                if old is not None and old!=row or marker in markers and markers[marker]!=row:
                    conflicts+=1
                    continue
                if (_revision(shadow,*row[1:4])!=row[4]
                        or parent in current and _revision(db,*row[1:4])!=row[4]):
                    unavailable+=1
                    continue
                markers[marker]=row
                ready=row
            elif table==SEGMENT_PROJECTS:
                from project_relations import classify_row, retired
                if retired(db,uid) or retired(shadow,uid):
                    # Normally the common startup migration already persisted
                    # this ID. Also materialize a legacy inference encountered
                    # here, so a later task deletion cannot erase that evidence.
                    marker=(RETIREMENTS,uid)
                    if marker not in current and marker not in output:
                        install(shadow,RETIREMENTS,(uid,))
                        output[marker]=(uid,)
                        counts[RETIREMENTS]+=1
                    counts[RETIRED_SKIP]+=1
                    unavailable+=1
                    continue
                # Never reconnect from target-only matches: the archive must
                # have actually provided all required original/index versions.
                if (("media_links",row[1]) not in retained
                        or (SEGMENTS,row[1]) not in output
                        or not any(k[0]==PROJECTS and r[8]==row[6] for k,r in output.items())):
                    unavailable+=1
                    continue
                # Keep original same-ID and unrelated tuple conflicts; the
                # shadow must still accept the new row after explicit retirement.
                original=classify_row(db,row,retiring_ids=retiring_ids)
                state=classify_row(shadow,row)
                if "retired" in (original,state):
                    counts[RETIRED_SKIP]+=1
                    unavailable+=1
                    continue
                if "conflict" in (original,state):
                    conflicts+=1
                    continue
                if state=="missing":
                    unavailable+=1
                    continue
                ready=row
            else:
                from audio_segments import classify_row
                # An exact archive link is mandatory, even if the target has the media.
                media_key=("media_links",uid)
                if media_key not in retained or media_key not in previous:
                    unavailable+=1
                    continue
                original=classify_row(db,row)
                state=classify_row(shadow,row)
                if "conflict" in (original,state):
                    conflicts+=1
                    continue
                if state=="missing":
                    unavailable+=1
                    continue
                ready=row
            if current.get(key)!=ready:
                install(shadow,table,ready)
            output[key]=ready
    return output,conflicts,expired,unavailable,tuple((LABELS[k],n) for k,n in counts.items())


def archived_options(value,*,version=1):
    if not isinstance(value,dict) or set(value)!={"version","owner","components"}:
        raise ValueError("无效的完整记忆归档头")
    if type(value["version"]) is not int or value["version"]!=version or not _clean_text(value["owner"]):
        raise ValueError("不支持的完整记忆归档版本")
    components=selection(value["components"])
    if (not components or sorted(components)!=value["components"] or
            version != (2 if "segment_projects" in components else 1)):
        raise ValueError("归档分项不受支持")
    return components
