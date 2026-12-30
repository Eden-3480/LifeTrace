"""Deterministic project memory from explicitly confirmed, scoped evidence.

The local view and the bounded MCP adapter use this single read-only query.
Row keys, fingerprints and native clip references are internal, never wire IDs.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import sqlite3

import cross_review as review
import entity_trends as trend
import project_relations as links
import event_sources
import memory_tasks
import review_sources
from memory_digest import ACTION
from review_stats import foreground_totals

UTC = timezone.utc
MAX_DAYS = 90
MAX_PROJECTS = 1000
MAX_ORIGINALS = 4000
MAX_ROWS = 6000
MAX_HISTORY_ROWS = 20000
MAX_TEXT = 4_000_000
STAT_NAMES = ("computer_seconds", "phone_seconds", "overlap_seconds", "combined_seconds", "audio_seconds")


# Structured identifiers never enter the wire view. Also remove clearly
# recognized paths and credentials from the bounded literal excerpts.
_PATH=re.compile(r"(?i)(?<!\w)(?:file://|[a-z]:[\\/]|\\\\|/(?:home|Users|tmp|mnt|var)/)[^\r\n，。；！？]*")
_SECRET=re.compile(r"(?i)(?:\b(?:api[-_ ]?key|bearer|access[-_ ]?token|password|secret|token)\b|口令|密码|令牌|密钥)"
                   r"(?:\s*[:=：]\s*|\s+)[^\r\n，。；！？]+")
_IDENTIFIER=re.compile(r"(?i)\b(?:[a-f0-9]{32,64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|"
                       r"(?:ghp_|github_pat_|sk-)[A-Za-z0-9_-]{8,})\b")


def public_text(text):
    return _IDENTIFIER.sub("[已隐藏]",_SECRET.sub("[已隐藏]",_PATH.sub("[已隐藏路径]",text)))


@dataclass(frozen=True)
class Row:
    key: tuple
    category: str
    source: str
    start: datetime
    end: datetime
    title: str = ""
    excerpt: str = ""
    clipped: bool = False
    details: tuple = ()
    proof: str = ""
    clip: object = None
    support: tuple = ()
    segment_origin: tuple | None = None

    def public(self):
        """Only bounded facts, never source keys, row IDs or revisions."""
        return dict(category=self.category, source=self.source, start=self.start.isoformat(),
                    end=self.end.isoformat(), title=public_text(self.title), excerpt=public_text(self.excerpt),
                    clipped=self.clipped, citations=len(self.support), **dict(self.details))


@dataclass(frozen=True)
class Result:
    scope: trend.Scope
    project: str
    label: str
    rows: tuple
    totals: dict
    days: dict
    source_count: int
    history_status: str

    @property
    def version(self):
        return _version(self.project,self.label,self.history_status,self.totals,self.days,
                        tuple((row.key,row.proof) for row in self.rows))


def _version(*parts):
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()


def _span(ref,lo,hi):
    return max(lo,ref.start),min(hi,ref.end)


def _segment_service():
    # Optional only in the intermediate parallel worktree. In the integrated
    # build this is the real B service. No fallback guesses text or timestamps.
    try:
        import audio_segments
    except ModuleNotFoundError as exc:
        if exc.name != "audio_segments":
            raise
        return None
    return audio_segments


def _bounds(scope):
    if not isinstance(scope,trend.Scope) or not 0 <= (scope.last-scope.first).days < MAX_DAYS:
        raise ValueError(f"请选择最多 {MAX_DAYS} 天的项目回顾范围。")
    return scope.bounds()


def projects(db,scope):
    """Grant choices come only from verified relations in the chosen scope."""
    _bounds(scope)
    names={}
    for edge in trend.project_edges(db,scope):
        # Do not use partial audio alone to derive a grant label.
        if edge.ref.kind=="audio" and not trend._full(edge.ref,scope):
            continue
        names.setdefault(edge.entity_id,set()).add(edge.name)
        if len(names)>MAX_PROJECTS:
            raise ValueError("可选项目过多，请缩小日期与来源范围。")
    for row,src,a,b,name in links.scoped(db,scope):
        if a >= scope.bounds()[0] and b <= scope.bounds()[1]:names.setdefault(row[-1],set()).add(name)
        if len(names)>MAX_PROJECTS:raise ValueError("可选项目过多，请缩小日期与来源范围。")
    return tuple(sorted(((key," / ".join(sorted(values))[:100]) for key,values in names.items()),
                        key=lambda p:(p[1],p[0])))


def _metrics(refs,lo,hi):
    intervals=[(r.kind,*_span(r,lo,hi)) for r in refs if r.start<hi and r.end>lo]
    front=tuple(x/1_000_000 for x in foreground_totals(intervals))
    audio=trend.union((a,b) for kind,a,b in intervals if kind=="audio")
    return dict(zip(STAT_NAMES,(*front,audio)))


def _support(db,scope,refs,selected,cache,*,saved_event=False):
    """Verify all references and require at least one confirmed project match."""
    provided={(r.kind,r.key) for r in refs}
    if not refs or not provided & selected.keys() or not all(r.kind in scope.sources for r in refs):
        return None
    scope_a,scope_b=scope.bounds()
    for ref in refs:
        if ref.blocked:
            return None
        k=(ref.kind,ref.key)
        if k not in cache:
            cache[k]=trend.exact_ref(db,scope,*k)
        current=cache[k]
        if current is None:
            return None
        early_local=(ref.kind=="local" and scope_a<=current.start<=ref.end<=scope_b<=current.end)
        if not trend._full(current,scope) and not early_local:
            return None
        if saved_event:
            if not (scope_a<=ref.first<=ref.last<=scope_b):
                return None
            if not event_sources.resolve(db,ref,bounds=(scope_a,scope_b)).original:
                return None
        elif review_sources.resolve(db,ref).item is None:
            return None
    return tuple(sorted(provided & selected.keys()))


def _events(db,scope,selected,cache):
    if "notes" not in scope.sources or not event_sources._has(db):
        return
    for pos,(uid,day,stamp) in enumerate(db.execute(
        """SELECT n.id,n.day,n.stamp FROM event_note_sources e JOIN notes n ON n.id=e.note_id
           WHERE n.day BETWEEN ? AND ? ORDER BY n.day,n.stamp,n.id""",
        (scope.first.isoformat(),scope.last.isoformat()))):
        if pos>=MAX_ORIGINALS:
            raise ValueError("已存事件过多，请缩小范围。")
        if not event_sources.permitted(db,uid,scope.sources):
            continue
        saved=event_sources.load(db,uid)
        if not saved or saved.status:
            continue
        for group in sorted({r.group for r in saved.refs}):
            # Each group is independent; its display text is deliberately
            # generic because the full saved body may include other groups.
            refs=tuple(r for r in saved.refs if r.group==group)
            support=_support(db,scope,refs,selected,cache,saved_event=True)
            if support:
                yield Row(("event",uid,group),"event","notes",min(r.first for r in refs),
                          max(r.last for r in refs),"已确认的事件草稿",support=support,
                          proof=_version(saved.note,saved.refs,support))


def _reports(db,scope,selected,cache):
    if "notes" not in scope.sources:
        return
    import evidence_report
    import evidence_report_sources as saved_reports
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
                      (saved_reports.TABLE,)).fetchone():
        return
    for pos,(uid,day,stamp,begin,end,kinds,sensitive) in enumerate(db.execute(
        """SELECT n.id,n.day,n.stamp,json_extract(r.payload,'$.dates[0]'),
          json_extract(r.payload,'$.dates[1]'),json_extract(r.payload,'$.kinds'),
          json_extract(r.payload,'$.sensitive') FROM evidence_report_sources r JOIN notes n ON n.id=r.note_id
          WHERE n.day BETWEEN ? AND ? AND json_valid(r.payload) AND length(r.payload)<3000000
          ORDER BY n.day,n.stamp,n.id""",(scope.first.isoformat(),scope.last.isoformat()))):
        if pos>=MAX_ORIGINALS:
            raise ValueError("报告候选过多，请缩小范围。")
        try:
            first=date.fromisoformat(begin)
            last=date.fromisoformat(end)
            listed=frozenset(json.loads(kinds))
            allowed=frozenset(json.loads(sensitive))
            if not (scope.first<=first<=last<=scope.last and listed<=scope.sources and allowed<=scope.sources):
                continue
            authorized=evidence_report.Scope(first,last,listed,allowed,scope.zone)
            refs=saved_reports.refs(db,uid,authorized)
            support=_support(db,scope,refs,selected,cache)
            instant=datetime.fromisoformat(day+"T"+stamp).replace(tzinfo=scope.zone).astimezone(UTC)
            if support:
                # A report is a derivative, not another original and not a
                # way to reproduce captured private report text or AI output.
                yield Row(("report",uid),"report","notes",instant,instant,"已存证据报告",
                          proof=_version(refs,support),support=support)
        except (ValueError,TypeError,KeyError,OverflowError):
            continue


def _draft_support(db,scope,project_id,draft,selected,cache,text):
    if draft.segment_origin is None:
        # A legacy whole-record origin requires an independently confirmed whole-record edge.
        return _support(db,scope,draft.refs,selected,cache)
    origin=draft.segment_origin
    if (draft.segment_blocked or origin[-1]!=project_id or not text or "audio" not in scope.sources
            or len(draft.refs)!=1 or draft.refs[0].blocked):return None
    if links.read_origin(db,origin,*scope.bounds()) is None:return None
    if review_sources.resolve(db,draft.refs[0]).item is None:return None
    return (("audio",(origin[1],)),)


def _history(db,scope,selected,cache,period=None,*,project_id=None,text=False):
    if not memory_tasks._has(db):
        return
    lo,hi=period or scope.bounds()
    rows_read=0
    for pos,(uid,) in enumerate(db.execute(
        """SELECT t.note_id FROM memory_task_items t JOIN notes n ON n.id=t.note_id
           WHERE n.day<=? ORDER BY n.day,n.stamp,n.id""",(scope.last.isoformat(),))):
        if pos>=MAX_ORIGINALS:
            raise ValueError("任务候选过多，请缩小范围。")
        view=memory_tasks.load(db,uid)
        if not view or not view.task:
            continue
        task=view.task
        if task.draft.segment_origin is not None and not _draft_support(db,scope,project_id,task.draft,selected,cache,text):
            continue
        try:
            items=tuple(reversed(memory_tasks.history(db,uid)))
            times=tuple(datetime.fromisoformat(x.stamp).astimezone(UTC) for x in items)
            if tuple(sorted(times))!=times:
                raise ValueError("invalid stamp order")
        except (ValueError,TypeError,OverflowError):
            # A valid current reference can identify the project, but neither
            # the title nor current state is evidence of a historical state.
            active=_draft_support(db,scope,project_id,task.draft,selected,cache,text)
            if active or period and task.draft.segment_origin is None and {(r.kind,r.key) for r in task.draft.refs}.intersection(selected):
                yield Row(("history",uid),"history_unknown","notes",lo,lo,
                          "变更历史缺失或不可核对",details=(("start_state","unknown"),("end_state","unknown")),
                          proof=_version(task.uid,task.revision,"invalid"),support=active or (),segment_origin=task.draft.segment_origin)
            continue
        rows_read+=len(items)
        if rows_read>MAX_HISTORY_ROWS:
            raise ValueError("任务历史超过查询上限，请缩小范围。")
        supports=tuple(_draft_support(db,scope,project_id,x.draft,selected,cache,text) if t<hi or x is items[-1] else None
                       for t,x in zip(times,items))
        known=[i for i,t in enumerate(times) if t<hi and supports[i]]
        if not known:
            if period and task.draft.segment_origin is None and any(t<hi and {(r.kind,r.key) for r in x.draft.refs}.intersection(selected) for t,x in zip(times,items)):
                yield Row(("history",uid),"history_unknown","notes",lo,lo,"历史来源无法核对",details=(("start_state","unknown"),("end_state","unknown")),proof=_version(items,supports),support=next((v for v in supports if v),()))
            continue
        def state(at):
            indexes=[i for i,t in enumerate(times) if t<at]
            if not indexes:
                return "not_created"
            i=indexes[-1]
            return items[i].state if supports[i] else "unknown"
        last=known[-1]
        interval=[i for i,t in enumerate(times) if lo<=t<hi and supports[i]]
        new=any(items[i].action=="新建" for i in interval)
        completed=any(items[i].action=="已完成" and items[i].state=="done" for i in interval)
        replaced=any(items[i].action=="已被取代" and items[i].state=="superseded" for i in interval)
        start_state,end_state=state(lo),state(hi)
        current_state=task.state if supports[-1] else "unknown"
        summary=(("start_state",start_state),("end_state",end_state),("current_state",current_state),
                 ("new",new),("completed",completed),("superseded",replaced),
                 ("historical_version",items[last].sequence),("current_version",task.revision if supports[-1] else None))
        if period:
            reopened=any(items[i].state=="open" and items[i].action==memory_tasks.STATES["task"]["open"] for i in interval)
            summary+=(("reopened",reopened),("final_completed",completed and end_state=="done"),("still_open",task.kind=="task" and end_state=="open"))
        yield Row(("history",uid),task.kind,"notes",max(lo,times[last]),max(lo,times[last]),
                  items[last].draft.title,details=summary,proof=_version(items,times,supports),
                  support=supports[last],segment_origin=items[last].draft.segment_origin)
        for i in interval:
            x=items[i]
            detail=(("state",x.state),("action",x.action),("historical_version",x.sequence))
            yield Row(("change",uid,x.sequence),"change","notes",times[i],times[i],x.draft.title,
                      x.draft.detail[:300],details=detail,support=supports[i],
                      proof=_version(x,times[i],supports[i]),segment_origin=x.draft.segment_origin)


def _originals(db,scope,selected,text):
    lo,hi=scope.bounds()
    segment_service=_segment_service() if "audio" in scope.sources else None
    for key,r in sorted(selected.items(),key=lambda item:(item[1].start,item[0])):
        a,b=_span(r,lo,hi)
        partial=r.start<lo or r.end>hi
        title=excerpt=""
        if not partial and r.kind!="audio":
            raw,values=review.source_row(db,*key)
            if raw is not None:
                title=raw.title[:120]
                excerpt=review.source_body(raw,values)[:300]
        elif r.kind=="audio":
            title="录音时间"
        yield Row(("source",*key),"evidence",r.kind,a,b,title,excerpt,partial,
                  proof=_version(r.revision,r.start,r.end,excerpt),support=(key,))
        if r.kind=="audio" and segment_service is not None:
            for index,slice_ in enumerate(segment_service.scoped(db,r.key,lo,hi,
                                           audio_allowed=True,text_allowed=text)):
                if not lo<=slice_.start<=slice_.end<=hi:
                    continue
                # Even the raw caller-supplied source row cannot substitute
                # for a confirmed timed segment. The module surgically clips.
                verified_text=slice_.text if text and slice_.ref is not None else None
                yield Row(("clip",*key,index),"segment","audio",slice_.start,slice_.end,
                          "已核对录音片段" if verified_text else "仅供核对的裁剪时间",
                          (verified_text or "")[:300],not bool(verified_text),
                          proof=_version(r.revision,r.start,r.end,slice_),
                          clip=slice_.ref,support=(key,))


def _suggestions(rows,confirmed):
    for row in rows:
        if row.source not in {"notes","audio"} or row.category not in {"evidence","segment"} or not row.excerpt:
            continue
        for i,phrase in enumerate(re.split(r"[\r\n。！？；]+",row.excerpt)):
            phrase=phrase.strip()
            if not phrase or len(phrase)>160:
                continue
            decision=any(x in phrase for x in ("决定","决策","方案"))
            if (decision or ACTION.search(phrase)) and (row.support,row.segment_origin,phrase) not in confirmed:
                yield Row(("suggestion",row.key,i),"suggestion",row.source,row.start,row.end,
                          "待确认决定" if decision else "待办候选",phrase,
                          details=(("state","unverified"),),support=row.support,
                          proof=_version(row.proof,phrase),segment_origin=row.segment_origin)


def build(db,scope,project_id,*,history=False,text=False):
    """A fresh, bounded result; raises for no checked project evidence."""
    lo,hi=_bounds(scope)
    if type(project_id) is not str or not project_id or len(project_id)>128:
        raise ValueError("请选择已确认项目，不能使用名称或别名代替。")
    selected={}
    edges=trend.project_edges(db,scope,project_id)
    names=set()
    for e in edges:
        selected[(e.ref.kind,e.ref.key)]=e.ref
        # Text from a partial audio relation never names the project by itself.
        if e.ref.kind!="audio" or trend._full(e.ref,scope):
            names.add(e.name)
    linked=links.scoped(db,scope,project_id)
    link_only={}
    all_links={}
    for row,src,a,b,name in linked:
        key=("audio",src.key)
        all_links.setdefault(key,[]).append((row,src,a,b))
        if key not in selected:
            link_only.setdefault(key,[]).append((row,src,a,b))
        if lo<=a and b<=hi:names.add(name)
    if not selected and not link_only:
        raise ValueError("当前授权日期和来源中没有可核对的项目证据。")
    if len(selected)+len(link_only)>MAX_ORIGINALS:
        raise ValueError("项目原件超过查询上限，请缩小范围。")
    label=" / ".join(sorted(names))[:100] or "已授权项目"
    cache={}
    rows=[]
    budget=0
    def add(items):
        nonlocal budget
        for row in items:
            budget+=len(row.title)+len(row.excerpt)
            if len(rows)>=MAX_ROWS or budget>MAX_TEXT:
                raise ValueError("项目回顾超过查询上限，请缩小范围。")
            rows.append(row)
    add(_originals(db,scope,selected,text))
    metric_refs=list(selected.values())
    for key,entries in all_links.items():
        original=trend.exact_ref(db,scope,*key,partial_audio=True)
        if original is None:continue
        for row,src,a,b in entries:
            ref=links._ref(row)
            clipped=a<lo or b>hi
            clip=_segment_service().read(db,ref,lo,hi,audio_allowed=True,text_allowed=True) if text and not clipped else None
            excerpt=(clip.text or "")[:300] if clip else ""
            if key in link_only:metric_refs.append(trend.Ref("audio",src.key,original.day,original.revision,a,b,""))
            rows=[r for r in rows if not (r.category=="segment" and r.support==(key,) and r.start==max(a,lo) and r.end==min(b,hi))]
            add((Row(("linked",*key,row[0]),"segment","audio",max(a,lo),min(b,hi),"已关联校对片段" if excerpt else "已关联片段时间",excerpt,clipped or not bool(excerpt),proof=_version(row,clip),clip=clip.ref if clip else None,support=(key,),segment_origin=row),))
    # Exact link identity remains in the result proof even if a legacy whole-record relation also exists.
    relation_version=_version(tuple(r for r,*_ in linked))
    add(_events(db,scope,selected,cache))
    add(_reports(db,scope,selected,cache))
    if history and "notes" in scope.sources:
        add(_history(db,scope,selected,cache,project_id=project_id,text=text))
        history_status="unknown" if any(r.category=="history_unknown" or
                    any(k in ("start_state","end_state") and v=="unknown" for k,v in r.details)
                    for r in rows) else "verified" if any(r.category in ("task","decision") for r in rows) else "no_evidence"
    else:
        history_status="not_granted"
    confirmed={(r.support,r.segment_origin,r.excerpt) for r in rows if r.category=="change" and r.excerpt}
    add(_suggestions(tuple(rows),confirmed))
    rows.sort(key=lambda r:(r.start,r.end,r.category,repr(r.key)))
    if linked:
        rows=[Row(r.key,r.category,r.source,r.start,r.end,r.title,r.excerpt,r.clipped,r.details,_version(r.proof,relation_version),r.clip,r.support,r.segment_origin) for r in rows]
    days={}
    for i in range((scope.last-scope.first).days+1):
        d=scope.first+timedelta(days=i)
        days[d.isoformat()]=_metrics(metric_refs,*scope.boundaries(d))
    return Result(scope,project_id,label,tuple(rows),_metrics(metric_refs,lo,hi),days,
                  len(selected)+len(link_only),history_status)


def source_rows(rows,hit):
    """Bound task/history/candidate citations may only return their exact cue."""
    if hit.segment_origin is not None:
        return tuple(r for r in rows if r.key!=hit.key and r.key[0]=="linked" and r.segment_origin==hit.segment_origin)
    wanted=set(hit.support)
    return tuple(r for r in rows if r.key!=hit.key and r.category=="evidence" and wanted.intersection(r.support))


def recheck(db,scope,project_id,row,*,history=False,text=False,with_sources=False):
    """A stale row never resolves to another record or returns removed content."""
    result=build(db,scope,project_id,history=history,text=text)
    current=next((r for r in result.rows if r.key==row.key and r.proof==row.proof),None)
    if current is None:
        raise ValueError("记录或授权已变化，请重新查询。")
    if current.clip is not None:
        clip=_segment_service().read(db,current.clip,*scope.bounds(),audio_allowed=True,text_allowed=text)
        if clip is None or clip.start!=current.start or clip.end!=current.end or (clip.text or "")[:300]!=current.excerpt:
            raise ValueError("录音片段版本或授权已变化，请重新查询。")
    if with_sources:
        originals=source_rows(result.rows,current)
        return current,originals
    return current



def task_version(db,scope,project_id,row,*,history=False,text=False):
    """Return a particular historical version to the explicitly granted UI."""
    if history is not True or "notes" not in scope.sources:
        raise ValueError("需要单独授权任务历史。")
    row=recheck(db,scope,project_id,row,history=history,text=text)
    sequence=dict(row.details).get("historical_version")
    if row.category not in {"task","decision","change"} or sequence is None:
        raise ValueError("该行没有可核对的任务历史。")
    uid=row.key[1]
    change=next((x for x in memory_tasks.history(db,uid) if x.sequence==sequence),None)
    selected={(e.ref.kind,e.ref.key):e.ref for e in trend.project_edges(db,scope,project_id)}
    if (change is None or datetime.fromisoformat(change.stamp).astimezone(UTC)>=scope.bounds()[1]
            or not _draft_support(db,scope,project_id,change.draft,selected,{},text)):
        raise ValueError("旧版本或原件已失效，请重新生成。")
    return change


def _metric_permissions(sources):
    computer=bool({"local","archive"}.intersection(sources))
    phone="phone" in sources
    return dict(zip(STAT_NAMES,(computer,phone,computer and phone,computer and phone,"audio" in sources)))


def _evidence_present(rows,lo,hi):
    return any(r.category in {"evidence","segment"} and (lo<=r.start<hi if r.start==r.end else r.start<hi and r.end>lo) for r in rows)


def _metric_status(sources,found):
    return {k:("verified" if found else "no_evidence") if permitted else "not_granted" for k,permitted in _metric_permissions(sources).items()}


def _masked_metrics(values,status):
    return {k:(n if status[k]=="verified" else None) for k,n in values.items()}


@dataclass(frozen=True)
class Comparison:
    base: Result
    weeks: tuple
    rows: tuple

    @property
    def label(self): return self.base.label
    @property
    def source_count(self): return self.base.source_count
    @property
    def history_status(self):
        states={w["history"] for w in self.weeks}
        return "unknown" if "unknown" in states else "verified" if "verified" in states else "not_granted"
    @property
    def day_metric_status(self):
        scope=self.base.scope
        return {d:_metric_status(scope.sources,_evidence_present(self.base.rows,*scope.boundaries(date.fromisoformat(d)))) for d in self.base.days}
    @property
    def days(self):
        statuses=self.day_metric_status
        return {d:_masked_metrics(values,statuses[d]) for d,values in self.base.days.items()}
    @property
    def metric_status(self):
        # Never turn an unverified week into a zero contribution to the full total.
        return {k:("not_granted" if any(w["metric_status"][k]=="not_granted" for w in self.weeks) else
                   "verified" if all(w["metric_status"][k]=="verified" for w in self.weeks) else "no_evidence") for k in STAT_NAMES}
    @property
    def totals(self): return _masked_metrics(self.base.totals,self.metric_status)
    @property
    def version(self): return _version(self.base.version,self.weeks,tuple((r.key,r.proof) for r in self.rows))


def compare(db,scope,project_id,*,history=False,text=False):
    """Two complete consecutive local weeks; one full authorization, no adjacent reads."""
    if scope.first.weekday()!=0 or (scope.last-scope.first).days!=13:
        raise ValueError("请选择周一开始的两个完整连续周（14天）。")
    base=build(db,scope,project_id,history=history,text=text)
    selected={(e.ref.kind,e.ref.key):e.ref for e in trend.project_edges(db,scope,project_id)}
    weeks=[]; rows=[r for r in base.rows if r.category not in {"task","decision","change","history_unknown"}]
    for week in range(2):
        first=scope.first+timedelta(days=7*week);last=first+timedelta(days=6)
        lo=scope.boundaries(first)[0];hi=scope.boundaries(last)[1]
        totals={k:sum(base.days[(first+timedelta(days=i)).isoformat()][k] for i in range(7)) for k in STAT_NAMES}
        found=_evidence_present(base.rows,lo,hi)
        metric_status=_metric_status(scope.sources,found)
        hrows=list(_history(db,scope,selected,{},(lo,hi),project_id=project_id,text=text)) if history and "notes" in scope.sources else []
        if len(rows)+len(hrows)>MAX_ROWS:raise ValueError("双周历史超过查询上限。")
        unknown=not history or "notes" not in scope.sources or any(r.category=="history_unknown" or any(k in {"start_state","end_state"} and v=="unknown" for k,v in r.details) for r in hrows)
        if not hrows: unknown=True
        tasks=[dict(r.details) for r in hrows if r.category=="task"]
        decisions=[dict(r.details) for r in hrows if r.category=="decision"]
        counts={k:sum(bool(v.get(k)) for v in tasks) for k in ("new","completed","final_completed","reopened","still_open")}
        counts["decisions_new"]=sum(bool(v.get("new")) for v in decisions)
        counts["decisions_superseded"]=sum(bool(v.get("superseded")) for v in decisions)
        counts["decision_changes"]=sum(r.category=="change" and dict(r.details).get("state") in {"active","superseded"} and dict(r.details).get("action")!="新建" for r in hrows)
        state="not_granted" if not history or "notes" not in scope.sources else "unknown" if unknown else "verified"
        weeks.append(dict(first=first.isoformat(),last=last.isoformat(),evidence="verified" if found else "no_evidence",history=state,
                          totals=_masked_metrics(totals,metric_status),metric_status=metric_status,counts=counts if not unknown else {k:None for k in counts}))
        for r in hrows:
            rows.append(Row(("week",week,*r.key),r.category,r.source,r.start,r.end,r.title,r.excerpt,r.clipped,r.details+(("week",week+1),),_version(r.proof,week),r.clip,r.support,r.segment_origin))
    return Comparison(base,tuple(weeks),tuple(rows))


def comparison_recheck(db,scope,project_id,row,*,history=False,text=False,expected=None,with_sources=False):
    result=compare(db,scope,project_id,history=history,text=text)
    if expected is not None and result.version!=expected:raise ValueError("双周结果已变化，请重新查询。")
    hit=next((r for r in result.rows if r.key==row.key and r.proof==row.proof),None)
    if hit is None:raise ValueError("双周引用已失效。")
    if with_sources:
        originals=source_rows(result.base.rows,hit)
        return hit,originals
    return hit


def comparison_task_version(db,scope,project_id,row,*,history=False,text=False,expected=None):
    if not history or "notes" not in scope.sources:raise ValueError("需历史授权。")
    hit=comparison_recheck(db,scope,project_id,row,history=history,text=text,expected=expected)
    k=hit.key[2:] if hit.key[0]=="week" else hit.key
    seq=dict(hit.details).get("historical_version")
    if hit.category not in {"task","decision","change"} or not seq:raise ValueError("没有历史版本。")
    value=next((v for v in memory_tasks.history(db,k[1]) if v.sequence==seq),None)
    selected={(e.ref.kind,e.ref.key):e.ref for e in trend.project_edges(db,scope,project_id)}
    if value is None or not _draft_support(db,scope,project_id,value.draft,selected,{},text):raise ValueError("历史版本已失效。")
    return value



# This separate, strictly as-of view does not use the legacy comparison's
# "current state" fields. Its history reader takes only time metadata outside
# the grant, never an out-of-range state/title/body from the version table.
OPEN_COUNTS=("previous_open","end_open","carried_open","new_open",
             "previous_open_final_completed","completed","reopened","completed_then_reopened",
             "new","insufficient","decision_changes")


@dataclass(frozen=True)
class OpenItems:
    scope: trend.Scope
    project: str
    label: str
    rows: tuple
    versions: tuple
    originals: tuple
    counts: dict
    known_counts: dict
    history_status: str
    midpoint: datetime

    @property
    def version(self):
        return _version(self.project,self.label,self.counts,self.history_status,
                        tuple((row.key,row.proof) for row in self.rows))

    def changes(self,row):
        return next((items for key,items in self.versions if key==row.key),())


def _item_support(db,scope,project,draft,selected,cache,text):
    # An ordinary task must not borrow a different project's evidence from
    # the same recording or from a mixed set of otherwise granted sources.
    if draft.segment_origin is None and (not draft.refs or
            any(r.kind=="audio" or (r.kind,r.key) not in selected for r in draft.refs)):
        return None
    return _draft_support(db,scope,project,draft,selected,cache,text)


def _item_binding(row):
    """Recheck the *live* authorization binding without opening its text/state."""
    version,refs,blocked,origin,is_blocked=row
    data={"version":version,"title":"范围核验","detail":"","project":"","people":[],
          "refs":json.loads(refs)}
    if blocked is not None:
        data["blocked"]=json.loads(blocked)
    if version==3:
        data["segment_origin"]=json.loads(origin)
        if is_blocked not in ("true","false"):
            raise ValueError("invalid binding marker")
        data["segment_blocked"]=is_blocked=="true"
    return memory_tasks._unpack(json.dumps(data,ensure_ascii=False))


def _item_indexes(db,last):
    # Read no current index title, state, or body. The note fingerprint below
    # is solely an integrity guard; it never supplies history facts.
    return db.execute("""
        SELECT n.id,t.kind,t.revision,t.note_revision,
            CASE WHEN length(t.payload)<=100000 AND json_valid(t.payload) THEN json_extract(t.payload,'$.version') END,
            CASE WHEN length(t.payload)<=100000 AND json_valid(t.payload) THEN json_extract(t.payload,'$.refs') END,
            CASE WHEN length(t.payload)<=100000 AND json_valid(t.payload) THEN json_extract(t.payload,'$.blocked') END,
            CASE WHEN length(t.payload)<=100000 AND json_valid(t.payload) THEN json_extract(t.payload,'$.segment_origin') END,
            CASE WHEN length(t.payload)<=100000 AND json_valid(t.payload) THEN json_type(t.payload,'$.segment_blocked') END
        FROM memory_task_items t JOIN notes n ON n.id=t.note_id
        WHERE n.day<=? AND substr(n.title,1,?)=?
        ORDER BY n.day,n.stamp,n.id LIMIT ?""",
        (last.isoformat(),len(memory_tasks.PREFIX),memory_tasks.PREFIX,MAX_ORIGINALS+1))


def _unknown_item(uid,lo,base_proof):
    row=Row(("open_item",uid),"open_item_unknown","notes",lo,lo,"历史不足，无法核对当时状态",
            details=(("status","insufficient"),("start_state","unknown"),("end_state","unknown"),
                     ("history_count",0)),proof=_version("insufficient",base_proof))
    return row,(),()


def _item_versions(db,scope,project,uid,kind,revision,expected,metas,selected,cache,text,body):
    lo,hi=scope.bounds()
    mid=scope.boundaries(scope.first+timedelta(days=7))[0]
    # This SELECT never returns the text, action, or state of an ineligible
    # sequence. Chronological/missing-version checks require only timestamps.
    try:
        if type(revision)!=int or revision<1 or revision>memory_tasks.MAX_HISTORY or len(metas)!=revision:
            raise ValueError("invalid revision")
        times=tuple(datetime.fromisoformat(ts) for _,ts in metas)
        if any(t.utcoffset() is None for t in times) or tuple(sorted(times))!=times:
            raise ValueError("invalid version times")
        if tuple(i for i,_ in metas)!=tuple(range(1,revision+1)):
            raise ValueError("incomplete version sequence")
        if times[0]>=hi:
            return None
        note=db.execute("SELECT id,day,stamp,title,body FROM notes WHERE id=?",(uid,)).fetchone()
        if not note or memory_tasks._fingerprint(note)!=expected:
            raise ValueError("stale task index")
        eligible={seq:t for (seq,_),t in zip(metas,times) if lo<=t<hi}
        if not eligible:
            return _unknown_item(uid,lo,"dates")
        allowed_state=memory_tasks.STATES[kind]
        changes=[]
        for seq,stamp,action,state,payload in db.execute("""
            SELECT seq,stamp,action,state,payload FROM memory_task_history
            WHERE note_id=? AND seq BETWEEN ? AND ? ORDER BY seq""",(uid,min(eligible),max(eligible))):
            t=eligible[seq]
            if state not in allowed_state or action not in {"新建","修订",*allowed_state.values()}:
                raise ValueError("invalid historical state")
            draft=memory_tasks._unpack(payload)
            if seq==1 and (action!="新建" or state!=("open" if kind=="task" else "active")):
                raise ValueError("invalid initial state")
            if ((seq>1 and action=="新建") or
                    action not in ("新建","修订") and action!=allowed_state[state]):
                raise ValueError("invalid version action")
            if changes:
                prev,_,_=changes[-1]
                if (prev.draft.segment_origin,prev.draft.segment_blocked)!=(draft.segment_origin,draft.segment_blocked):
                    raise ValueError("historical binding changed")
                if action=="修订":
                    if prev.state!=state or prev.draft==draft:
                        raise ValueError("invalid revision state")
                elif action!=allowed_state[state] or prev.state==state or prev.draft!=draft:
                    raise ValueError("invalid transition")
            changes.append((memory_tasks.Change(seq,stamp,action,state,draft),t,
                            _item_support(db,scope,project,draft,selected,cache,text)))
        if len(changes)!=len(eligible):
            raise ValueError("incomplete approved range")
        if revision in eligible:
            newest=changes[-1][0]
            snapshot=memory_tasks.Task(uid,note[1],kind,newest.state,revision,newest.draft)
            if note[3]!=memory_tasks.PREFIX+newest.draft.title or note[4]!=memory_tasks.render(snapshot):
                raise ValueError("historical snapshot disagrees with index")
    except (ValueError,TypeError,KeyError,OverflowError,AttributeError,sqlite3.Error):
        return _unknown_item(uid,lo,"invalid")

    def snapshot(at):
        prior=[entry for entry in changes if entry[1]<at]
        if not prior:
            return ("not_created",None) if times[0]>=at else ("unknown",None)
        entry=prior[-1]
        return (entry[0].state,entry) if entry[2] else ("unknown",None)

    start,before=snapshot(mid)
    end,after=snapshot(hi)
    if kind=="decision" and not any(t>=mid for _,t,_ in changes):
        return None
    recent=[c for c,t,support in changes if t>=mid and support]
    missing=any(t>=mid and not support for _,t,support in changes)
    insufficient=start=="unknown" or end=="unknown" or missing
    completed=any(c.action==allowed_state.get("done") and c.state=="done" for c in recent)
    reopened=any(c.action==allowed_state.get("open") and c.state=="open" for c in recent)
    completed_then_reopened=False
    seen_completion=False
    for change in recent:
        if kind=="task" and change.action==allowed_state[change.state]:
            if change.state=="done":seen_completion=True
            elif seen_completion:completed_then_reopened=True
    new=any(c.sequence==1 for c in recent)
    if insufficient: status="insufficient"
    elif kind=="decision":status="decision_change"
    elif new:status="new"
    elif reopened:status="reopened"
    elif end=="done" and completed:status="completed"
    elif start==end=="open":status="carried"
    elif end=="open":status="open"
    else:status="closed"
    ver=[]
    for c,t,support in changes:
        if not support:
            continue
        extra=(("historical_version",c.sequence),("action",c.action),("state",c.state),
               ("in_current_week",t>=mid),("item_kind",kind))
        excerpt=c.draft.detail[:300] if body else ""
        ver.append(Row(("open_item_version",uid,c.sequence),"open_item_version","notes",t,t,c.draft.title,
                       excerpt,details=extra,support=support,segment_origin=c.draft.segment_origin,
                       proof=_version(c.sequence,t,c.action,c.state,c.draft.title,excerpt,support,c.draft.segment_origin)))
    if not ver:
        return _unknown_item(uid,lo,"support")
    details=(("status",status),("item_kind",kind),("start_state",start),("end_state",end),
             ("start_version",before[0].sequence if before else None),
             ("historical_version",after[0].sequence if after else None),
             ("history_count",len(ver)),("new",new),("completed",completed),
             ("reopened",reopened),("completed_then_reopened",completed_then_reopened))
    # Never fall back to the current title or to an earlier title when the
    # last pre-cutoff version itself cannot be verified.
    title=after[0].draft.title if after else "期末版本不可核对"
    when=after[1] if after else lo
    support=after[2] if after else ()
    origin=after[0].draft.segment_origin if after else None
    row=Row(("open_item",uid),"open_item" if kind=="task" else "open_decision","notes",when,when,
            title,details=details,support=support,segment_origin=origin)
    return row,tuple(ver),details


def _open_originals(db,scope,hit,selected,cache,text,body):
    lo,hi=scope.bounds()
    origin=hit.segment_origin
    if origin is not None:
        key=("linked","audio",(origin[1],),origin[0])
        if key not in cache:
            clip=links.read_origin(db,origin,lo,hi) if text else None
            if clip is None:
                cache[key]=None
            else:
                excerpt=(clip.text or "")[:300]
                cache[key]=Row(key,"segment","audio",clip.start,clip.end,"已关联校对片段",
                               excerpt,proof=_version(origin,clip),clip=clip.ref,
                               support=hit.support,segment_origin=origin)
        if cache[key] is not None:
            yield cache[key]
        return
    for k in hit.support:
        key=("source",*k)
        if key not in cache:
            ref=selected[k]
            a,b=_span(ref,lo,hi); partial=not trend._full(ref,scope)
            title,excerpt="已核对原件",""
            if not partial and body:
                item,raw=review.source_row(db,*k)
                if item is None:
                    continue
                title,excerpt=item.title[:120],review.source_body(item,raw)[:300]
            cache[key]=Row(key,"evidence",ref.kind,a,b,title,excerpt,partial,
                           proof=_version(ref.revision,a,b,title,excerpt),support=(k,))
        yield cache[key]


def open_items(db,scope,project_id,*,history=False,text=False,body=False):
    """Read-only two-week history. The boundary at both Mondays is half-open."""
    lo,hi=_bounds(scope)
    if scope.first.weekday()!=0 or (scope.last-scope.first).days!=13:
        raise ValueError("未结事项需要完整的两个连续周。")
    if history is not True or "notes" not in scope.sources:
        raise ValueError("未结事项需要另行授权任务和决定历史。")
    mid=scope.boundaries(scope.first+timedelta(days=7))[0]
    text=text is True;body=body is True
    if type(project_id) is not str or not project_id or len(project_id)>128:
        raise ValueError("请选择已确认项目，不能使用名称或别名代替。")
    edges=tuple(trend.project_edges(db,scope,project_id))
    linked=tuple(links.scoped(db,scope,project_id))
    if not edges and not linked:
        raise ValueError("当前授权日期和来源中没有可核对的项目证据。")
    names={e.name for e in edges if e.ref.kind!="audio" or trend._full(e.ref,scope)}
    names.update(name for _,_,a,b,name in linked if lo<=a<=b<=hi)
    label=" / ".join(sorted(names))[:100] or "已授权项目"
    selected={(e.ref.kind,e.ref.key):e.ref for e in edges if e.ref.kind!="audio"}
    cache={}; original_cache={}; rows=[]; versions=[]; originals={}
    counts=dict.fromkeys(OPEN_COUNTS,0)
    examined=0
    if memory_tasks._has(db):
        for i,row in enumerate(_item_indexes(db,scope.last)):
            if i>=MAX_ORIGINALS:
                raise ValueError("未结事项候选超限，请缩小授权来源。")
            uid,kind,rev,expected,*binding=row
            if kind not in memory_tasks.STATES:
                continue
            try:
                if not _item_support(db,scope,project_id,_item_binding(binding),selected,cache,text):
                    continue
            except (ValueError,TypeError,KeyError,OverflowError,AttributeError):
                continue
            metas=tuple(db.execute("""SELECT seq,stamp FROM memory_task_history
                       WHERE note_id=? ORDER BY seq LIMIT ?""",(uid,memory_tasks.MAX_HISTORY+1)))
            examined+=len(metas)
            if examined>MAX_HISTORY_ROWS:
                raise ValueError("未结事项历史超过查询上限。")
            if metas:
                try:
                    first=datetime.fromisoformat(metas[0][1])
                    if first.utcoffset() is not None and first>=hi:
                        continue
                except (ValueError,TypeError,OverflowError):
                    pass
            result=_item_versions(db,scope,project_id,uid,kind,rev,expected,metas,selected,cache,text,body)
            if result is None:
                continue
            item,history_rows,details=result
            # Do not treat unknown snapshots as zero. Keep positive evidence
            # separately for the explicitly verified subset.
            stats=dict(details)
            insufficient=not stats or stats["status"]=="insufficient"
            counts["insufficient"]+=insufficient
            if stats:
                if kind=="task":
                    a,b=stats["start_state"],stats["end_state"]
                    counts["previous_open"]+=a=="open"
                    counts["end_open"]+=b=="open"
                    counts["carried_open"]+=a=="open" and b=="open"
                    counts["new_open"]+=stats["new"] and b=="open"
                    counts["previous_open_final_completed"]+=a=="open" and b=="done"
                    for k in ("new","completed","reopened","completed_then_reopened"):
                        counts[k]+=bool(stats[k])
                else:
                    counts["decision_changes"]+=sum(dict(x.details)["in_current_week"]
                                                         for x in history_rows)
            refs={}
            for hit in (item,*history_rows):
                for source in _open_originals(db,scope,hit,selected,original_cache,text,body):
                    refs[source.key]=source
            confirmed=tuple(refs.values())
            if len(rows)>=MAX_ORIGINALS:
                raise ValueError("未结事项结果超过查询上限。")
            proof=_version(item.details,item.title,item.start,item.support,item.segment_origin,
                           tuple((x.key,x.proof) for x in history_rows),
                           tuple((s.key,s.proof) for s in confirmed))
            item=Row(item.key,item.category,item.source,item.start,item.end,item.title,item.excerpt,
                     item.clipped,item.details,proof,item.clip,item.support,item.segment_origin)
            rows.append(item)
            versions.append((item.key,history_rows))
            originals.update(refs)
    state="unknown" if not rows or counts["insufficient"] else "verified"
    totals={k:(n if state=="verified" or k=="insufficient" and rows else None) for k,n in counts.items()}
    ordered=tuple(sorted(rows,key=lambda r:(dict(r.details).get("end_state")!="open",
                                            r.start,r.key)))
    return OpenItems(scope,project_id,label,ordered,tuple(versions),tuple(originals.values()),
                     totals,counts,state,mid)


def open_item_recheck(db,scope,project_id,row,*,history=False,text=False,body=False,expected=None):
    """Revalidate the owning item and the exact read-only citation."""
    result=open_items(db,scope,project_id,history=history,text=text,body=body)
    if expected is not None and result.version!=expected:
        raise ValueError("未结事项结果已变化，请重新生成。")
    if row.key[0]=="open_item":
        pool=result.rows
    elif row.key[0]=="open_item_version":
        pool=next((values for key,values in result.versions if key==("open_item",row.key[1])),())
    else:
        pool=result.originals
    hit=next((r for r in pool if r.key==row.key and r.proof==row.proof),None)
    if hit is None:
        raise ValueError("未结事项引用已失效。")
    originals=source_rows(result.originals,hit)
    return result,hit,originals


def confirm_suggestion(store,scope,project_id,row,*,history=False,text=False,comparison=False,expected=None):
    """Explicitly confirm a task candidate; reuse report task's atomic dedupe."""
    hit=(comparison_recheck(store.db,scope,project_id,row,history=history,text=text,expected=expected)
         if comparison else recheck(store.db,scope,project_id,row,history=history,text=text))
    if hit.category!="suggestion" or hit.title!="待办候选" or len(hit.support)!=1:
        raise ValueError("请选择可确认的待办候选。")
    key=hit.support[0]
    if key[0]=="audio":
        origin=hit.segment_origin
        if not text or origin is None or origin[-1]!=project_id or links.read_origin(store.db,origin,*scope.bounds()) is None:
            raise ValueError("请先校对并明确关联本项目的录音片段，再确认待办。")
    else:
        origin=None
        source=trend.exact_ref(store.db,scope,*key)
        if source is None or not trend._full(source,scope):raise ValueError("完整原件不在授权日期；不能保存候选为待办。")
    event,_=review.source_row(store.db,*key)
    if event is None:raise ValueError("原件已失效。")
    ref=review_sources.Reference(key[0],key[1],event.revision.hex(),event.end)
    return memory_tasks.create_report_task(store,ref,hit.excerpt,segment_origin=origin)


def model_report(result):
    """Reuse the existing bounded evidence-only model sorting protocol."""
    from types import SimpleNamespace
    import evidence_report as er
    scope=result.base.scope if isinstance(result,Comparison) else result.scope
    rows=tuple(r for r in result.rows if r.category in {"evidence","segment"} and (r.title or r.excerpt))
    records=tuple(er.Evidence(SimpleNamespace(kind=r.source),r.start.isoformat(),public_text(r.title),public_text(r.excerpt),None) for r in rows)
    return SimpleNamespace(scope=scope,records=records),rows
