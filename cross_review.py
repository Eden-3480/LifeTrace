"""Read-only temporal joins. Source identity always includes its table and full key."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import heapq
import json

import hub
import memory
import review_stats
from memory_digest import DAILY, PERIOD


LABELS = {
    "local": "本机",
    "archive": "导入电脑",
    "phone": "手机",
    "notes": "笔记",
    "audio": "录音",
    "bill": "账单",
    "health": "健康",
}
MAX_ANCHORS = 200
MAX_MATCHES = 120
MAX_BROWSE = 8 * MAX_MATCHES
TITLE = PERIOD + "跨设备回顾 · "


def short(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(frozen=True)
class Event:
    kind: str
    key: tuple
    start: datetime
    end: datetime
    title: str
    excerpt: str
    revision: bytes
    app: str = ""

    def when(self, zone):
        a, b = self.start.astimezone(zone), self.end.astimezone(zone)
        left = a.strftime("%m-%d %H:%M:%S")
        if a == b:
            return left
        return left + " – " + b.strftime("%H:%M:%S" if a.date() == b.date() else "%m-%d %H:%M:%S")


def event(kind, key, a, b, title, body, original, app=""):
    digest = hashlib.sha256(hub.dump(original).encode()).digest()
    return Event(kind, key, a, b, short(title, 160), short(body[:600], 180), digest, app)


def from_hub(row):
    uid, payload = row
    e = json.loads(payload)
    data = e["data"]
    a, b = hub.instant(e["start"]), hub.instant(e["end"])
    title = {"audio": data.get("title"), "phone": data.get("app")}.get(e["kind"]) or hub.describe(e)
    return event(e["kind"], (uid,), a, b, title, data.get("transcript", ""), e, data.get("app", ""))


def from_note(row):
    uid, day, stamp, title, body = row
    # Legacy notes have no offset. Interpret wall time in this computer's local zone.
    a = datetime.fromisoformat(day + "T" + stamp).astimezone()
    return event("notes", (uid,), a, a, title, body, tuple(row))


def from_pc(kind, row):
    uid, device, app, a, b, offset, category, project = row
    key = (device, uid) if kind == "archive" else (uid,)
    title = " · ".join(x for x in (app, category, project) if x)
    # Local capture prolongs the same interval on each tick. Retain the
    # captured end in Event.end but bind its revision to all other fields.
    raw = (uid, device, app, a, offset, category, project) if kind == "local" else tuple(row)
    return event(kind, key, memory.local(a, offset), memory.local(b, offset), title, "", raw, app)


PC = {
    "local": """SELECT id,'',app,start,end,offset,category,project
                FROM activity_intervals LEFT JOIN tags USING(id)""",
    "archive": "SELECT id,device,app,start,end,offset,NULL,NULL FROM archive",
}
NOTES = "SELECT id,day,stamp,title,body FROM notes WHERE title NOT LIKE ? AND title NOT LIKE ?"
SKIP = (DAILY + "%", PERIOD + "%")


def anchors(db, day, kind, query="", page=0):
    """One page plus a sentinel. Search full text, never local paths or device metadata."""
    if page < 0:
        raise ValueError("页码无效。")
    if kind == "audio":
        sql = "SELECT uid,payload FROM hub_events WHERE day=? AND kind='audio'"
        args = (day,)
        fields = ("json_extract(payload,'$.data.title')", "json_extract(payload,'$.data.transcript')")
        order, convert = "start DESC,uid", from_hub
    elif kind == "notes":
        sql, args = NOTES + " AND day=?", (*SKIP, day)
        fields = ("title", "body")
        order, convert = "stamp DESC,id", from_note
    else:
        raise ValueError("请选择录音或笔记。")
    query = query.strip()
    if query:
        sql += " AND (" + " OR ".join(f"instr(lower({field}),lower(?))>0" for field in fields) + ")"
        args += (query, query)
    rows = db.execute(
        sql + f" ORDER BY {order} LIMIT ? OFFSET ?", (*args, MAX_ANCHORS + 1, page * MAX_ANCHORS)
    )
    return [convert(row) for row in rows]


def referenced(db, kind, uid):
    if kind == "audio":
        row = db.execute(
            "SELECT uid,payload FROM hub_events WHERE uid=? AND kind='audio'", (uid,)
        ).fetchone()
        return from_hub(row) if row else None
    if kind == "notes":
        row = db.execute(NOTES + " AND id=?", (*SKIP, uid)).fetchone()
        return from_note(row) if row else None
    return None


def playback_hit(db, item):
    """Use the same original and revision checks as a knowledge search hit."""
    import knowledge

    day = item.start.date().isoformat()
    record = next(knowledge.records(db, item.kind, (day, day), item.key), None)
    if record is None:
        return None
    return knowledge.Hit(
        record.kind,
        record.uid,
        record.day,
        record.stamp,
        record.title,
        record.body[:160],
        (),
        knowledge.revision(record),
        0,
        0,
    )


def check_choices(db, items):
    """Check inactive dropdown entries without loading up to 200 transcripts again."""
    if not items:
        return
    keys = [item.key[0] for item in items]
    params = ",".join("?" for _ in keys)
    if items[0].kind == "notes":
        rows = db.execute(f"SELECT id,title FROM notes WHERE id IN ({params})", keys)
        current = {uid: short(title, 160) for uid, title in rows}
        valid = all(current.get(item.key[0]) == item.title for item in items)
    else:
        # Hub events are immutable under their uid.
        sql = f"SELECT count(*) FROM hub_events WHERE kind='audio' AND uid IN ({params})"
        valid = db.execute(sql, keys).fetchone()[0] == len(keys)
    if not valid:
        raise ValueError("候选记录已变动。")


def source_row(db, kind, key):
    """Look up an exact identity, using fixed SQL and bound values only."""
    if kind == "notes":
        # Existing notes changed to a reserved title are edited, not missing.
        # Anchor search still excludes generated notes in anchors/referenced.
        row = db.execute("SELECT id,day,stamp,title,body FROM notes WHERE id=?", key).fetchone()
        return (from_note(row), row) if row else (None, None)
    if kind in PC:
        clause = " WHERE device=? AND id=?" if kind == "archive" else " WHERE id=?"
        row = db.execute(PC[kind] + clause, key).fetchone()
        return (from_pc(kind, row), row) if row else (None, None)
    if kind in {"audio", "phone", "health", "bill"}:
        row = db.execute(
            "SELECT uid,payload FROM hub_events WHERE kind=? AND uid=?", (kind, *key)
        ).fetchone()
        return (from_hub(row), row) if row else (None, None)
    raise ValueError("来源无效。")


def source_body(item, row):
    if item.kind == "notes":
        return row[4]
    if item.kind in PC:
        # User compares the exact time span originally displayed, not data
        # added by a later tracker tick.
        duration = int((item.end - item.start).total_seconds())
        return f"{row[2]}   {memory.fmt(duration)}\n分类  {row[6] or '—'}   项目  {row[7] or '—'}"
    e = json.loads(row[1])
    if item.kind == "audio":
        return e["data"]["transcript"] or "没有已保存的转写。"
    return hub.describe(e)


def original(db, item):
    """Re-read the exact source, allowing only monotonic end growth on local capture."""
    current, row = source_row(db, item.kind, item.key)
    if current == item or (
        current is not None and item.kind == "local"
        and current.revision == item.revision and current.end >= item.end
    ):
        return source_body(item, row)
    raise ValueError("记录已变化或删除，请重新查找。")


@dataclass(frozen=True)
class Match:
    item: Event
    relation: str
    seconds: float

    def label(self):
        if self.relation == "同时":
            return "同时"
        duration = (
            memory.fmt(int(self.seconds))
            if self.seconds >= 1
            else ("不足 1 秒" if self.seconds else "紧邻")
        )
        return f"{self.relation} · {duration}"


def compare(anchor, item):
    # Half-open durations; a zero-duration record represents a single instant.
    a, b = anchor.start, anchor.end
    c, d = item.start, item.end
    if d < a or (d == a and c < d):
        return Match(item, "之前", (a - d).total_seconds())
    if c > b or (c == b and a < b):
        return Match(item, "之后", (c - b).total_seconds())
    overlap = (min(b, d) - max(a, c)).total_seconds()
    return Match(item, "重叠" if overlap > 0 else "同时", overlap)


@dataclass(frozen=True)
class NearbySnapshot:
    """Reviewable evidence is bounded; total counts and statistics are not."""
    matches: list
    count: int
    full_summary: str


def nearby(db, anchor, sources, minutes):
    """Compatibility: return up to 120 prioritized matches and the total count."""
    result = _nearby(db, anchor, sources, minutes, MAX_MATCHES, False)
    return result.matches, result.count


def nearby_snapshot(db, anchor, sources, minutes):
    return _nearby(db, anchor, sources, minutes, MAX_BROWSE, True)


def _nearby(db, anchor, sources, minutes, display_limit, collect_stats):
    if minutes not in (0, 5, 15, 30, 60):
        raise ValueError("时间范围无效。")
    original(db, anchor)
    sources = set(sources)
    if not sources.issubset(LABELS):
        raise ValueError("来源无效。")
    lo = anchor.start - timedelta(minutes=minutes)
    hi = anchor.end + timedelta(minutes=minutes)
    # SQLite hub timestamps have whole-second precision. Refine against the
    # original offset-aware instants, including sub-second values, below.
    bounds = (int(hi.timestamp()) + 1, int(lo.timestamp()) - 1)

    def candidates():
        for kind in PC:
            if kind in sources:
                for row in db.execute(PC[kind] + " WHERE start<=? AND end>=?", bounds):
                    yield from_pc(kind, row)
        if "notes" in sources:
            first, last = lo.astimezone().date(), hi.astimezone().date()
            for row in db.execute(
                NOTES + " AND day BETWEEN ? AND ?", (*SKIP, first.isoformat(), last.isoformat())
            ):
                yield from_note(row)
        kinds = sorted(sources & {"audio", "phone", "health", "bill"})
        if kinds:
            params = ",".join("?" for _ in kinds)
            sql = f"SELECT uid,payload FROM hub_events WHERE kind IN ({params}) AND start<=? AND end>=?"
            for row in db.execute(sql, (*kinds, *bounds)):
                yield from_hub(row)

    count = 0
    stats = review_stats.FullStats(anchor) if collect_stats else None

    def selected():
        nonlocal count
        for item in candidates():
            if item.kind == anchor.kind and item.key == anchor.key:
                continue
            m = compare(anchor, item)
            if m.relation in ("同时", "重叠") or (minutes and m.seconds <= minutes * 60):
                count += 1
                if stats is not None:
                    stats.add(m)
                yield m

    def priority(m):
        during = m.relation in ("同时", "重叠")
        return (
            not during,
            -m.seconds if during else m.seconds,
            abs((m.item.start - anchor.start).total_seconds()),
            m.item.kind,
            m.item.key,
        )

    matches = heapq.nsmallest(display_limit, selected(), key=priority)
    matches.sort(key=lambda m: (m.item.start, m.item.kind, m.item.key))
    return NearbySnapshot(matches, count, stats.text() if stats is not None else "")


def draft(anchor, matches, *, limited=False):
    zone = anchor.start.tzinfo
    lines = [
        f"{anchor.start.date()}   {LABELS[anchor.kind]} · {anchor.title}",
        anchor.when(zone) + "   UTC" + anchor.start.strftime("%z"),
        "以下为同一时段或邻近记录，时间相近不能证明存在因果关系。",
    ]
    if limited:
        lines.append("附近记录过多，以下仅统计已列出的勾选项。")
    if matches:
        lines.extend(["", review_stats.summary(anchor, matches)])
    if anchor.excerpt:
        lines.extend(["", "摘录   " + anchor.excerpt])
    lines.extend(["", "逐条依据"])
    for i, m in enumerate(matches, 1):
        r = m.item
        lines.append(f"[{i}] {r.when(zone)}   {LABELS[r.kind]} · {r.title}   {m.label()}")
        if r.excerpt:
            lines.append("    " + r.excerpt)
    return "\n".join(lines)


def example(day):
    from activity import Store

    store = Store(":memory:")
    a = datetime.combine(day, datetime.min.time()).replace(hour=10).astimezone()
    base = int(a.timestamp())
    offset = int(a.utcoffset().total_seconds() / 60)
    store.save("demo-a", "日历.exe", base - 540, base - 180, offset)
    store.save("demo-b", "编辑器.exe", base + 90, base + 900, offset)
    memory.note(
        store.db,
        "星桥 · 评审结论",
        "周五前整理联调结果，补充断网测试。",
        (a + timedelta(minutes=22)).replace(tzinfo=None),
    )
    rows = []
    for i, (index, start, end) in enumerate(((6, 0, 20), (7, 4, 10), (2, 14, 14), (9, 25, 25))):
        e = hub.demo(day)[index]
        e.update(
            start=(a + timedelta(minutes=start)).isoformat(),
            end=(a + timedelta(minutes=end)).isoformat(),
        )
        if i == 0:
            e["data"].update(
                title="星桥 · 项目评审",
                transcript="先验证断网续传，再整理联调结果。",
                duration_ms=1200000,
            )
        elif i == 1:
            e["data"]["app"] = "移动文档"
        rows.append(hub.validate(e))
    hub.commit(store.db, rows)
    return store
