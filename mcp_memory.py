"""Read-only bounded memory queries. Caller owns SQLite and grants."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import math
import secrets
import json
import cross_review as review
from review_stats import foreground_totals

KINDS = frozenset(review.LABELS)
SENSITIVE = frozenset(("health", "bill", "audio"))
FRONT = frozenset(("local", "archive", "phone"))
UTC = timezone.utc
MAX_DAYS = 90
MAX_ROWS = 4000
MAX_TEXT = 4_000_000

class Denied(ValueError):
    pass

def day(value):
    if not isinstance(value, str):
        raise Denied("INVALID_DATE")
    try:
        x = date.fromisoformat(value)
    except ValueError:
        raise Denied("INVALID_DATE") from None
    if x.isoformat() != value or not date(1900,1,1) <= x <= date(9998,12,31):
        raise Denied("INVALID_DATE")
    return x

def boundary(d, zone):
    return datetime.combine(d, datetime.min.time(), zone).astimezone(UTC)

def range_days(first,last):
    a,b=day(first),day(last)
    if not 0 <= (b-a).days < MAX_DAYS:
        raise Denied("INVALID_DATE_RANGE")
    return a,b

def kinds(values):
    if not isinstance(values,list) or not values or any(type(x)!=str for x in values):
        raise Denied("INVALID_SOURCES")
    out=frozenset(values)
    if not out <= KINDS or len(out)!=len(values):
        raise Denied("INVALID_SOURCES")
    return out

def overlap(item, lo, hi):
    return lo <= item.start < hi if item.start==item.end else item.start < hi and item.end > lo

def union(spans):
    total=0
    end=None
    for a,b in sorted(spans):
        if end is None or a>end:
            total+=(b-a).total_seconds()
            end=b
        elif b>end:
            total+=(b-end).total_seconds()
            end=b
    return total

def descriptors(db, first,last,sources,zone):
    lo,hi=boundary(first,zone),boundary(last+timedelta(days=1),zone)
    vals=[]
    size=0
    count=0
    for kind in sorted(sources):
        if kind in review.PC:
            rows=db.execute(review.PC[kind]+" WHERE start<? AND end>?",(math.ceil(hi.timestamp()),math.floor(lo.timestamp())))
            convert=lambda row: review.from_pc(kind,row)
        elif kind=="notes":
            rows=db.execute(review.NOTES+" AND day BETWEEN ? AND ?",(*review.SKIP,first.isoformat(),last.isoformat()))
            def convert(row):
                item=review.from_note(row)
                if zone is not None:
                    from dataclasses import replace
                    stamp=datetime.fromisoformat(row[1]+"T"+row[2]).replace(tzinfo=zone)
                    item=replace(item,start=stamp,end=stamp)
                return item
        else:
            rows=db.execute("SELECT uid,payload FROM hub_events WHERE kind=? AND start<=? AND end>=?",
                            (kind,math.ceil(hi.timestamp()),math.floor(lo.timestamp())))
            convert=review.from_hub
        for row in rows:
            count+=1
            size+=sum(len(x) for x in row if isinstance(x,str))
            if count>MAX_ROWS or size>MAX_TEXT:
                raise Denied("QUERY_BUDGET")
            item=convert(row)
            if overlap(item,lo,hi):
                vals.append(item)
    return sorted(vals,key=lambda x:(x.start,x.kind,x.key,x.end))

def fingerprint(items):
    return hashlib.sha256(repr([(x.kind,x.key,x.revision,x.start,x.end) for x in items]).encode()).hexdigest()

def metrics(items,lo,hi):
    intervals=[(item.kind,max(lo,item.start),min(hi,item.end)) for item in items]
    pc,ph,overlap_,all_=(n/1_000_000 for n in foreground_totals(intervals))
    au=union((a,b) for kind,a,b in intervals if kind=="audio" and a<b)
    return {"computer_seconds":pc,"phone_seconds":ph,"overlap_seconds":overlap_,
            "combined_seconds":all_,"audio_seconds":au}

class Session:
    def __init__(self,db,first,last,sources,*,zone=None,unlocked=lambda:False,
                 project=None,history=False,text=False,comparison=False,open_items=False,open_items_body=False):
        self.db=db
        self.first,self.last=range_days(first,last)
        self.sources=kinds(sources)
        self.zone=zone
        self.unlocked=unlocked
        self.enabled=True
        self.refs={}
        self.cursors={}
        self.project=project
        self.comparison=comparison is True
        if self.comparison and (project is None or self.first.weekday()!=0 or (self.last-self.first).days!=13):
            raise Denied("COMPARISON_NOT_GRANTED")
        self.history=history is True and "notes" in self.sources
        self.text=text is True and "audio" in self.sources
        self.open_items=open_items is True
        self.open_items_body=open_items_body is True
        if ((self.open_items and not (project is not None and self.comparison and self.history))
                or (self.open_items_body and not self.open_items)):
            raise Denied("OPEN_ITEMS_NOT_GRANTED")
        if project is not None:
            import entity_trends
            import project_review
            scope=entity_trends.Scope(self.first,self.last,self.sources,zone)
            if not unlocked() or project not in dict(project_review.projects(db,scope)):
                raise Denied("PROJECT_NOT_GRANTED")

    def stop(self):
        self.enabled=False
        self.refs.clear()
        self.cursors.clear()

    def check(self):
        if not self.enabled or not self.unlocked():
            self.stop()
            raise Denied("ACCESS_REVOKED")

    def scope(self,args):
        first,last=range_days(args.get("first"),args.get("last"))
        sources=kinds(args.get("sources"))
        if first<self.first or last>self.last or not sources<=self.sources:
            raise Denied("OUT_OF_SCOPE")
        return first,last,sources

    def _ref(self,state):
        key=secrets.token_urlsafe(24)
        self.refs[key]=state
        if len(self.refs)>1000:
            self.refs.pop(next(iter(self.refs)))
        return key

    def _project_review(self,args,comparison=False):
        if self.project is None:
            raise Denied("UNKNOWN_TOOL")
        if set(args)-{"first","last","sources","limit","cursor"}:
            raise Denied("INVALID_ARGUMENTS")
        first,last,sources=self.scope(args)
        if comparison and (not self.comparison or first!=self.first or last!=self.last):
            raise Denied("COMPARISON_NOT_GRANTED")
        limit=args.get("limit",10)
        cursor=args.get("cursor")
        if type(limit)!=int or not 1<=limit<=20:
            raise Denied("INVALID_LIMIT")
        if cursor is not None and (type(cursor)!=str or not 1<=len(cursor)<=128):
            raise Denied("INVALID_CURSOR")
        import entity_trends
        import project_review
        scope=entity_trends.Scope(first,last,sources,self.zone)
        history=self.history and "notes" in sources
        text=self.text and "audio" in sources
        try:
            query=project_review.compare if comparison else project_review.build
            result=query(self.db,scope,self.project,history=history,text=text)
        except ValueError as exc:
            if cursor:
                self.cursors.pop(cursor,None)
                raise Denied("CURSOR_EXPIRED") from exc
            # Public codes only; details can contain private text from parsing.
            raise Denied("PROJECT_NO_EVIDENCE_OR_BUDGET") from exc
        key=("get_project_comparison" if comparison else "get_project_review",scope,history,text,limit)
        version=result.version
        offset=0
        if cursor is not None:
            prior=self.cursors.pop(cursor,None)
            if not prior or prior[:2]!=(key,version):
                raise Denied("CURSOR_EXPIRED")
            offset=prior[2]
        records=[]
        for row in result.rows[offset:offset+limit]:
            ref=self._ref(("comparison",scope,history,text,row,version,self.project) if comparison else ("project",scope,history,text,row))
            records.append(dict(row.public(),ref=ref))
        next_=None
        if offset+limit<len(result.rows):
            next_=secrets.token_urlsafe(24)
            self.cursors[next_]=(key,version,offset+limit)
            if len(self.cursors)>32:
                self.cursors.pop(next(iter(self.cursors)))
        self.check()
        payload=dict(project=project_review.public_text(result.label),history=result.history_status,source_count=result.source_count,
                    count=len(result.rows),records=records,next_cursor=next_,totals=result.totals,days=result.days)
        if comparison:payload.update(weeks=result.weeks,metric_status=result.metric_status,day_metric_status=result.day_metric_status)
        return payload

    def _project_source(self,state):
        _,scope,history,text,row=state
        if self.project is None or not scope.sources<=self.sources:
            raise Denied("OUT_OF_SCOPE")
        import project_review
        try:
            hit,originals=project_review.recheck(self.db,scope,self.project,row,history=history,
                                                text=text,with_sources=True)
        except ValueError as exc:
            raise Denied("STALE_SOURCE") from exc
        self.check()
        view=hit.public()
        if hit.category!="evidence":
            view["source_refs"]=[{"source":item.source,"ref":self._ref(("project",scope,history,text,item))}
                                 for item in originals[:12]]
            view["source_refs_truncated"]=len(originals)>12
        return view

    def _comparison_source(self,state):
        _,scope,history,text,row,version,project=state
        if not self.comparison or project!=self.project or not scope.sources<=self.sources:
            raise Denied("OUT_OF_SCOPE")
        import project_review
        try:
            hit,originals=project_review.comparison_recheck(self.db,scope,project,row,history=history,text=text,expected=version,with_sources=True)
        except ValueError as exc:
            self.refs.clear();self.cursors.clear()
            raise Denied("STALE_SOURCE") from exc
        self.check()
        result=hit.public()
        result["source_refs"]=[{"source":item.source,"ref":self._ref(("comparison",scope,history,text,item,version,project))} for item in originals[:12]]
        result["source_refs_truncated"]=len(originals)>12
        return result

    def _open_granted(self):
        return self.open_items and self.comparison and self.history and self.project is not None

    @staticmethod
    def _open_view(row,body):
        view=row.public()
        if not body and row.category=="evidence":
            # This path has its own body consent; a secondary reference may
            # not silently fall back to the older generic source adapter.
            view.update(title="已核对原件",excerpt="")
        return view

    def _open_items(self,args):
        if not self._open_granted():
            raise Denied("OPEN_ITEMS_NOT_GRANTED")
        if set(args)-{"first","last","sources","limit","cursor","item_ref"}:
            raise Denied("INVALID_ARGUMENTS")
        first,last,sources=self.scope(args)
        if first!=self.first or last!=self.last or "notes" not in sources:
            raise Denied("OPEN_ITEMS_NOT_GRANTED")
        limit=args.get("limit",10)
        cursor=args.get("cursor")
        item_ref=args.get("item_ref")
        if type(limit)!=int or not 1<=limit<=20:
            raise Denied("INVALID_LIMIT")
        if cursor is not None and (type(cursor)!=str or not 1<=len(cursor)<=128):
            raise Denied("INVALID_CURSOR")
        if item_ref is not None and (type(item_ref)!=str or not 1<=len(item_ref)<=128):
            raise Denied("INVALID_ARGUMENTS")
        import entity_trends
        import project_review
        scope=entity_trends.Scope(first,last,sources,self.zone)
        text=self.text and "audio" in sources
        body=self.open_items_body
        try:
            result=project_review.open_items(self.db,scope,self.project,history=True,text=text,body=body)
        except ValueError as exc:
            if cursor:
                self.cursors.pop(cursor,None)
                raise Denied("CURSOR_EXPIRED") from exc
            raise Denied("PROJECT_NO_EVIDENCE_OR_BUDGET") from exc
        pool=result.rows;owner_key=None
        if item_ref is not None:
            saved=self.refs.get(item_ref)
            if (not saved or len(saved)!=8 or saved[0]!="open_items"
                    or saved[1:5]!=(scope,text,body,self.project)
                    or saved[5].key[0]!="open_item"):
                raise Denied("REFERENCE_EXPIRED")
            row,version=saved[5:7]
            if version!=result.version or not any(r.key==row.key and r.proof==row.proof for r in result.rows):
                self.refs.clear();self.cursors.clear()
                raise Denied("STALE_SOURCE")
            owner_key=row.key
            pool=result.changes(row)
        key=("get_project_open_items",scope,text,body,owner_key,limit)
        offset=0
        if cursor is not None:
            prior=self.cursors.pop(cursor,None)
            if not prior or prior[:2]!=(key,result.version):
                raise Denied("CURSOR_EXPIRED")
            offset=prior[2]
        records=[]
        for row in pool[offset:offset+limit]:
            ref=self._ref(("open_items",scope,text,body,self.project,row,result.version,True))
            records.append(dict(self._open_view(row,body),ref=ref))
        next_=None
        if offset+limit<len(pool):
            next_=secrets.token_urlsafe(24)
            self.cursors[next_]=(key,result.version,offset+limit)
            if len(self.cursors)>32:self.cursors.pop(next(iter(self.cursors)))
        self.check()
        return dict(project=project_review.public_text(result.label),history=result.history_status,
                    start_of_current_week=result.midpoint.isoformat(),counts=result.counts,
                    known_counts=result.known_counts,count=len(pool),records=records,next_cursor=next_)

    def _open_source(self,state):
        _,scope,text,body,project,row,version,_=state
        if (not self._open_granted() or project!=self.project or not scope.sources<=self.sources
                or text!=(self.text and "audio" in scope.sources) or body!=self.open_items_body):
            raise Denied("OUT_OF_SCOPE")
        import project_review
        try:
            _,hit,originals=project_review.open_item_recheck(
                self.db,scope,project,row,history=True,text=text,body=body,expected=version)
        except ValueError as exc:
            self.refs.clear();self.cursors.clear()
            raise Denied("STALE_SOURCE") from exc
        self.check()
        view=self._open_view(hit,body)
        view["source_refs"]=[{"source":r.source,"ref":self._ref(("open_items",scope,text,body,project,r,version,True))}
                              for r in originals[:12]]
        view["source_refs_truncated"]=len(originals)>12
        return view

    def item_view(self,item,lo,hi):
        # A source crossing the requested range exposes timing only.
        inside=lo<=item.start and item.end<=hi
        # A project grant separates audio timing and checked text. Do not let
        # the original three tools disclose full audio transcription instead.
        text_visible=inside and not (self.project is not None and item.kind=="audio")
        title,excerpt=(item.title,item.excerpt) if text_visible else ("","")
        if self.project is not None:
            from project_review import public_text
            title,excerpt=public_text(title),public_text(excerpt)
        return {"source":item.kind,"start":max(lo,item.start).isoformat(),
                "end":min(hi,item.end).isoformat(),"title":title,
                "excerpt":excerpt, "clipped":not inside}

    def run(self,name,args):
        self.check()
        if not isinstance(args,dict):
            raise Denied("INVALID_ARGUMENTS")
        if name=="_tool_profile":
            if args:
                raise Denied("INVALID_ARGUMENTS")
            profile={"project_review":self.project is not None,"project_comparison":self.comparison}
            if self._open_granted():profile["project_open_items"]=True
            return profile
        if name=="get_project_review":
            return self._project_review(args)
        if name=="get_project_comparison":
            return self._project_review(args,True)
        if name=="get_project_open_items":
            return self._open_items(args)
        if name=="get_source":
            if set(args)!={"ref"} or not isinstance(args["ref"],str):
                raise Denied("INVALID_ARGUMENTS")
            state=self.refs.get(args["ref"])
            if not state: raise Denied("REFERENCE_EXPIRED")
            if len(state)==8 and state[0]=="open_items":
                return self._open_source(state)
            if len(state)==7 and state[0]=="comparison":
                return self._comparison_source(state)
            if len(state)==5 and state[0]=="project":
                return self._project_source(state)
            old,lo,hi=state
            if old.kind not in self.sources: raise Denied("OUT_OF_SCOPE")
            current,row=review.source_row(self.db,old.kind,old.key)
            if old.kind=="notes" and current and self.zone is not None:
                from dataclasses import replace
                dt=datetime.fromisoformat(row[1]+"T"+row[2]).replace(tzinfo=self.zone)
                current=replace(current,start=dt,end=dt)
            if not current or current.revision!=old.revision or current.start!=old.start or current.end!=old.end:
                raise Denied("STALE_SOURCE")
            out=self.item_view(current,lo,hi)
            if not out["clipped"] and not (self.project is not None and current.kind=="audio"):
                body=review.source_body(current,row)
                text=body[:400]
                if self.project is not None:
                    from project_review import public_text
                    text=public_text(text)
                out["excerpt"]=text
                out["truncated"]=len(body)>400
            self.check()
            return out
        if name not in ("search_memory","get_timeline"):
            raise Denied("UNKNOWN_TOOL")
        valid={"first","last","sources","limit","cursor"}
        if name=="search_memory":valid.add("query")
        if set(args)-valid:
            raise Denied("INVALID_ARGUMENTS")
        first,last,sources=self.scope(args)
        limit=args.get("limit",10)
        if type(limit)!=int or not 1<=limit<=20:
            raise Denied("INVALID_LIMIT")
        cursor=args.get("cursor")
        if cursor is not None and not isinstance(cursor,str):raise Denied("INVALID_CURSOR")
        query=args.get("query","")
        if name=="search_memory" and (not isinstance(query,str) or not query.strip() or len(query)>240):
            raise Denied("INVALID_QUERY")
        lo,hi=boundary(first,self.zone),boundary(last+timedelta(days=1),self.zone)
        items=descriptors(self.db,first,last,sources,self.zone)
        if query:
            q=query.casefold()
            # Search only authorized visible text; metadata never resolves to other sources.
            items=[x for x in items if q in (self.item_view(x,lo,hi)["title"]+" "+self.item_view(x,lo,hi)["excerpt"]).casefold()]
        version=fingerprint(items)
        key=(name,first,last,sources,query,limit)
        offset=0
        if cursor:
            state=self.cursors.pop(cursor,None)
            if not state or state[:2]!=(key,version):
                raise Denied("CURSOR_EXPIRED")
            offset=state[2]
        out=[]
        for item in items[offset:offset+limit]:
            ref=secrets.token_urlsafe(24)
            self.refs[ref]=(item,lo,hi)
            if len(self.refs)>1000:self.refs.pop(next(iter(self.refs)))
            out.append(dict(self.item_view(item,lo,hi),ref=ref))
        next_=None
        if offset+limit<len(items):
            next_=secrets.token_urlsafe(24)
            self.cursors[next_]=(key,version,offset+limit)
            if len(self.cursors)>32:self.cursors.pop(next(iter(self.cursors)))
        result={"records":out,"next_cursor":next_,"count":len(items)}
        if name=="get_timeline":
            result["totals"]=metrics(items,lo,hi)
            result["days"]={}
            d=first
            while d<=last:
                result["days"][d.isoformat()]=metrics(items,boundary(d,self.zone),boundary(d+timedelta(days=1),self.zone))
                d+=timedelta(days=1)
        self.check()
        return result
