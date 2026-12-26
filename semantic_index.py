"""Optional chunk vectors inside the existing encrypted SQLite snapshot. No secondary files."""
from array import array
from dataclasses import dataclass
import heapq
import json
import math

import knowledge as kb

MODEL="bge-m3"
URL="http://127.0.0.1:11434/api/embed"
WIDTH=480
STEP=400
MAX_CHUNKS=16384
BATCH=16


def init(db):
    # No executescript: it would implicitly commit the caller's transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS semantic_vectors(
        kind TEXT, source_id TEXT, device TEXT, day TEXT, revision BLOB,
        pos INTEGER, vector BLOB NOT NULL, PRIMARY KEY(kind,source_id,device,pos)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS semantic_day ON semantic_vectors(day,kind)")
    for table,where in (
        ("notes","kind='notes' AND source_id=OLD.id"),
        ("activity_intervals","kind='local' AND source_id=OLD.id"),
        ("tags","kind='local' AND source_id=OLD.id"),
        ("archive","kind='archive' AND source_id=OLD.id AND device=OLD.device"),
        ("hub_events","kind=OLD.kind AND source_id=OLD.uid")):
        for action in ("UPDATE","DELETE","INSERT"):
            ref=where.replace("OLD.","NEW.") if action=="INSERT" else where
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS sem_{table}_{action}
                AFTER {action} ON {table} BEGIN DELETE FROM semantic_vectors WHERE {ref}; END""")


def count(db):
    row=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_vectors'").fetchone()
    return db.execute("SELECT count(*) FROM semantic_vectors").fetchone()[0] if row else 0


def available(db,result,sources):
    if not count(db):
        return False
    return any(db.execute("""SELECT 1 FROM semantic_vectors
        WHERE day BETWEEN ? AND ? AND kind=? LIMIT 1""",(g.first,g.last,k)).fetchone()
        for g in result.groups for k in sources)


def key(item):
    return (item.kind,item.uid[-1],item.uid[0] if len(item.uid)>1 else "")


@dataclass(frozen=True)
class Segment:
    kind: str
    uid: tuple
    day: str
    rev: bytes
    pos: int
    text: str


def plan(db,sources,first,last,limit=512):
    init(db)
    if not sources or first>last:
        raise ValueError("请选择来源并检查起止日期。")
    result=[]
    for kind in kb.SOURCES:
        if kind not in sources:
            continue
        for item in kb.records(db,kind,(first,last)):
            rev=kb.revision(item)
            done={r[0] for r in db.execute("""SELECT pos FROM semantic_vectors
                  WHERE kind=? AND source_id=? AND device=? AND revision=?""",(*key(item),rev))}
            for pos in range(0,max(1,len(item.body)-WIDTH+STEP),STEP):
                if pos in done:
                    continue
                text=f"{kb.SOURCES[kind]}  {item.title[:160]}\n{item.body[pos:pos+WIDTH]}"
                result.append(Segment(kind,item.uid,item.day,rev,pos,text))
                if len(result)>=limit:
                    return result
    return result


def valid(db,segments):
    checked=set()
    for part in segments:
        identity=(part.kind,part.uid)
        if identity in checked:
            continue
        item=next(kb.records(db,part.kind,(part.day,part.day),part.uid),None)
        if not item or kb.revision(item)!=part.rev:
            return False
        checked.add(identity)
    return True


def normalize(v):
    if not isinstance(v,list) or not 1<=len(v)<=2048 or any(
            type(x) not in (float,int) or not math.isfinite(x) for x in v):
        raise ValueError("无效向量。")
    n=math.hypot(*v)
    if not n or not math.isfinite(n):
        raise ValueError("向量长度无效。")
    return array("f",(x/n for x in v))


def commit(db,segments,vectors):
    if not segments or len(vectors)!=len(segments) or not valid(db,segments):
        raise ValueError("资料变更或返回数量不符，请重新预览。")
    packed=[normalize(v).tobytes() for v in vectors]
    dim=db.execute("SELECT length(vector) FROM semantic_vectors LIMIT 1").fetchone()
    if len(set(map(len,packed)))>1 or (dim and len(packed[0])!=dim[0]):
        raise ValueError("模型维度变化，请清空并重建索引。")
    if count(db)+len(segments)>MAX_CHUNKS:
        raise ValueError("本地索引已达容量上限，请清理或缩小范围。")
    with db:
        db.executemany("INSERT OR REPLACE INTO semantic_vectors VALUES (?,?,?,?,?,?,?)",
                       [(*key(s),s.day,s.rev,s.pos,raw) for s,raw in zip(segments,packed)])


def body(texts):
    # Local only. The exact JSON bytes are shown before the first batch runs.
    return json.dumps({"model":MODEL,"input":texts,"keep_alive":"3m","truncate":False},
                      ensure_ascii=False,indent=2).encode()


def hybrid(db,result,sources,vector):
    """Semantic search scans all indexed chunks in the authorized scope, independent of the lexical shortlist."""
    if not count(db):
        return []
    q=normalize(vector)
    links=kb.associations(db)
    ranked=[]
    for i,g in enumerate(result.groups):
        top=[]
        serial=0
        for kind in kb.SOURCES:
            if kind not in sources:
                continue
            rows=db.execute("""SELECT * FROM semantic_vectors WHERE kind=? AND day BETWEEN ? AND ?
                    ORDER BY source_id,device,pos""",(kind,g.first,g.last))
            previous=item=match=None
            for _,uid,device,day,rev,pos,raw in rows:
                identity=(uid,device)
                if identity!=previous:
                    previous=identity
                    ids=(device,uid) if kind=="archive" else (uid,)
                    item=next(kb.records(db,kind,(day,day),ids),None)
                    match=None
                    if item and rev==kb.revision(item):
                        match=result.query.score(item,kb.confirmed(links,item))
                if match is None:
                    continue
                if len(raw)!=4*len(q):
                    raise ValueError("模型维度不一致，请重建索引。")
                v=array("f",raw)
                if not .999 < math.hypot(*v) < 1.001:
                    raise ValueError("无效索引，请重建。")
                cosine=sum(a*b for a,b in zip(q,v))
                score,entities,_=match
                chunk=item.body[pos:pos+WIDTH]
                # Bounded keyword bonus never removes semantically relevant older records.
                bonus=min(.10,score*.002) + (.045 if any(t in kb.norm(chunk) for t in result.query.direct) else 0)
                serial+=1
                hit=kb.Hit(kind,item.uid,day,item.stamp,item.title[:120],chunk,entities,rev,i,score)
                heapq.heappush(top,(cosine+bonus,serial,cosine,hit))
                if len(top)>64:
                    heapq.heappop(top)
        # Preserve recall for recent records that have not yet been embedded.
        used=set()
        selection=[]
        for _,_,sim,h in sorted(top, reverse=True):
            if (h.kind,h.uid) in used:
                continue
            used.add((h.kind,h.uid))
            selection.append((sim,h))
        for h in result.hits:
            if h.period==i and (h.kind,h.uid) not in used and h.kind in sources:
                selection.append((None,h))
        cap=8//len(result.groups)
        if len(selection)>cap and any(s is None for s,_ in selection):
            selection=selection[:cap-1]+[next(pair for pair in selection if pair[0] is None)]
        ranked.extend(selection[:cap])
    return ranked
