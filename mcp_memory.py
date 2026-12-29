"""Read-only bounded memory queries. Caller owns SQLite and grants."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import math
import secrets
import json
import cross_review as review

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
    groups={k:[] for k in ("computer","phone","audio")}
    for item in items:
        a,b=max(lo,item.start),min(hi,item.end)
        if a<b:
            if item.kind in ("local","archive"):groups["computer"].append((a,b))
            elif item.kind in ("phone","audio"):groups[item.kind].append((a,b))
    pc,ph,au=(union(groups[k]) for k in groups)
    all_=union(groups["computer"]+groups["phone"])
    return {"computer_seconds":pc,"phone_seconds":ph,"overlap_seconds":pc+ph-all_,
            "combined_seconds":all_,"audio_seconds":au}

class Session:
    def __init__(self,db,first,last,sources,*,zone=None,unlocked=lambda:False):
        self.db=db
        self.first,self.last=range_days(first,last)
        self.sources=kinds(sources)
        self.zone=zone
        self.unlocked=unlocked
        self.enabled=True
        self.refs={}
        self.cursors={}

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

    def item_view(self,item,lo,hi):
        # A source crossing the requested range exposes timing only.
        inside=lo<=item.start and item.end<=hi
        return {"source":item.kind,"start":max(lo,item.start).isoformat(),
                "end":min(hi,item.end).isoformat(),"title":item.title if inside else "",
                "excerpt":item.excerpt if inside else "", "clipped":not inside}

    def run(self,name,args):
        self.check()
        if not isinstance(args,dict):
            raise Denied("INVALID_ARGUMENTS")
        if name=="get_source":
            if set(args)!={"ref"} or not isinstance(args["ref"],str):
                raise Denied("INVALID_ARGUMENTS")
            state=self.refs.get(args["ref"])
            if not state: raise Denied("REFERENCE_EXPIRED")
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
            if not out["clipped"]:
                body=review.source_body(current,row)
                out["excerpt"]=body[:400]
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
