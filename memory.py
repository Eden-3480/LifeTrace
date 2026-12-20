"""Local, offline activity analysis. Imported data never changes the collector clock."""
import json
import re
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone


def local(t, offset):
    return datetime.fromtimestamp(t, timezone(timedelta(minutes=offset)))

DEFAULTS = {
    "开发": "code.exe pycharm64.exe idea64.exe devenv.exe windowsterminal.exe",
    "浏览": "chrome.exe msedge.exe firefox.exe",
    "文档": "winword.exe excel.exe powerpnt.exe wps.exe notepad.exe obsidian.exe",
    "文件管理": "explorer.exe",
}
RULES = {app: name for name, apps in DEFAULTS.items() for app in apps.split()}


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS tags(id TEXT PRIMARY KEY, category TEXT, project TEXT);
        CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY, day TEXT, stamp TEXT, title TEXT, body TEXT);
        CREATE TABLE IF NOT EXISTS archive(device TEXT, id TEXT, day TEXT, app TEXT, start INTEGER,
            end INTEGER, offset INTEGER, PRIMARY KEY(device,id));
        CREATE INDEX IF NOT EXISTS archive_day ON archive(day);
        CREATE INDEX IF NOT EXISTS notes_day ON notes(day);
        CREATE TRIGGER IF NOT EXISTS clean_tags AFTER DELETE ON activity_intervals
            BEGIN DELETE FROM tags WHERE id=OLD.id; END;
    """)


def parse(raw, device, first, last):
    result = {}
    if len(raw)>12*1024*1024:
        raise ValueError("文件超过 12 MB，请拆分后重试")
    for i,line in enumerate(raw.decode("utf-8-sig").splitlines(),1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
            dev, app, key, off = (e[k] for k in ("device_id","app_id","event_id","utc_offset_min"))
            if (e["schema_version"]!=1 or e["source"]!="windows.foreground"
                    or not re.fullmatch(r"[\w.-]{1,100}",dev)
                    or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,200}\.exe',app)
                    or type(off)!=int or abs(off)>840):
                raise ValueError
            key = str(uuid.UUID(key))
            a,b = (datetime.fromisoformat(e[k]) for k in ("start_utc","end_utc"))
            if any(t.utcoffset()!=timedelta(0) or t.microsecond for t in (a,b)):
                raise ValueError
            start,end = int(a.timestamp()),int(b.timestamp())
            d = local(start,off).date()
            if end<=start or local(end-1,off).date()!=d:
                raise ValueError
        except (TypeError,KeyError,ValueError,OverflowError,OSError,AttributeError,RecursionError):
            raise ValueError(f"第 {i} 行不符合 Windows 活动 v1 格式") from None
        if not first<=d<=last:
            raise ValueError(f"第 {i} 行超出本机保留期或在未来，请先核对日期与保留设置")
        if dev==device:
            raise ValueError("这是本机导出的记录，不能重复作为其他设备导入")
        record = (dev,key,d.isoformat(),app.lower(),start,end,off)
        if (dev,key) in result and result[dev,key]!=record:
            raise ValueError(f"第 {i} 行事件编号冲突")
        result[dev,key] = record
    if not result:
        raise ValueError("文件没有事件")
    return list(result.values())


def ingest(db, records):
    count = 0
    with db:
        for r in records:
            old = db.execute("SELECT * FROM archive WHERE device=? AND id=?",r[:2]).fetchone()
            if old and tuple(old)!=r:
                raise ValueError("同一编号对应不同记录，已取消本次导入")
            if not old:
                db.execute("INSERT INTO archive VALUES(?,?,?,?,?,?,?)",r)
                count += 1
    return count


def note(db,title,body,now=None):
    now = now or datetime.now()
    with db:
        db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",
                   (str(uuid.uuid4()),now.date().isoformat(),now.strftime("%H:%M:%S"),title,body))


def span(records):
    total = 0
    end = None
    for r in sorted(records,key=lambda x:x["start"]):
        a,b = r["start"],r["end"]
        total += max(0,b-max(a,end if end is not None else a))
        end = max(b,end if end is not None else b)
    return total


def fmt(s):
    return f"{s//3600:02}:{s//60%60:02}:{s%60:02}"


def category(r):
    return r["category"] or RULES.get(r["app"],"未分类")


def question(text,today):
    """Parse only bounded, supported activity questions. Never generate SQL."""
    q=re.sub(r"\s+","",text).strip("？?")
    first=last=today
    if q.startswith("昨天"):
        first=last=today-timedelta(days=1)
        q=q[2:]
    elif q.startswith("今天"):
        q=q[2:]
    elif q.startswith("上周"):
        last=today-timedelta(days=today.weekday()+1)
        first=last-timedelta(days=6)
        q=q[2:]
    elif q.startswith("本周"):
        first=today-timedelta(days=today.weekday())
        q=q[2:]
    elif m:=re.match(r"(?:最近|近)([1-9]\d?|七|三十)天",q):
        n=m[1].replace("三十","30").replace("七","7")
        first=last-timedelta(days=int(n)-1)
        q=q[m.end():]
    else:
        raise ValueError("请用今天、昨天、本周、上周或近7天开头。")
    if q in ("哪个应用用得最多","哪个软件用得最多","用了哪些应用","做了什么","用了多久","哪天最忙","哪天用得最多"):
        term=""
    elif m:=re.fullmatch(r"(.+?)(?:用了多久|用了多长时间|花了多久|多长时间|多久)",q):
        term=m[1].rstrip("用")
        term={"vscode":"code.exe","edge":"msedge.exe","记事本":"notepad.exe"}.get(term.lower(),term)
    else:
        raise ValueError("可问时间和应用排行，例如「昨天 Edge 用了多久」或「本周哪个应用用得最多」。")
    return first.isoformat(),last.isoformat(),term


def analyze(db,first,last,term="",include=True):
    sql = """SELECT day,app,start,end,offset,category,project,'本机' AS origin,a.id
        FROM activity_intervals a LEFT JOIN tags USING(id) WHERE day BETWEEN ?1 AND ?2"""
    if include:
        sql += """ UNION ALL SELECT day,app,start,end,offset,NULL,NULL,device,id
            FROM archive WHERE day BETWEEN ?1 AND ?2"""
    records = db.execute(sql+" ORDER BY start DESC",(first,last))
    keyword = "".join(term.casefold().split())
    def match(*fields):
        return keyword in "".join(" ".join(f or "" for f in fields).casefold().split())
    rows = [r for r in records if any(match(item) for item in (r["app"],category(r),r["project"],r["origin"]))]
    notes = [r for r in db.execute("SELECT * FROM notes WHERE day BETWEEN ? AND ? ORDER BY day DESC,stamp DESC",(first,last))
             if match(r["title"],r["body"])]
    return rows,notes


def report(rows,notes,first,last,term):
    out = [f"{first} 至 {last}    ·    {term or '全部记录'}",
           f"活跃时间（重叠去重） {fmt(span(rows))}    |    {len(rows)} 段活动    |    {len(notes)} 条笔记"]
    if not rows and not notes:
        return "\n".join(out+["未找到匹配记录。请调整关键词或日期范围。"])
    if rows:
        apps=Counter()
        for r in rows:
            apps[r["app"]]+=r["end"]-r["start"]
        top,amount=apps.most_common(1)[0]
        out.append(f"应用累计时长最高    {top}   {fmt(amount)}")
        groups = {}
        for r in rows:
            groups.setdefault(r["day"],[]).append(r)
        days = {day:span(items) for day,items in groups.items()}
        peak = max(days,key=days.get)
        out += [f"活跃时间最多的一天    {peak}   {fmt(days[peak])}", "", "每日趋势"]
        for d in sorted(days):
            out.append(f"{d}    {fmt(days[d])}   "+"▰"*max(1,round(18*days[d]/days[peak])))
        out += ["","各项时长按片段累加，跨设备可能重叠。未手动标注的分类由应用名推测。"]
        for name,fn in (("用途",category),("应用",lambda r:r["app"]),("项目",lambda r:r["project"])):
            totals = Counter()
            for r in rows:
                if fn(r):
                    totals[fn(r)] += r["end"]-r["start"]
            if totals:
                out += ["",name]+[f"  {k}    {fmt(v)}" for k,v in totals.most_common(12)]
    out += ["","活动依据（最近 50 段）"]
    for r in rows[:50]:
        t = local(r["start"],r["offset"]).strftime("%m-%d %H:%M")
        out.append(f'{t}   {fmt(r["end"]-r["start"])}   {r["app"]}   {category(r)}   {r["project"] or ""}   [{r["origin"]} / {r["id"][:8]}]')
    if notes:
        out += ["","笔记命中（最近 30 条，仅显示标题）"]+[f'{r["day"]} {r["stamp"]}   {r["title"]}' for r in notes[:30]]
    return "\n".join(out)
