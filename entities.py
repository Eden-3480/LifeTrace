"""On-device entity suggestions. Only reviewed labels and source references are saved."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import re

import knowledge as kb

KINDS = ("人物", "项目", "地点", "待办")
PREFIX = {"人物": "@", "项目": "#"}
PERSON = re.compile(r"(?:与|和|跟|找|通知|联系|请|由)\s*([\u4e00-\u9fff]{2,4}?)(?=一起|见面|开会|负责|讨论|确认|在|到|沟通|核对|同步|对接|，|。|\s|$)")
PLACE = re.compile(r"(?:地点[：:]|位置[：:]|会议室[：:]|(?:前往|在|到))\s*([\w·-]{2,16}?)(?=开会|讨论|碰面|见面|办公|集合|出差|，|。|、|；|\s|$)")
PROJECT = re.compile(r"《([^《》\n]{1,32})》项目|([\w·-]{2,16})项目(?:组|会议|启动|进展|[，。；\s]|$)")
TASK = re.compile(r"(?:待办|提醒|记得|需要|跟进|请尽快|前完成|\btodo\b)[：: \t]*([^。，！？；\n]{2,28})", re.I)


def suggest(record):
    """Heuristics are offered for review only, never silently accepted."""
    labels = {}
    def add(kind, name):
        name = name.strip()
        if name and len(name)<=50 and not any(c in name for c in "[]\r\n\t@#\0"):
            labels[kind,name] = None
    if record.project:
        add("项目", record.project)
    if record.kind in ("notes","audio"):
        text = record.title+"\n"+record.body
        for tag in kb.tags(text):
            add("人物" if tag[0]=="@" else "项目",tag[1:])
        for kind, pattern in zip(KINDS,(PERSON,PROJECT,PLACE,TASK)):
            for match in pattern.finditer(text):
                add(kind,match[1] or match[2])
                if len(labels)>=80:
                    break
    return tuple(labels)[:80]


@contextmanager
def atomic(db):
    # A nested SAVEPOINT never commits the caller's transaction.
    db.execute("SAVEPOINT entity_edit")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO entity_edit")
        raise
    finally:
        db.execute("RELEASE entity_edit")


def exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entity_links'").fetchone() is not None


def initialize(db):
    if exists(db):
        return
    db.execute("""CREATE TABLE entity_links (
        source TEXT NOT NULL, device TEXT NOT NULL, uid TEXT NOT NULL, revision BLOB NOT NULL,
        kind TEXT NOT NULL, alias TEXT NOT NULL, name TEXT NOT NULL,
        PRIMARY KEY(source,device,uid,kind,alias))""")
    # INSERT also covers SQLite's REPLACE when recursive triggers are disabled.
    for table,source in (("notes","'notes'"),("activity_intervals","'local'"),
                         ("tags","'local'"),("archive","'archive'"),("hub_events","{row}.kind")):
        for action in ("DELETE","UPDATE","INSERT"):
            row = "NEW" if action=="INSERT" else "OLD"
            dev = row+".device" if table=="archive" else "''"
            key = row+(".uid" if table=="hub_events" else ".id")
            db.execute(f"""CREATE TRIGGER entities_{table}_{action} AFTER {action} ON {table}
                         BEGIN DELETE FROM entity_links WHERE source={source.format(row=row)}
                         AND device={dev} AND uid={key}; END""")


def identity(item):
    return item.kind, item.uid[0] if item.kind=="archive" else "", item.uid[-1]


def index(db):
    result = defaultdict(list)
    if exists(db):
        for source,device,uid,rev,kind,alias,name in db.execute("SELECT * FROM entity_links ORDER BY kind,name,alias"):
            result[source,device,uid].append((rev,kind,alias,name))
    return dict(result)


def links(snapshot,item):
    values = snapshot.get(identity(item))
    if not values:
        return {}
    revision = kb.revision(item)
    return {(kind,alias): name for rev,kind,alias,name in values if rev==revision}


def confirmed(snapshot,item):
    values = set()
    for (kind,alias),name in links(snapshot,item).items():
        if kind in PREFIX:
            values.update((PREFIX[kind]+name,PREFIX[kind]+alias))
    return tuple(sorted(values))


def label(name):
    name = name.strip()
    if not 1<=len(name)<=50 or any(c in "[]@#" or not c.isprintable() for c in name):
        raise ValueError("名称需为 1–50 字，不能含换行、@、# 或方括号。")
    return name


def validate(db,item):
    original = next(kb.records(db,item.kind,(item.day,item.day),item.uid),None)
    if not original or kb.revision(original)!=kb.revision(item):
        raise ValueError("原始记录已变更，请刷新后重试。")


def save(db,item,kind,alias,name):
    if kind not in KINDS:
        raise ValueError("请选择关联类型。")
    alias,name = label(alias),label(name)
    with atomic(db):
        validate(db,item)
        initialize(db)
        db.execute("INSERT OR REPLACE INTO entity_links VALUES (?,?,?,?,?,?,?)",
                   (*identity(item),kb.revision(item),kind,alias,name))


def remove(db,item,kind,alias):
    with atomic(db):
        validate(db,item)
        db.execute("""DELETE FROM entity_links WHERE source=? AND device=? AND uid=?
                      AND kind=? AND alias=?""",(*identity(item),kind,alias))


def merge(db,kind,old,new):
    new = label(new)
    if old==new or kind not in KINDS:
        raise ValueError("请输入不同的统一名称。")
    with atomic(db):
        return db.execute("UPDATE entity_links SET name=? WHERE kind=? AND name=?",
                          (new,kind,old)).rowcount


@dataclass(frozen=True)
class Reference:
    source: str
    uid: tuple
    day: str
    stamp: str
    title: str
    revision: bytes
    entities: tuple

    def read(self,db):
        item = next(kb.records(db,self.source,(self.day,self.day),self.uid),None)
        if item and kb.revision(item)==self.revision:
            return item
        raise ValueError("原始记录已变更，请刷新后重试。")


def scan_records(db, records, query=""):
    """Legacy label view projected from records already verified by caller."""
    term = kb.norm(query.strip())
    snapshot = index(db)
    refs = []
    for scanned,rec in enumerate(records,1):
        if scanned>50000:
            raise ValueError("记录超过 5 万条，请缩短时段或减少来源。")
        known = links(snapshot,rec)
        if term and not any(term in kb.norm(v) for v in (rec.title,rec.body,*known.values(),
                                                         *(alias for kind,alias in known))):
            continue
        names = tuple(sorted(set((kind,name) for (kind,alias),name in known.items())))
        refs.append(Reference(rec.kind,rec.uid,rec.day,rec.stamp,rec.title[:80],kb.revision(rec),names))
    return sorted(refs,key=lambda r:(r.day,r.stamp,r.source,r.uid),reverse=True)


def scan(db,dates,sources,query=""):
    """Keep 2.0 API; UI uses the authorized scoped record adapter."""
    return scan_records(db,(rec for source in sources for rec in kb.records(db,source,dates)),query)

def groups(refs):
    result=defaultdict(list)
    for ref in refs:
        for key in ref.entities:
            result[key].append(ref)
    return dict(result)


def neighbors(rows,center):
    return Counter(k for ref in rows if center in ref.entities for k in ref.entities if k!=center)


def example(today):
    import hub
    import memory
    from activity import Store
    store=Store(":memory:")
    db=store.db
    for i,title,text in [(3,"需求讨论","与小林在上海开会，项目：星桥。需要检查备份。"),
                         (2,"联调记录","@小周 #星桥 地点：深圳。待办：核对录音。"),
                         (0,"项目交接","联系小林确认新方案，项目：星桥。需要整理使用说明。")]:
        day=(today-timedelta(days=i)).isoformat()
        memory.note(db,title,text,datetime.fromisoformat(day+"T14:00:00"))
        if i:
            item=next(kb.records(db,"notes",(day,day)))
            for kind,name in suggest(item):
                save(db,item,kind,name,name)
    day=today-timedelta(days=1)
    clip=hub.demo(day)[6]
    clip["data"].update(title="星桥会议.m4a",transcript="@小周 @小林 #星桥 完成录音验收。")
    hub.commit(db,[hub.validate(clip)])
    item=next(kb.records(db,"audio",(day.isoformat(),day.isoformat())))
    for kind,name in suggest(item):
        save(db,item,kind,name,name)
    return store


def merge_scoped(db,kind,old,new,refs):
    """Legacy UI renames only source revisions explicitly shown in its filter."""
    new=label(new)
    if old==new or kind not in KINDS:raise ValueError('请输入不同的统一名称。')
    count=0
    with atomic(db):
        for ref in refs:
            item=ref.read(db)
            count+=db.execute('UPDATE entity_links SET name=? WHERE source=? AND device=? AND uid=? AND revision=? AND kind=? AND name=?',(new,*identity(item),kb.revision(item),kind,old)).rowcount
    return count
