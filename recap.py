"""Local rolling reviews. Rebuild from the retained records, never from an older summary."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import re

import hub
import memory
from memory_digest import ACTION, DAILY, PERIOD

WINDOWS = (7, 30, 90, 365)


@dataclass
class Review:
    body: str
    days: dict


def example(end, length):
    from activity import Store
    store = Store(":memory:")
    for i,ago in enumerate((0,1,3,4,6,length+1,length+4)):
        day = end-timedelta(days=ago)
        events = hub.demo(day)
        events[1]["data"]["value"] += i*100
        events[-1]["data"]["amount_fen"] += i*50
        hub.commit(store.db,[hub.validate(e) for e in events])
        if ago in (1,4):
            memory.note(store.db,"手表测试","下周整理录音联调结果，核对健康数据。",
                        datetime.combine(day,datetime.min.time()))
    return store


def _records(db, first, last, term):
    """Stream matching entries, keeping file paths and transport identifiers out of excerpts."""
    term = term.casefold()
    args = first, last
    for day, stamp, title, body in db.execute("""
            SELECT day,stamp,title,body FROM notes WHERE day BETWEEN ? AND ?
            AND title NOT LIKE ? AND title NOT LIKE ? ORDER BY day DESC,stamp DESC,id""",
            (*args, DAILY+"%", PERIOD+"%")):
        if not term or term in title.casefold() or term in body.casefold():
            yield day, stamp, "笔记", title, body, None
    for day, kind, start, end, payload in db.execute("""
            SELECT day,kind,start,end,payload FROM hub_events
            WHERE day BETWEEN ? AND ? ORDER BY day DESC,start DESC""", args):
        event = json.loads(payload)
        label, title = hub.NAMES[kind], hub.describe(event)
        body = event["data"].get("transcript","")
        if term and not any(term in field.casefold() for field in (label,title,body)):
            continue
        yield day, event["start"][11:16], label, title, body, (kind,start,end,event)
    for row in db.execute("""
            SELECT day,app,start,end,offset,category,project FROM activity_intervals
            LEFT JOIN tags USING(id) WHERE day BETWEEN ?1 AND ?2
            UNION ALL SELECT day,app,start,end,offset,NULL,NULL FROM archive
            WHERE day BETWEEN ?1 AND ?2 ORDER BY day DESC,start DESC""", args):
        day, app, start, end, offset, _, project = row
        title = "  ".join((app, memory.category(row), project or "", memory.fmt(end-start)))
        if not term or term in title.casefold() or term in "电脑":
            yield day, memory.local(start,offset).strftime("%H:%M"), "电脑", title, "", (
                "windows",start,end,{"data":{"app":app}})


def excerpt(text, term, limit=130):
    pos = text.casefold().find(term.casefold()) if term else 0
    start = max(0,pos-24)
    part = " ".join(text[start:start+limit].split())
    return ("…" if start else "") + part + ("…" if start+limit<len(text) else "")


def details(db, day, term):
    lines = []
    counts = Counter()
    for _, stamp, label, title, body, _ in _records(db,day,day,term.strip()):
        counts[label] += 1
        if counts[label] <= 50:
            lines.append(f"{stamp}   {label}   {title}" + ("\n"+excerpt(body,term,600) if body else ""))
    return "\n\n".join(sorted(lines,reverse=True)) or "原记录已变更，请重新生成。"


class Totals:
    def __init__(self):
        self.days = defaultdict(Counter)
        self.spans = defaultdict(list)
        self.apps, self.cash = Counter(), Counter()
        self.health = defaultdict(lambda: [0,0])
        self.clips = 0
        self.tasks, self.samples = {}, []

    def load(self, db, first, last, term, collect):
        for day, stamp, label, title, body, data in _records(db,first,last,term):
            self.days[day][label] += 1
            if collect and (label in ("笔记","录音") or term):
                ref = f"{day} {stamp}  {label}"
                if len(self.samples)<20:
                    self.samples.append((ref,excerpt(title,term,80),excerpt(body,term)))
                if len(self.tasks)<12:
                    for s in re.split(r"[\n。！？；]+",title+"\n"+body):
                        if ACTION.search(s) and (not term or term.casefold() in s.casefold()):
                            self.tasks.setdefault(s.strip()[:160],ref)
                            if len(self.tasks)==12:
                                break
            if data is None:
                continue
            kind, start, end, event = data
            d = event["data"]
            if kind in ("windows","phone"):
                self.spans[label].append(dict(start=start,end=end))
                self.apps[d["app"]] += end-start
            elif kind=="audio":
                self.clips += d["duration_ms"]
            elif kind=="bill":
                self.cash[d["direction"]] += d["amount_fen"]
            elif kind=="health" and collect:
                key = d["metric"],d["origin"],event["device"],event["source"]
                pair = self.health[key]
                pair[0] += d["value"]
                pair[1] += 1
        return self

    def summary(self):
        if not self.days:
            return "无记录"
        parts = [name+" "+memory.fmt(memory.span(self.spans[name]))
                 for name in ("电脑","手机") if self.spans[name]]
        if self.clips:
            parts.append("录音 "+memory.fmt(self.clips//1000))
        if self.cash:
            parts.extend(hub.DIRECTIONS[key]+" "+hub.money(self.cash[key])
                         for key in ("expense","refund","income","other") if key in self.cash)
        parts.append(f"共 {sum(sum(v.values()) for v in self.days.values())} 条")
        return "   ·   ".join(parts)


def review(db, end, length, term=""):
    if length not in WINDOWS:
        raise ValueError("请选择支持的时间范围")
    term = term.strip()
    first = end-timedelta(days=length-1)
    cut = first-timedelta(days=length)
    # Bound synchronous work on the SQLite owner thread; no partial totals.
    for table in ("hub_events","activity_intervals","archive","notes"):
        if db.execute(f"SELECT 1 FROM {table} WHERE day BETWEEN ? AND ? LIMIT 1 OFFSET 50000",
                      (cut.isoformat(),end.isoformat())).fetchone():
            raise ValueError("含前期的单表记录超过 5 万条，请缩短回顾范围。")
    now = Totals().load(db,first.isoformat(),end.isoformat(),term,True)
    if not now.days:
        return Review("",{})
    prev = Totals().load(db,cut.isoformat(),(first-timedelta(days=1)).isoformat(),term,False)
    heading = f"{first} 至 {end}    ·    {length} 天回顾"
    lines = [heading+("    ·    匹配「"+term+"」" if term else ""),
             f"本期有记录 {len(now.days)} / {length} 天     前期 {len(prev.days)} / {length} 天",
             "按已有记录统计。缺失不代表零，支出未扣退款，电脑和手机各自合并重叠时段。",
             "", "本期    "+now.summary(),f"前期    {prev.summary()}",
             f"前期范围    {cut} 至 {first-timedelta(days=1)}"]
    if now.apps:
        lines.extend(["","常用应用    "+"    ·    ".join(k for k,_ in now.apps.most_common(5))])
    if now.health:
        lines.extend(["","健康记录    /    按来源与设备分组，不跨组相加"])
        sources = {}
        for (metric,origin,device,source),(total,count) in sorted(now.health.items())[:24]:
            name,unit = hub.METRICS[metric]
            value = "平均 "+hub.value_text(total/count,unit) if metric in ("heart_rate","spo2") else hub.value_text(total,unit)
            number = sources.setdefault((origin,device,source),len(sources)+1)
            lines.append(f"{name}  {value}    ·    来源 {number}  {origin}    ·    {count} 条")
        if len(now.health)>24:
            lines.append("仅列前 24 组指标。")
    if now.tasks:
        lines.extend(["","待办线索    /    请核实是否已经完成"])
        lines.extend(f"□  {task}    （{ref}）" for task,ref in now.tasks.items())
    if now.samples:
        lines.extend(["","记录摘录    /    按日期回查更多"])
        lines.extend(f"{ref}    {title}    {sample}" for ref,title,sample in sorted(now.samples,reverse=True))
    days = {d:dict(now.days[d]) for d in sorted(now.days,reverse=True)}
    return Review("\n".join(lines),days)
