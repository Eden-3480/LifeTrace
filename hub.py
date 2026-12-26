"""LifeTrace exchange v1: validation, idempotent imports and a cross-device timeline."""
from collections import Counter,defaultdict
from datetime import date,datetime,timedelta,timezone
import json
import math
import hashlib
import re

import memory

NAMES={"phone":"手机","health":"健康","bill":"账单","audio":"录音","windows":"电脑"}
METRICS={"steps":("步数","count"),"sleep":("睡眠","min"),"exercise":("运动","min"),
         "heart_rate":("心率","bpm"),"calories":("消耗","kcal"),"spo2":("血氧","%")}
DIRECTIONS={"expense":"支出","refund":"退款","income":"收入","other":"其他"}


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS hub_events(
        uid TEXT PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL,
        start INTEGER NOT NULL, end INTEGER NOT NULL, payload TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS hub_day ON hub_events(day,start);
    CREATE TABLE IF NOT EXISTS sync_receipts(uid TEXT PRIMARY KEY, owner TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS sync_owner ON sync_receipts(owner);
    CREATE TABLE IF NOT EXISTS media_links(uid TEXT PRIMARY KEY, digest TEXT NOT NULL, ext TEXT NOT NULL);
    CREATE TRIGGER IF NOT EXISTS media_cleanup AFTER DELETE ON hub_events
    BEGIN
        DELETE FROM media_links WHERE uid=OLD.uid;
    END;
    CREATE TRIGGER IF NOT EXISTS sync_cleanup AFTER DELETE ON hub_events
    BEGIN
        DELETE FROM sync_receipts WHERE uid=OLD.uid;
    END;
    """)


def dump(obj):
    return json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False)


def text(s,size=256,empty=False):
    if not isinstance(s,str) or len(s)>size or "\0" in s or not (empty or s.strip()):
        raise ValueError("文字为空、过长或含有无效字符")
    s.encode()
    return s


def instant(s):
    t=datetime.fromisoformat(text(s,48))
    if not t.tzinfo or abs(t.utcoffset())>timedelta(hours=14):
        raise ValueError("时间必须包含 UTC 偏移")
    return t


def validate(e,local_audio=False):
    if not isinstance(e,dict) or set(e)!={"v","kind","source","device","id","start","end","data"} or type(e["v"])!=int or e["v"]!=1:
        raise ValueError("需要 LifeTrace 中心 v1 字段。电脑 v1 请到检索与复盘导入")
    k=text(e["kind"])
    key=[k,text(e["source"],80),text(e["device"],120),text(e["id"],512)]
    a,b=instant(e["start"]),instant(e["end"])
    if b<a or b-a>timedelta(days=31):
        raise ValueError("时间顺序或持续时间异常")
    data=e["data"]
    if not isinstance(data,dict):
        raise ValueError("缺少事件内容")
    fields={"phone":{"app"},"health":{"metric","origin","value","unit"},
            "bill":{"amount_fen","direction","merchant","category","currency"},
            "audio":{"title","duration_ms","transcript","path"}}
    if k not in fields or set(data)!=fields[k]:
        raise ValueError("事件类型或内容字段错误")
    if k=="phone":
        text(data["app"])
        if b<=a:
            raise ValueError("手机活动必须有起止时间")
    elif k=="health":
        metric=text(data["metric"])
        value=data["value"]
        text(data["origin"])
        if (metric not in METRICS or data["unit"]!=METRICS[metric][1] or type(value) not in (int,float)
                or not math.isfinite(value) or not 0<=value<=1e9
                or metric=="spo2" and value>100 or metric=="steps" and int(value)!=value):
            raise ValueError("健康指标或单位无效")
    elif k=="bill":
        if (text(data["direction"]) not in DIRECTIONS or data["currency"]!="CNY"
                or type(data["amount_fen"])!=int or not 0<=data["amount_fen"]<=10**13):
            raise ValueError("账单金额须为人民币非负整数分")
        text(data["merchant"],512,True)
        text(data["category"],512,True)
    else:
        if data["path"] and not local_audio:
            raise ValueError("JSONL 不接受音频路径，请直接选择本机录音文件")
        text(data["path"],4096,True)
        text(data["title"],512)
        text(data["transcript"],2_000_000,True)
        ms=data["duration_ms"]
        if type(ms)!=int or ms<=0 or abs((b-a).total_seconds()*1000-ms)>1100:
            raise ValueError("录音时长不一致")
    # Sleep belongs to the wake-up date. Keep the complete original interval.
    day=(b if k=="health" and data["metric"]=="sleep" else a).date().isoformat()
    uid=hashlib.sha256(dump(key).encode()).hexdigest()
    return uid,day,k,int(a.timestamp()),int(b.timestamp()),dump(e)


def stage(events,first,last,local_audio=False):
    rows={}
    expired=0
    for i,e in enumerate(events,1):
        try:
            row=validate(e,local_audio)
            if row[1] < (first[row[2]] if isinstance(first,dict) else first):
                expired+=1
                continue
            if row[1]>last:
                raise ValueError("日期晚于今天，请核对时区")
            if row[0] in rows and row!=rows[row[0]]:
                raise ValueError("文件内同一编号的内容不一致")
            rows[row[0]]=row
        except (TypeError,KeyError,OverflowError,OSError,ValueError) as exc:
            raise ValueError(f"第 {i} 条数据无效，{str(exc)[:120]}") from None
    return list(rows.values()),expired


def commit(db,rows,owner=None):
    count=0
    with db:
        for r in rows:
            old=db.execute("SELECT payload FROM hub_events WHERE uid=?",(r[0],)).fetchone()
            if old:
                if old[0]!=r[-1]:
                    raise ValueError("同一来源、设备和编号已有不同内容。整批已取消，请先核查原记录。")
                continue
            db.execute("INSERT INTO hub_events VALUES(?,?,?,?,?,?)",r)
            if owner is not None:
                db.execute("INSERT INTO sync_receipts VALUES(?,?)",(r[0],owner))
            count+=1
    return count


def load_file(path):
    if path.suffix.lower() not in (".jsonl",".ndjson"):
        if path.suffix.lower()==".xml":
            from hub_adapters import _apple
            return _apple(path)
        from hub_adapters import convert
        return convert(path)
    if path.stat().st_size>100*1024*1024:
        raise ValueError("JSONL 超过 100 MB，请分批导入")
    out=[]
    with path.open(encoding="utf-8-sig") as f:
        for i,line in enumerate(f,1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except (ValueError,RecursionError):
                    raise ValueError(f"JSONL 第 {i} 行解析失败") from None
    return out


def money(n):
    return f"¥{n//100}.{n%100:02}"


def value_text(value,unit):
    if unit=="min" and value>=60:
        return f"{int(value//60)} 小时 {int(value%60)} 分"
    suffix={"count":"步","min":"分钟","bpm":"次/分","kcal":"千卡"}.get(unit,unit)
    return f"{value:,.2f}".rstrip("0").rstrip(".")+" "+suffix


def describe(e):
    k,d=e["kind"],e["data"]
    if k in ("windows","phone"):
        return d["app"]+"   "+memory.fmt(int((instant(e["end"])-instant(e["start"])).total_seconds()))
    if k=="health":
        label,unit=METRICS[d["metric"]]
        return f'{label}   {value_text(d["value"],unit)}   ·   {d["origin"]}'
    if k=="bill":
        return f'{DIRECTIONS[d["direction"]]}   {money(d["amount_fen"])}   {d["category"]}   {d["merchant"]}'
    return f'{d["title"]}   {memory.fmt(d["duration_ms"]//1000)}   '+("附转写" if d["transcript"] else "无转写")


def timeline(db,first,last):
    rows=[]
    for uid,day,k,start,end,payload in db.execute("SELECT * FROM hub_events WHERE day BETWEEN ? AND ?",(first,last)):
        rows.append(dict(uid=uid,day=day,kind=k,start=start,end=end,event=json.loads(payload)))
    for table,dev in [("activity_intervals","'本机'"),("archive","device")]:
        for i,day,app,a,b,off,device in db.execute(f"SELECT id,day,app,start,end,offset,{dev} FROM {table} WHERE day BETWEEN ? AND ?",(first,last)):
            e=dict(v=1,id=i,device=device,source="windows.foreground",kind="windows",
                   start=memory.local(a,off).isoformat(),end=memory.local(b,off).isoformat(),data=dict(app=app))
            rows.append(dict(uid="",day=day,kind="windows",start=a,end=b,event=e))
    return sorted(rows,key=lambda r:r["start"],reverse=True)


def summary(rows):
    use=[r for r in rows if r["kind"] in ("phone","windows")]
    phone=[r for r in use if r["kind"]=="phone"]
    audio=[r for r in rows if r["kind"]=="audio"]
    bills=Counter()
    groups=defaultdict(list)
    for r in rows:
        e=r["event"]
        d=e["data"]
        if r["kind"]=="bill":
            bills[d["direction"]]+=d["amount_fen"]
        if r["kind"]=="health":
            groups[(d["metric"],d["origin"],e["device"],e["source"])].append(d["value"])
    primary=[("电脑与手机去重",memory.fmt(memory.span(use))),("手机前台",memory.fmt(memory.span(phone))),
             ("录音合计",memory.fmt(sum(r["event"]["data"]["duration_ms"] for r in audio)//1000)),
             ("支出（未扣退款）",money(bills["expense"]))]
    lines=[f"{name}   {val}" for name,val in primary]
    lines+=["收入 "+money(bills["income"])+"   ·   退款 "+money(bills["refund"])+"   ·   其他 "+money(bills["other"])]
    for (m,origin,device,source),vals in sorted(groups.items(),key=lambda p:list(METRICS).index(p[0][0])):
        name,unit=METRICS[m]
        if m in ("heart_rate","spo2"):
            value="均值 "+value_text(sum(vals)/len(vals),unit)
        else:
            value=value_text(sum(vals),unit)
        lines.append(f"{name} {value}   ·   {origin} / {device} / {source}   ·   {len(vals)} 条")
    return primary,lines


def demo(day):
    base=datetime.combine(day,datetime.min.time(),tzinfo=timezone(timedelta(hours=8)))
    records=[]
    def add(k,source,device,t,n,**data):
        a=base+timedelta(minutes=t)
        records.append(dict(v=1,kind=k,source=source,device=device,id=f"demo-{day}-{len(records)}",
                            start=a.isoformat(),end=(a+timedelta(minutes=n)).isoformat(),data=data))
    for metric,t,n,val in [("sleep",-30,455,455),("steps",420,60,1250),("heart_rate",472,0,78),
                            ("exercise",1020,30,30),("calories",1020,30,186),("steps",1020,30,3380)]:
        add("health","health_connect","模拟手机",t,n,metric=metric,origin="模拟 OPPO 健康",unit=METRICS[metric][1],value=val)
    add("audio","watch_audio","模拟手表",540,45,title="课程讨论.m4a",duration_ms=2700000,
        path="",transcript="模拟逐字稿：周五前完成数据库课程实验，整理联调样本。")
    add("phone","android_usage","模拟手机",550,20,app="com.example.notes")
    add("phone","android_usage","模拟手机",720,10,app="com.example.pay")
    add("bill","wechat","模拟账户",723,0,amount_fen=1850,direction="expense",merchant="校园餐厅",category="餐饮",currency="CNY")
    add("bill","alipay","模拟账户",1065,0,amount_fen=320,direction="expense",merchant="便利店",category="饮品",currency="CNY")
    return records
