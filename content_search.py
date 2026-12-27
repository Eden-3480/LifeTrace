"""Explicit local literal search, source-scoped and read-only."""
from dataclasses import dataclass
from datetime import date
import hashlib
import heapq
import json
import unicodedata

import hub
import memory


LABELS = {
    "local": "本机电脑", "archive": "导入电脑", "phone": "手机活动",
    "notes": "笔记", "audio": "录音转写", "bill": "账单", "health": "健康",
}
DEFAULT = {"local"}
MAX_SCAN = 50000
MAX_TEXT = 12000000
MAX_RESULTS = 500
MAX_QUERY = 120


def normalized(value):
    return unicodedata.normalize("NFKC", value).casefold()


@dataclass(frozen=True)
class Record:
    kind: str
    key: tuple
    day: str
    stamp: str
    title: str
    body: str
    revision: bytes
    end: int | None = None

    def detail(self):
        return f"{LABELS[self.kind]} · {self.day} {self.stamp}\n{self.title}\n\n{self.body}"

    def hit(self, query):
        body = self.body
        pos = normalized(body).find(query)
        begin = max(0, pos - 40) if pos >= 0 else 0
        snippet = body[begin:begin+180]
        return Hit(self.kind, self.key, self.day, self.stamp, self.title[:180],
                   ("…" if begin else "") + " ".join(snippet.split()) +
                   ("…" if begin+180 < len(body) else ""), self.revision, self.end)


@dataclass(frozen=True)
class Hit:
    kind: str
    key: tuple
    day: str
    stamp: str
    title: str
    snippet: str
    revision: bytes
    end: int | None = None

    def read(self, db):
        current = next(records(db, self.kind, self.day, self.day, self.key), None)
        return current if current and current.revision == self.revision and (self.end is None or current.end >= self.end) else None


def digest(row):
    return hashlib.sha256(json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).digest()


def records(db, kind, first, last, key=None):
    args = (first, last)
    if kind == "notes":
        sql = "SELECT id,day,stamp,title,body FROM notes WHERE day BETWEEN ? AND ?"
        if key is not None:
            sql += " AND id=?"
            args += key
        for row in db.execute(sql, args):
            uid, day, stamp, title, body = row
            yield Record(kind, (uid,), day, stamp, title, body, digest(row))
    elif kind in ("local", "archive"):
        local = kind == "local"
        select = ("a.id,a.day,a.app,a.start,a.end,a.offset,'',tags.category,tags.project "
                  "FROM activity_intervals a LEFT JOIN tags USING(id)" if local else
                  "a.id,a.day,a.app,a.start,a.end,a.offset,a.device,NULL,NULL FROM archive a")
        sql = f"SELECT {select} WHERE a.day BETWEEN ? AND ?"
        if key is not None:
            sql += " AND a.id=?" if local else " AND a.device=? AND a.id=?"
            args += key
        for row in db.execute(sql, args):
            uid, day, app, start, end, offset, device, category, project = row
            stable = (uid,) if local else (device, uid)
            a, b = memory.local(start, offset), memory.local(end, offset)
            detail = f"{a.isoformat()} → {b.isoformat()}\n时长 {memory.fmt(end-start)}\n"
            detail += f"{category or memory.RULES.get(app,'未分类')} · {project or '未标项目'}"
            revision = digest(tuple(row[:4])+tuple(row[5:])) if local else digest(row)
            yield Record(kind, stable, day, a.strftime("%H:%M:%S"), app, detail, revision, end if local else None)
    elif kind in ("phone", "audio", "bill", "health"):
        sql = "SELECT uid,day,payload FROM hub_events WHERE day BETWEEN ? AND ? AND kind=?"
        args += (kind,)
        if key is not None:
            sql += " AND uid=?"
            args += key
        for row in db.execute(sql, args):
            uid, day, payload = row
            e = json.loads(payload)
            info = e["data"]
            stamp = e["end"] if kind == "health" and info["metric"] == "sleep" else e["start"]
            title = hub.describe(e)
            body = f"{e['start']} → {e['end']}"
            if kind == "audio":
                body += "\n\n" + info.get("transcript", "")
            # Never search raw payload, file paths, IDs or pairing material.
            yield Record(kind, (uid,), day, stamp[11:19], title, body, digest(row))
    else:
        raise ValueError("未知来源。")


def search(db, first, last, sources, query):
    """Return exact total and bounded newest hits; reject incomplete scans."""
    text = query.strip()
    if not text or len(text) > MAX_QUERY or not isinstance(first, date) or not isinstance(last, date):
        raise ValueError("请输入 1–120 字的关键词。")
    if first > last or (last-first).days >= 366:
        raise ValueError("请设定 1–366 天的日期范围。")
    if not sources or not set(sources) <= LABELS.keys():
        raise ValueError("请选择需要查找的来源。")
    query = normalized(text)
    scanned = total = chars = 0
    newest = []
    for kind in LABELS:
        if kind not in sources:
            continue
        for record in records(db, kind, first.isoformat(), last.isoformat()):
            scanned += 1
            chars += len(record.title) + len(record.body)
            if chars > MAX_TEXT:
                raise ValueError("本次需查找的文字超过 1200 万字，请缩小日期范围或来源。不展示不完整结果。")
            if scanned > MAX_SCAN:
                raise ValueError("本次源记录超过 5 万条，请缩小日期范围或来源。本次不展示不完整结果。")
            if query in normalized(record.title) or query in normalized(record.body):
                total += 1
                rank = (record.day, record.stamp, record.kind, record.key)
                item = (rank, record.hit(query))
                if len(newest) < MAX_RESULTS:
                    heapq.heappush(newest, item)
                elif rank > newest[0][0]:
                    heapq.heapreplace(newest, item)
    return total, [hit for _, hit in sorted(newest, reverse=True)]


def demo(day):
    from activity import Store
    from datetime import datetime
    store = Store(":memory:")
    now = datetime.combine(day, datetime.min.time()).replace(hour=10).astimezone()
    t = int(now.timestamp())
    offset = int(now.utcoffset().total_seconds()//60)
    store.save("demo-ui", "code.exe", t, t+600, offset)
    with store.db:
        store.db.execute("INSERT INTO tags VALUES (?,?,?)", ("demo-ui", "开发", "星桥"))
        store.db.execute("INSERT INTO archive VALUES (?,?,?,?,?,?,?)",
                         ("示例电脑", "demo-copy", day.isoformat(), "code.exe", t, t+300, offset))
    memory.note(store.db, "星桥 · 课程讨论", "模拟笔记：周五核对数据库课程实验，整理联调样本。", now)
    hub.commit(store.db, [hub.validate(row) for row in hub.demo(day)])
    return store
