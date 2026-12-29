"""Evidence-only reports. No network or writes in the report builder."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from collections import Counter
import json
import math
import re

import assistant_page as ai
import cross_review as review
import knowledge as kb
import memory
from memory_digest import ACTION
import review_sources

UTC = timezone.utc
SOURCES = kb.SOURCES
SENSITIVE = frozenset(("audio", "health", "bill"))
MAX_RECORDS = 4000
MAX_TOKENS = 60
MAX_BODY = 32000
MAX_EXCERPT = 400
PARTIAL = '跨越授权边界，需扩展日期才能回查完整原件。'


def boundary(day, zone):
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)


@dataclass(frozen=True)
class Evidence:
    ref: review_sources.Reference
    when: str
    title: str
    excerpt: str
    interval: tuple | None


@dataclass(frozen=True)
class Scope:
    first: date
    last: date
    kinds: frozenset
    sensitive: frozenset
    zone: object = None

    def check(self):
        if not 0 <= (self.last-self.first).days <= 6:
            raise ValueError("请选择 1 至 7 天。")
        if not self.kinds or not self.kinds <= SOURCES.keys() or not self.sensitive <= SENSITIVE:
            raise ValueError("来源无效。")
        if not (self.kinds & SENSITIVE) <= self.sensitive:
            raise ValueError("敏感来源需单独明确授权。")


def scoped_metadata(start,end,scope):
    """Return only clipped instants if the source crosses today's authorized dates."""
    a,b=boundary(scope.first,scope.zone),boundary(scope.last+timedelta(days=1),scope.zone)
    start,end=start.astimezone(UTC),end.astimezone(UTC)
    if not (a<=start<b if start==end else start<b and end>a):
        return None
    clipped=(max(a,start),min(b,end))
    partial=start<a or end>b
    when=clipped[0].astimezone(scope.zone).strftime("%Y-%m-%d %H:%M")
    details=(when+" — "+clipped[1].astimezone(scope.zone).strftime("%Y-%m-%d %H:%M")
             +" / "+PARTIAL)
    return partial,clipped,when,details


def read_reference(db,ref,scope):
    """Revalidate identity and date/source permission before returning any body."""
    scope.check()
    if ref.kind not in scope.kinds:
        return None
    # Resolve verifies identity, but its returned body alone does not enforce report scope.
    result=review_sources.resolve(db,ref)
    if result.item is None:
        return None
    item=result.item
    if item.kind=="notes":
        _,row=review.source_row(db,item.kind,item.key)
        if row is None or not scope.first.isoformat()<=row[1]<=scope.last.isoformat():
            return None
        return result.body[:4000]
    metadata=scoped_metadata(item.start,item.end,scope)
    if metadata is None:
        return None
    partial,_,_,details=metadata
    return details if partial else result.body[:4000]


@dataclass(frozen=True)
class Report:
    scope: Scope
    records: tuple
    totals: tuple
    candidates: tuple
    conflicts: str

    def valid(self, db, current):
        return self.scope == current and all(self.read(db, i+1, current) is not None
                                               for i in range(len(self.records)))

    def read(self, db, number, current):
        if current != self.scope or type(number) is not int or not 1 <= number <= len(self.records):
            return None
        current.check()
        evidence = self.records[number-1]
        if evidence.ref.kind not in current.kinds:
            return None
        return read_reference(db,evidence.ref,current)

    def text(self, enhanced=None):
        lines = [f"{self.scope.first} — {self.scope.last}  ·  本地证据报告",
                 "【已知记录事实】"]
        if not self.records:
            return "\n".join(lines + ["证据不足：所选范围没有记录。"])
        for day, pc, phone, overlap, union in self.totals:
            lines.append(f"{day} 电脑 {memory.fmt(pc)} / 手机 {memory.fmt(phone)} / 重叠 {memory.fmt(overlap)} / 前台并集 {memory.fmt(union)}")
        order = enhanced if enhanced is not None else tuple(range(1,len(self.records)+1))
        counts=Counter(SOURCES[e.ref.kind] for e in self.records)
        lines.append('记录来源：'+' / '.join(f'{k} {v} 条' for k,v in sorted(counts.items())))
        if len(order)>120:lines.append('详细清单仅展示前 120 条；时间统计仍覆盖全量，其他编号可回查。')
        for n in order[:120]:
            e = self.records[n-1]
            lines.append(f"[{n}] {e.when} {SOURCES[e.ref.kind]} {e.title} {e.excerpt}")
        lines.append("【待办建议 / 待确认决定（不是已确认事实）】")
        for number, kind, quote in self.candidates:
            lines.append(f"[{number}] {kind}：{quote}")
        if not self.candidates:
            lines.append("证据不足：无明确行动候选。")
        if self.conflicts:
            lines.extend(("【证据冲突 / 需人工核对】", self.conflicts))
        return "\n".join(lines)


def _scan(db, scope):
    a,b = boundary(scope.first,scope.zone),boundary(scope.last+timedelta(days=1),scope.zone)
    for kind in sorted(scope.kinds):
        if kind in review.PC:
            rows = db.execute(review.PC[kind] + " WHERE start<? AND end>?", (math.ceil(b.timestamp()),math.floor(a.timestamp())))
            for row in rows:
                yield review.from_pc(kind,row),row
        elif kind == "notes":
            rows = db.execute(review.NOTES+" AND day BETWEEN ? AND ?",(*review.SKIP,scope.first.isoformat(),scope.last.isoformat()))
            for row in rows:
                item = review.from_note(row)
                instant = datetime.fromisoformat(row[1]+"T"+row[2]).replace(tzinfo=scope.zone).astimezone(UTC)
                yield item,row,instant
        else:
            rows = db.execute("SELECT uid,payload FROM hub_events WHERE kind=? AND start<=? AND end>=?",
                              (kind,math.ceil(b.timestamp()),math.floor(a.timestamp())))
            for row in rows:
                yield review.from_hub(row),row


def build(db, scope):
    scope.check()
    a,b = boundary(scope.first,scope.zone),boundary(scope.last+timedelta(days=1),scope.zone)
    result = []
    seen = set()
    for record in _scan(db,scope):
        e,row = record[:2]
        start = record[2] if len(record)==3 else e.start.astimezone(UTC)
        end = start if len(record)==3 else e.end.astimezone(UTC)
        if not (a<=start<b if start==end else start<b and end>a):
            continue
        if (e.kind,e.key) in seen:
            continue
        seen.add((e.kind,e.key))
        if len(result)>=MAX_RECORDS:
            raise ValueError("记录过多，请缩小范围；不返回不完整统计。")
        ref=review_sources.Reference(e.kind,e.key,e.revision.hex(),e.end)
        partial,interval,display,details=scoped_metadata(start,end,scope)
        title=SOURCES[e.kind] if partial else e.title
        txt=details if partial else review.source_body(e,row)
        result.append(Evidence(ref,display,title,txt[:MAX_EXCERPT],interval))
    result.sort(key=lambda e:(e.interval[0],e.ref.kind,e.ref.key))
    totals=[]
    for n in range((scope.last-scope.first).days+1):
        day=scope.first+timedelta(days=n)
        lo,hi=boundary(day,scope.zone),boundary(day+timedelta(days=1),scope.zone)
        pc,phone=[],[]
        for e in result:
            x,y=max(lo,e.interval[0]),min(hi,e.interval[1])
            if x>=y: continue
            target=pc if e.ref.kind in ("local","archive") else phone if e.ref.kind=="phone" else None
            if target is not None:
                target.append(dict(start=x.timestamp(),end=y.timestamp()))
        p,m,u=map(lambda r:int(memory.span(r)),(pc,phone,pc+phone))
        totals.append((day,p,m,p+m-u,u))
    candidates=[]
    hits=[]
    for n,e in enumerate(result,1):
        if e.ref.kind in ("notes","audio"):
            for sentence in re.split(r"[\r\n。！？；]+",e.excerpt):
                sentence=sentence.strip()
                if not sentence or len(sentence)>160: continue
                decision=bool(re.search("决定|决策|方案",sentence))
                if decision or ACTION.search(sentence):
                    candidates.append((n,"待确认决定" if decision else "待办候选",sentence))
        hits.append(kb.Hit(e.ref.kind,e.ref.key,e.when[:10],e.when[11:],e.title,e.excerpt,
                           tuple(kb.tags(e.title+" "+e.excerpt)),bytes.fromhex(e.ref.revision),0,0))
    return Report(scope,tuple(result),tuple(totals),tuple(candidates[:100]),kb.conflicts(hits))


def proposal(report,url,model):
    if not report.records or not model.strip():
        raise ValueError("没有证据或模型名称。")
    if len(report.records)>MAX_TOKENS:
        raise ValueError("模型证据超过 60 条，请缩小范围；本地统计完整。")
    items=[f"[{i}] {e.when} {SOURCES[e.ref.kind]} {e.title} {e.excerpt}"
           for i,e in enumerate(report.records,1)]
    query=(f"报告日期 {report.scope.first} — {report.scope.last}；请返回 JSON 对象，"
           '键 order，值为若干对象 {"id":1,"quote":"对应记录逐字引用"}。'
           "只能排列所有编号，不得改写事实或输出额外结论。每个 quote 须为原文至少四字符。")
    body=ai.payload(url,model.strip(),query,items)
    if url.startswith("https:"):
        body["max_tokens"]=2048
    else:
        body.setdefault("options",{})["num_predict"]=2048
    raw=json.dumps(body,ensure_ascii=False,indent=2).encode("utf-8")
    if len(raw)>MAX_BODY:
        raise ValueError("请求超过 32 KB，缩小范围。")
    return raw


def validate_response(report,url,response):
    """Provider output can reorder only; never substitute model-written claims."""
    message=response["choices"][0]["message"] if url.startswith("https:") else response["message"]
    raw=message["content"]
    if not isinstance(raw,str) or len(raw)>MAX_BODY:
        raise ValueError("模型结果无效。")
    data=json.loads(raw)
    if not isinstance(data,dict) or set(data)!={"order"} or not isinstance(data["order"],list):
        raise ValueError("模型结果无效。")
    order=[]
    for item in data["order"]:
        if not isinstance(item,dict) or set(item)!={"id","quote"}:
            raise ValueError("模型包含不受支持的声明。")
        n,q=item["id"],item["quote"]
        if type(n) is not int or not 1<=n<=len(report.records) or n in order:
            raise ValueError("引用编号无效。")
        e=report.records[n-1]
        if not isinstance(q,str) or len(q)<4 or q not in (e.title+" "+e.excerpt):
            raise ValueError("模型引文与原文不符。")
        order.append(n)
    if len(order)!=len(report.records):
        raise ValueError("模型结果遗漏证据。")
    return tuple(order)
