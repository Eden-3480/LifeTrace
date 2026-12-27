"""Offline lexical retrieval. Vector indexing is an explicit, separate operation."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import hashlib
import heapq
import json
import math
import re
import unicodedata

import hub
import memory
from memory_digest import ACTION, DAILY, PERIOD

SOURCES = {"notes":"笔记", "audio":"录音", "local":"电脑", "archive":"导入活动",
           "phone":"手机", "bill":"账单", "health":"健康"}
ALIASES = (
    ("会议","开会","例会","碰头","讨论","会谈","评审"),
    ("任务","待办","跟进","需要","提醒","计划","安排","行动项","todo"),
    ("消费","支出","花费","花了","付款","买了","开销","花销"),
    ("开发","代码","编程","写程序","vscode","code.exe"),
    ("测试","联调","验证","验收","试用"),
    ("故障","问题","报错","异常","失败","bug"),
    ("录音","语音","转写","音频"), ("睡眠","睡觉","睡了","休息"),
    ("运动","锻炼","健身"), ("步数","走了","走路"),
)
TAG = re.compile(r"(?<![a-zA-Z0-9._])([@#])(\[[^\]\r\n]{1,100}\]|[\w\-·]{1,40}(?![\w\-·]))")
LABEL = re.compile(r"(人物|联系人|项目)[：:]\s*([\w\-·]{1,40})(?![\w\-·])")
ISO = re.compile(r"(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)")
DIGITS = str.maketrans("零〇一二两三四五六七八九","001223456789")
CHINESE_DATE = re.compile(
    r"(?<![0-9零〇一二三四五六七八九])(?:([0-9零〇一二三四五六七八九]{4})年)?"
    r"([0-9一二两三四五六七八九十]{1,3})月([0-9一二两三四五六七八九十]{1,3})[日号]")
REL = re.compile(r"前天|昨天|今天|[上这本](?:周|星期|礼拜)(?:一(?!共|起)|[二三四五六日天])?|上个月|上月|这个月|本月|"
                 r"(?:最近|过去|近)(\d{1,4}|[一二两三四五六七八九十]{1,3})(天|周)")
PHRASE = re.compile(r'“([^”]+)”|"([^"]+)"')
LITERAL = re.compile("|".join([PHRASE.pattern,TAG.pattern,LABEL.pattern]))
CONCEPT = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9][a-z0-9._-]*")
FILL = re.compile(r"最近|比较|对比|这段时间|我们|帮我|查一下|查找|有关|关于|哪些|什么|多少|多久|什么时候|有没有|怎么样|做了|用了|事情|发生|进展|情况|相关|记录|总结|分别|一起|提到|以及|[的呢吗和跟我与了在有什么是]")
LIMIT = 120
SCAN_LIMIT = 200000


def norm(text):
    return unicodedata.normalize("NFKC",text).casefold()


def tags(text):
    result = {s+(t[1:-1] if t.startswith("[") else t) for s,t in TAG.findall(text)}
    result.update(("#" if label=="项目" else "@")+t for label,t in LABEL.findall(text))
    return tuple(sorted(result))


def marker(tag):
    return tag if TAG.fullmatch(tag) else tag[0]+"["+tag[1:]+"]"


def number(value):
    value=value.translate(DIGITS)
    if "十" not in value:
        return int(value)
    tens,ones=value.split("十",1)
    if len(tens)>1 or len(ones)>1 or "十" in ones:
        raise ValueError("请用阿拉伯数字指定日期。")
    return int(tens or 1)*10+int(ones or 0)


def calendar_dates(question,today):
    """A month and day without a year refers to its most recent occurrence."""
    def convert(m):
        year,month,day=m.groups()
        month,day=number(month),number(day)
        try:
            if year:
                return date(number(year),month,day).isoformat()
            # Validate the date against a leap year before walking back.
            date(2000,month,day)
            y=today.year-int((month,day)>(today.month,today.day))
            while y>0:
                try:
                    return date(y,month,day).isoformat()
                except ValueError:  # 29 February
                    y-=1
        except ValueError:
            pass
        raise ValueError("日期无效，请核对年月日。")
    return CHINESE_DATE.sub(convert,question)


def date_terms(question):
    plain=LITERAL.sub(" ",question)
    return [m[0] for m in REL.finditer(plain)] or [m[0] for m in re.finditer(
        ISO.pattern+"|"+CHINESE_DATE.pattern,plain)]


def periods(question, today, fallback=30):
    """One natural range, or a pair compared separately. ISO endpoints are inclusive."""
    # Protect dates used as part of a literal phrase, person or project name.
    token="\uE000"
    while token in question:
        token+="\uE001"
    literals=iter(m[0] for m in LITERAL.finditer(question))
    question=LITERAL.sub(token,question)
    def restore(plain):
        return re.sub(token,lambda _:next(literals),plain).strip()
    question=calendar_dates(question,today)
    dates = ISO.findall(question)
    if dates:
        if len(dates)>2 or REL.search(question):
            raise ValueError("请用一个日期或两个起止日期。")
        try:
            a,b = date.fromisoformat(dates[0]),date.fromisoformat(dates[-1])
        except ValueError:
            raise ValueError("日期无效，请使用 YYYY-MM-DD。") from None
        if a>b or (b-a).days>=365:
            raise ValueError("请按先后顺序输入日期，范围最多 365 天。")
        rest = re.sub(r"\d{4}-\d\d-\d\d\s*(?:至|到|~|～|—|-)\s*(?=\d{4}-)"," ",question)
        return [(a,b)], restore(ISO.sub(" ",rest))
    ranges = []
    monday = today-timedelta(days=today.weekday())
    month = today.replace(day=1)
    prev = month-timedelta(days=1)
    fixed = {"今天":(today,today),"本周":(monday,today),"上周":(monday-timedelta(days=7),monday-timedelta(days=1)),
             "本月":(month,today),"上月":(prev.replace(day=1),prev)}
    for i,name in enumerate(("昨天","前天"),1):
        day = today-timedelta(days=i)
        fixed[name]=(day,day)
    for m in REL.finditer(question):
        if m[1]:
            n = number(m[1])
            n *= 7 if m[2]=="周" else 1
            if not 1<=n<=365:
                raise ValueError("请使用 1 到 365 天的时间范围。")
            span = today-timedelta(days=n-1),today
        else:
            name=m[0].replace("星期","周").replace("礼拜","周").replace("这周","本周")
            if name[:2] in ("上周","本周") and len(name)==3:
                day=fixed[name[:2]][0]+timedelta(days="一二三四五六日".index(name[2].replace("天","日")))
                span=(day,day)
            else:
                span=fixed[{"上个月":"上月","这个月":"本月"}.get(name,name)]
        if span not in ranges:
            ranges.append(span)
    if len(ranges)>2:
        raise ValueError("一次最多对比两个时段。")
    ranges.sort()
    if len(ranges)==2 and ranges[0][1]>=ranges[1][0]:
        raise ValueError("两个时段重叠，请换用分开的时间范围。")
    return ranges or [(today-timedelta(days=fallback-1),today)], restore(REL.sub(" ",question))


@dataclass(frozen=True)
class Record:
    kind: str
    uid: tuple
    day: str
    stamp: str
    title: str
    body: str
    project: str = ""
    expense: int | None = None
    interval: tuple | None = None

    def original(self):
        return f"{self.day} {self.stamp}  ·  {SOURCES[self.kind]}\n{self.title}\n\n{self.body}".strip()


# All column and table names are fixed. User input is always a bound parameter.
def records(db, kind, dates, uid=None):
    if kind == "notes":
        sql = "SELECT * FROM notes WHERE day BETWEEN ? AND ? AND title NOT LIKE ? AND title NOT LIKE ?"
        args = (*dates,DAILY+"%",PERIOD+"%")
        if uid:
            sql += " AND id=?"
            args += uid
        for r in db.execute(sql,args):
            yield Record(kind,(r["id"],),r["day"],r["stamp"],r["title"],r["body"])
    elif kind in ("local","archive"):
        local = kind=="local"
        table = "activity_intervals LEFT JOIN tags USING(id)" if local else "archive"
        sql = f"SELECT * FROM {table} WHERE day BETWEEN ? AND ?"
        args = dates
        if uid:
            sql += " AND id=?" if local else " AND device=? AND id=?"
            args += uid
        for r in db.execute(sql,args):
            key = (r["id"],) if local else (r["device"],r["id"])
            stamp = memory.local(r["start"],r["offset"]).strftime("%H:%M:%S")
            project = (r["project"] or "") if local else ""
            cat = memory.category(r) if local else memory.RULES.get(r["app"],"未分类")
            detail = f'{cat}  {project}  {memory.fmt(r["end"]-r["start"])}'
            yield Record(kind,key,r["day"],stamp,r["app"],detail,project,interval=(r["start"],r["end"]))
    elif kind in hub.NAMES and kind!="windows":
        sql = "SELECT * FROM hub_events WHERE day BETWEEN ? AND ? AND kind=?"
        args = (*dates,kind)
        if uid:
            sql += " AND uid=?"
            args += uid
        for r in db.execute(sql,args):
            e = json.loads(r["payload"])
            d = e["data"]
            when = e["end"] if d.get("metric")=="sleep" else e["start"]
            expense = d["amount_fen"] if d.get("direction")=="expense" else None
            yield Record(kind,(r["uid"],),r["day"],when[11:19],hub.describe(e),d.get("transcript",""),
                         expense=expense,interval=(r["start"],r["end"]) if kind=="phone" else None)


@dataclass(frozen=True)
class Hit:
    kind: str
    uid: tuple
    day: str
    stamp: str
    title: str
    snippet: str
    entities: tuple
    revision: bytes
    period: int
    score: int

    def text(self):
        return f"{self.day} {self.stamp} {SOURCES[self.kind]}  {self.title}  {self.snippet}".strip()

    def read(self,db):
        item=next(records(db,self.kind,(self.day,self.day),self.uid),None)
        if not item or revision(item)!=self.revision:
            return None
        return item.original()


def revision(item):
    return hashlib.sha256(repr(item).encode("utf8")).digest()


class Query:
    def __init__(self, text):
        self.phrases=tuple(norm(a or b) for a,b in PHRASE.findall(text))
        text=PHRASE.sub(" ",text)
        self.required = {norm(t) for t in tags(text)}
        clean = norm(TAG.sub(" ",LABEL.sub(" ",text)))
        self.associations = bool(re.search("谁|哪些人|哪些项目|什么项目|哪些同事|哪些成员|关联人物",clean))
        if self.associations:
            clean = re.sub("谁|哪些人|哪些项目|什么项目|哪些同事|哪些成员|关联人物|负责|参与|一起|关联|涉及|有关|合作"," ",clean)
        clean = re.sub("如何|怎样|做过|有过|事情|内容|一共"," ",clean)
        self.action = bool(re.search("待办|要做|跟进|任务|计划|提醒",clean))
        self.bills = bool(re.search("花了多少钱|花了多少|支出多少|消费多少|总支出",clean))
        self.duration = bool(re.search("多久|多长时间|多少小时",clean))
        clean = re.sub("花了多少钱|花了多少|支出多少|消费多少|总支出|多少钱|多长时间|多少小时|要做"," ",clean)
        tokens = CONCEPT.findall(FILL.sub(" ",clean))
        self.direct = {t for t in tokens if len(t)>1 or t.isascii()}
        self.direct.update(self.phrases)
        self.positive=[(neg,pos) for neg,pos in (("未完成","完成"),("未通过","通过"),("未确认","确认"))
                       if pos in self.direct]
        self.related = {word for group in ALIASES if any(w in clean for w in group) for word in group}
        self.pairs = {t[i:i+2] for t in self.direct if re.fullmatch("[一-鿿]+",t) for i in range(len(t)-1)}
        self.any = not self.direct and not self.related and not self.action and not self.bills and not self.duration
        if self.any:
            self.direct.update(t for t in tokens if t not in ("上","下","月","周","天","都","做","用"))
            self.any = not self.direct

    def score(self,item,confirmed=()):
        if self.bills and item.expense is None or self.duration and not item.interval:
            return None
        entities = set(tags(item.title+"\n"+item.body)) if item.kind in ("notes","audio") else set()
        if item.project:
            entities.add("#"+item.project)
        entities.update(confirmed)
        if self.required and not self.required.issubset({norm(e) for e in entities}):
            return None
        title = norm(SOURCES[item.kind]+" "+item.title)
        body = norm(item.body)
        if self.phrases and any(p not in body and p not in norm(item.title) for p in self.phrases):
            return None
        def weight(t):
            return 2 if t in title else 1 if t in body else 0
        hits = [(weight(t)*w,t) for group,w in ((self.direct,12),(self.related,4),(self.pairs,1))
                for t in group if t in title or t in body]
        score = sum(s for s,_ in hits)
        if self.action and ACTION.search(item.body+" "+item.title):
            score += 7
        if self.any or (not self.direct and (self.bills or self.duration)):
            score += 1
        # Keep opposite states available for comparison, but rank affirmative
        # statements ahead of records whose only match is embedded in a negation.
        for negative,positive in self.positive:
            combined=title+"\n"+body
            if negative in combined and positive not in combined.replace(negative,""):
                score=min(1,score)
        matches = [(w, -body.index(t)) for w,t in hits if t in body]
        matches.extend((100,-body.index(p)) for p in self.phrases if p in body)
        pos = -max(matches)[1] if matches else 0
        start = max(0,pos-64)
        snippet = ("…" if start else "")+item.body[start:start+300]+("…" if start+300<len(item.body) else "")
        return score, tuple(sorted(entities)[:40]),snippet


@dataclass
class Group:
    first: str
    last: str
    count: int = 0
    expenses: int = 0
    intervals: list = field(default_factory=list)
    candidates: list = field(default_factory=list)

    def bounds(self):
        return self.first if self.first==self.last else f"{self.first} 至 {self.last}"


@dataclass
class Result:
    question: str
    groups: list
    hits: list
    pool: list
    query: Query
    context: tuple = ()

    def answer(self):
        lines = []
        for i,g in enumerate(self.groups):
            chosen = [(j,h) for j,h in enumerate(self.hits,1) if h.period==i]
            lines.append(g.bounds()+f"    ·    匹配 {g.count} 条")
            if not chosen:
                lines.append("所选来源没有匹配的记录。")
            elif self.query.bills:
                lines.append("匹配支出合计 "+hub.money(g.expenses)+"（未扣退款）")
            elif self.query.duration:
                lines.append("合并重叠前台时段  "+memory.fmt(memory.span(g.intervals)))
            if self.query.associations and chosen:
                links=defaultdict(list)
                for n,h in chosen:
                    for tag in h.entities:
                        if norm(tag) not in self.query.required:
                            links[tag].append(f"[{n}]")
                lines.append("同条记录提及（不推断职责）")
                lines.extend([tag+" "+"".join(indices) for tag,indices in list(links.items())[:12]]
                             or ["列出的记录中没有其他明确标记。"])
            for j,h in chosen[:4]:
                lines.append(f"[{j}]  {h.day}  {h.title}\n{h.snippet[:180]}".rstrip())
            lines.append("")
        return "\n".join(lines).rstrip()


def associations(db):
    import entities
    return entities.index(db)


def confirmed(snapshot,item):
    if not snapshot:
        return ()
    import entities
    return entities.confirmed(snapshot,item)


def search(db,question,sources,today=None,fallback=30,context=()):
    if not question.strip() or not sources:
        raise ValueError("请填写问题并选择至少一个来源。")
    today=today or date.today()
    ranges,plain = periods(question,today,fallback)
    if context:
        if not date_terms(question):
            for earlier in reversed(context):
                if date_terms(earlier):
                    ranges=periods(earlier,today,fallback)[0]
                    break
        if not tags(PHRASE.sub(" ",plain)):
            for earlier in reversed(context):
                prior=tags(PHRASE.sub(" ",earlier))
                if prior:
                    plain=" ".join(marker(t) for t in prior)+" "+plain
                    break
            else:
                # Carry an untagged topic forward for an elliptical follow-up.
                if Query(plain).any or plain.strip("？? ") in ("然后呢","还有呢","之后呢"):
                    plain=periods(context[-1],today,fallback)[1]
    query = Query(plain)
    groups = [Group(a.isoformat(),b.isoformat()) for a,b in ranges]
    scanned = 0
    links=associations(db)
    for i,g in enumerate(groups):
        for kind in SOURCES:
            if kind not in sources:
                continue
            for item in records(db,kind,(g.first,g.last)):
                scanned += 1
                if scanned>SCAN_LIMIT:
                    raise ValueError("超过 20 万条记录，请缩短时段或减少来源。")
                match = query.score(item,confirmed(links,item))
                if match is None:
                    continue
                score, entities, snippet = match
                if score:
                    g.count += 1
                    g.expenses += item.expense or 0
                    if item.interval:
                        g.intervals.append(dict(start=item.interval[0],end=item.interval[1]))
                key=(score,item.day,item.stamp,scanned)
                if len(g.candidates)<LIMIT or key>g.candidates[0][0]:
                    hit=Hit(kind,item.uid,item.day,item.stamp,item.title[:120],snippet,entities,revision(item),i,score)
                    heapq.heappush(g.candidates,(key,hit))
                    if len(g.candidates)>LIMIT:
                        heapq.heappop(g.candidates)
    pool=[h for g in groups for _,h in sorted(g.candidates,reverse=True)[:LIMIT//len(groups)]]
    return Result(question,groups,[h for h in pool if h.score],pool,query,tuple(context))


def rerank(vectors,pool,groups):
    if not isinstance(vectors,list) or len(vectors)!=len(pool)+1:
        raise ValueError()
    def unit(v):
        if not isinstance(v,list) or not v or len(v)>16384 or any(type(x) not in (int,float) or not math.isfinite(x) for x in v):
            raise ValueError()
        length = math.hypot(*v)
        if not length or not math.isfinite(length):
            raise ValueError()
        return [x/length for x in v]
    q=unit(vectors[0])
    scores=defaultdict(list)
    for vector,h in zip(vectors[1:],pool,strict=True):
        cosine = sum(x*y for x,y in zip(q,unit(vector),strict=True))
        scores[h.period].append((cosine,h))
    return [(s,h) for i in range(groups) for s,h in
            sorted(scores[i],key=lambda pair:pair[0],reverse=True)[:8//groups]]


def shortlist(hits,groups):
    return [h for i in range(groups) for h in [x for x in hits if x.period==i][:8//groups]]


def cited(text,size):
    """Check reference numbering only. The user still needs to check the evidence."""
    if not isinstance(text,str) or not text.strip():
        raise ValueError()
    refs=set()
    for line in text.strip().splitlines():
        if not line.strip():
            continue
        ids = re.findall(r"\[([1-9][0-9]?)\]", line)
        if not ids or line.count("[")!=len(ids) or line.count("]")!=len(ids):
            raise ValueError()
        refs.update(int(n) for n in ids)
    if not refs or max(refs)>size:
        raise ValueError()
    return refs


NEGATIVE=re.compile(r"未能|未完成|不支持|不允许|没有|未通过|失败|取消|禁止|不能|否决|未确认|不同意|未使用|未采用")
NUMBER=re.compile(r"\d+(?:[.,]\d+)*")


def verify(text,hits):
    """Require an exact evidence span per claim; reject unsupported figures and obvious polarity changes."""
    cited(text,len(hits))
    quotes={}
    for line in text.splitlines():
        if not line.strip():
            continue
        m=re.fullmatch(r"(.+?)\s*\[(\d+)\]\s*「([^「」]+)」[。. ]*",line.strip())
        if not m or "[" in m[1] or "]" in m[1]:
            raise ValueError("缺少逐条引文")
        claim,idx,quote=m[1].strip(),int(m[2]),m[3].strip()
        hit=hits[idx-1]
        if not claim or len(quote)<4 or not (quote in hit.snippet or quote in hit.title):
            raise ValueError("引文不存在")
        if not set(NUMBER.findall(claim))<=set(NUMBER.findall(hit.day+" "+hit.stamp+" "+quote)):
            raise ValueError("数字缺少依据")
        if bool(NEGATIVE.search(claim))!=bool(NEGATIVE.search(quote)):
            raise ValueError("结论可能相反")
        quotes.setdefault(idx,quote)
    return quotes


STATUS=(("未完成","完成"),("未通过","通过"),("失败","成功"),("取消","确认"))


def conflicts(hits):
    """Surface opposing status words on records sharing an explicit project or person."""
    seen={}
    for i,h in enumerate(hits,1):
        text=h.title+" "+h.snippet
        for negative,positive in STATUS:
            if negative not in text and positive not in text:
                continue
            for tag in h.entities:
                key=(tag,negative)
                polarity=negative in text
                if key in seen and seen[key][0]!=polarity:
                    return f"{tag} 的状态表述不同 [{seen[key][1]}] [{i}]，可能有进展或冲突，请按日期核对。"
                seen[key]=(polarity,i)
    return ""


def example(today):
    from activity import Store
    store = Store(":memory:")
    monday = today-timedelta(days=today.weekday())
    for ago,title,text in [
        (7,"接口评审","@小林 #星桥 讨论离线备份，决定先用加密归档。"),
        (4,"同步联调","@小林 @小周 #星桥 完成手机测试，待办：核对手表断线重连。"),
        (0,"交付检查","@小林 #星桥 手表重连验证通过，周五前完成安装包说明。"),
        (0,"活动准备","@小周 #读书会 需要准备分享提纲。")]:
        memory.note(store.db,title,text,datetime.combine(monday-timedelta(days=ago),datetime.min.time()))
    return store
