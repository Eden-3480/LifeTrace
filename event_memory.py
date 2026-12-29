"""Local, on-demand event drafts based on explicit source selections."""
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
import re

import hub
import memory
import review_stats
from memory_digest import ACTION, DAILY, IGNORE, PERIOD, SPLIT


SOURCES = {"local": "本机电脑", "archive": "导入电脑", "phone": "手机活动",
           "audio": "录音转写", "notes": "笔记"}
DEFAULT = frozenset({"local"})
SAVED = PERIOD + "事件草稿 · "
MAX_SOURCES = 4000
MAX_EVENTS = 240
MAX_TEXT = 8_000_000
MAX_EDGES = 64
MAX_GROUP_TIME = timedelta(hours=2)
DAY = timedelta(days=1)
UTC = timezone.utc
PROJECT = re.compile(r"(?:^|[\s（(])#([\w·-]{2,40})(?=$|[^\w·-])")


class GenerationLimit(ValueError):
    """Bound local interactive work without returning partial statistics."""


def _flat(value, limit):
    value = " ".join(value.split())
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _digest(value):
    return hashlib.sha256(hub.dump(value).encode()).hexdigest()


def _boundary(day, zone):
    stamp = datetime.combine(day, time.min, tzinfo=zone)
    # A naive stamp uses the actual local offset at that date, not today's offset.
    return stamp.astimezone(UTC)


def _project(title, body):
    hits = {m.group(1) for m in PROJECT.finditer(title + "\n" + body[:4000])}
    return next(iter(hits)) if len(hits) == 1 else ""


@dataclass(frozen=True)
class Source:
    kind: str
    key: tuple[str, ...]
    start: datetime
    end: datetime
    title: str
    app: str = ""
    project: str = ""
    excerpt: str = ""
    candidates: tuple[str, ...] = ()
    revision: str = ""

    def identity(self):
        return self.kind, self.key

    def label(self):
        return SOURCES[self.kind]


def _text_source(kind, key, start, end, title, body, revision):
    body = body[:4000]
    sentences = re.split(r"[\r\n。！？；]+", body)
    tasks = tuple(dict.fromkeys(_flat(x.strip(), 160) for x in (title, *sentences)
                                if x.strip() and ACTION.search(x)))[:6]
    return Source(kind, key, start, end, _flat(title, 96),
                  project=_project(title, body), excerpt=_flat(body, 400),
                  candidates=tasks, revision=revision)


_PC = {
    "local": ("SELECT id,'',app,start,end,offset,category,project "
              "FROM activity_intervals LEFT JOIN tags USING(id)", "id=?"),
    "archive": ("SELECT id,device,app,start,end,offset,NULL,NULL FROM archive",
                "device=? AND id=?"),
}
_NOTE = "SELECT id,day,stamp,title,body FROM notes"
_HUB = "SELECT uid,payload FROM hub_events"
_SKIP = (DAILY + "%", PERIOD + "%")


def _convert(kind, row, zone):
    if kind in _PC:
        uid, device, app, a, b, offset, category, project = row
        key = (device, uid) if kind == "archive" else (uid,)
        # A normal tracker tick extends the same local interval. Its committed
        # identity ignores only end; saving also checks end did not move back.
        fields = (uid, device, app, a, offset, category, project)
        if kind == "archive":
            fields += (b,)
        return Source(kind, key, memory.local(a, offset), memory.local(b, offset),
                      _flat(app, 96), app, project or "", revision=_digest(fields)), ""
    if kind == "notes":
        uid, day, stamp, title, body = row
        start = datetime.fromisoformat(day + "T" + stamp).replace(tzinfo=zone).astimezone(UTC)
        return _text_source(kind, (uid,), start, start, title, body, _digest(tuple(row))), body
    uid, payload = row
    event = json.loads(payload)
    d = event["data"]
    a, b = hub.instant(event["start"]), hub.instant(event["end"])
    revision = _digest(event)
    if kind == "phone":
        return Source(kind, (uid,), a, b, _flat(d["app"], 96), d["app"],
                      revision=revision), ""
    return _text_source(kind, (uid,), a, b, d["title"], d["transcript"], revision), d["transcript"]


def current_source(db, kind, key, zone=None):
    """Lookup by full table-qualified key, never substitute a title match."""
    if kind in _PC:
        select, where = _PC[kind]
        row = db.execute(f"{select} WHERE {where}", key).fetchone()
    elif kind == "notes":
        row = db.execute(_NOTE + " WHERE id=? AND title NOT LIKE ? AND title NOT LIKE ?",
                         (*key, *_SKIP)).fetchone()
    elif kind in SOURCES:
        row = db.execute(_HUB + " WHERE uid=? AND kind=?", (*key, kind)).fetchone()
    else:
        row = None
    return _convert(kind, row, zone) if row else (None, "")


def _load(db, ref, zone):
    current, body = current_source(db, ref.kind, ref.key, zone)
    if current and current.revision == ref.revision and current.start == ref.start and current.end >= ref.end:
        return current, body
    raise ValueError("有依据已被修改或删除。请重新生成并核对。")


def original_text(item, body):
    details = [item.label(), item.title, item.start.isoformat(sep=" ")]
    if item.end > item.start:
        details.append("结束：" + item.end.isoformat(sep=" "))
    if item.project:
        details.append("项目标记：" + item.project)
    if item.kind in ("audio", "notes"):
        trimmed = body[:4000]
        details.extend(("", trimmed or "无正文或转写。"))
        if len(body) > len(trimmed):
            details.append("（仅展示前 4000 字）")
    return "\n".join(details)


def original(db, ref, zone=None, *, bounds=None):
    current, body = _load(db, ref, zone)
    if bounds is not None and current.kind == "audio" and not (
            bounds[0] <= current.start.astimezone(UTC) <= current.end.astimezone(UTC) <= bounds[1]):
        return "跨所选日期范围的录音：只显示区间依据，不展示无法按时段精确截断的转写、标题或标签。"
    details = original_text(replace(current, end=ref.end), body)
    if current.kind == "local" and current.end > ref.end:
        details += "\n当前活动已延长；草稿仍按生成时的快照计算。"
    return details



def revalidate(db, refs, zone=None):
    for ref in {r.identity(): r for r in refs}.values():
        _load(db, ref, zone)


@dataclass(frozen=True)
class Piece:
    """One source clipped to a selected local calendar day."""
    ref: Source
    day: date
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Event:
    day: date
    pieces: tuple[Piece, ...]

    @property
    def start(self):
        return min(p.start for p in self.pieces)

    @property
    def end(self):
        return max(p.end for p in self.pieces)

    @property
    def title(self):
        projects = sorted({p.ref.project for p in self.pieces if p.ref.project})
        if len(projects) == 1:
            return _flat(projects[0], 64)
        if len(projects) > 1:
            return " / ".join(_flat(x, 20) for x in projects[:3])
        text = next((p.ref.title for p in self.pieces if p.ref.kind in ("audio", "notes")), "")
        if text:
            return _flat(text, 64)
        apps = Counter()
        for p in self.pieces:
            if p.ref.app:
                apps[p.ref.app] += (p.end - p.start).total_seconds()
        return _flat(max(apps, key=lambda name: (apps[name], name)), 64) if apps else "活动片段"

    def merge(self, other):
        if self.day != other.day:
            raise ValueError("只能合并同一日期的事件。")
        return Event(self.day, tuple(sorted((*self.pieces, *other.pieces), key=_piece_order)))

    def split(self, at):
        if not 0 < at < len(self.pieces):
            raise ValueError("请从本组第二条或之后的依据拆分。")
        return Event(self.day, self.pieces[:at]), Event(self.day, self.pieces[at:])


@dataclass(frozen=True)
class Draft:
    first: date
    last: date
    events: tuple[Event, ...]
    source_count: int


def _piece_order(p):
    return p.start, p.end, p.ref.kind, p.ref.key


def _pieces(db, first, last, sources, zone):
    a, b = _boundary(first, zone), _boundary(last + DAY, zone)
    # Compare exact offsets after SQL's whole-second prefilter.
    lower, upper = math.floor(a.timestamp()), math.ceil(b.timestamp())
    rows = []
    text_size = 0
    for kind in sources:
        if kind in _PC:
            select, _ = _PC[kind]
            cursor = db.execute(select + " WHERE day BETWEEN ? AND ? AND start<? AND end>?",
                                ((first - 2 * DAY).isoformat(), (last + 2 * DAY).isoformat(), upper, lower))
        elif kind == "notes":
            cursor = db.execute(_NOTE + " WHERE day BETWEEN ? AND ? AND title NOT LIKE ? AND title NOT LIKE ?",
                                (first.isoformat(), last.isoformat(), *_SKIP))
        else:
            # A mobile event can start on a different local date and last up to 31 days.
            cursor = db.execute(_HUB + " WHERE day BETWEEN ? AND ? AND kind=? AND start<=? AND end>=?",
                                ((first - 33 * DAY).isoformat(), (last + 2 * DAY).isoformat(), kind, upper, lower))
        for row in cursor:
            if kind in ("audio", "notes"):
                text_size += len(row[-1])
                if text_size > MAX_TEXT:
                    raise GenerationLimit("所选录音或笔记原文过多，请缩小日期范围或来源。")
            ref, _ = _convert(kind, row, zone)
            start, end = ref.start.astimezone(UTC), ref.end.astimezone(UTC)
            if (a <= start < b if start == end else start < b and end > a):
                if ref.kind == "audio" and not (a <= start <= end <= b):
                    ref = replace(ref, title="跨范围录音", project="", excerpt="", candidates=())
                rows.append((ref, start, end))
                if len(rows) > MAX_SOURCES:
                    raise GenerationLimit(f"范围内超过 {MAX_SOURCES} 条依据，请缩小日期范围或来源。")
    result = []
    for days in range((last - first).days + 1):
        day = first + days * DAY
        a, b = _boundary(day, zone), _boundary(day + DAY, zone)
        for ref, start, end in rows:
            if (a <= start < b if start == end else start < b and end > a):
                result.append(Piece(ref, day, max(start, a), min(end, b)))
    return sorted(result, key=lambda p: (p.day, *_piece_order(p))), len(rows)


def generate(db, first, last, sources=DEFAULT, *, zone=None):
    """Build deterministic groups from 1–7 local days; never writes or uses a model."""
    if type(first) is not date or type(last) is not date or not 0 <= (last - first).days <= 6:
        raise ValueError("请选择 1 至 7 天。")
    if first <= date.min + 33 * DAY or last >= date.max - 2 * DAY:
        raise ValueError("日期超出可处理范围。")
    sources = set(sources)
    if not sources <= SOURCES.keys():
        raise ValueError("事件草稿不支持该来源。")
    pieces, source_count = _pieces(db, first, last, sorted(sources), zone)
    events, bucket = [], []
    apps, projects = set(), set()
    end = None
    for p in pieces:
        project, app = p.ref.project.casefold(), p.ref.app.casefold()
        related = bool((project and project in projects) or (app and app in apps))
        gap = timedelta(minutes=15 if related else 5)
        conflict = bool(project and projects and project not in projects)
        if bucket and (p.day != bucket[0].day or len(bucket) >= MAX_EDGES
                       or p.start - bucket[0].start > MAX_GROUP_TIME
                       or p.start - end > gap or conflict):
            events.append(Event(bucket[0].day, tuple(bucket)))
            if len(events) >= MAX_EVENTS:
                raise GenerationLimit(f"范围内超过 {MAX_EVENTS} 个事件组，请缩小日期范围。")
            bucket, apps, projects, end = [], set(), set(), None
        bucket.append(p)
        if project:
            projects.add(project)
        if app:
            apps.add(app)
        end = max(end, p.end) if end is not None else p.end
    if bucket:
        events.append(Event(bucket[0].day, tuple(bucket)))
    return Draft(first, last, tuple(events), source_count)


def _hm(stamp, zone, day):
    local = stamp.astimezone(zone)
    if local.date() == day + DAY and local.time() == time.min:
        return "24:00"
    return local.strftime("%H:%M")


def facts(event):
    counts = Counter(p.ref.kind for p in event.pieces)
    text = "、".join(f"{label} {counts[k]} 条" for k, label in SOURCES.items() if counts[k])
    return text + "；" + foreground_text((event,))


def foreground_totals(events):
    return review_stats.foreground_totals((p.ref.kind, p.start, p.end)
                                         for e in events for p in e.pieces)


def foreground_text(events):
    return review_stats.foreground_text((p.ref.kind, p.start, p.end)
                                        for e in events for p in e.pieces)


def grouping_reasons(event):
    """Explain candidate membership without implying that a meeting occurred."""
    reasons = []
    for i, piece in enumerate(event.pieces):
        if not i:
            reasons.append("按时间排序的首条依据")
            continue
        prior = event.pieces[:i]
        reasons.append("区间重叠或时间点在区间内" if any(
            piece.start < p.end and piece.end > p.start or
            piece.start == piece.end and p.start <= piece.start < p.end or
            p.start == p.end and piece.start <= p.start < piece.end
            for p in prior) else
            "相同项目或应用线索、时间相邻" if any(
            piece.ref.project and piece.ref.project.casefold() == p.ref.project.casefold() or
            piece.ref.app and piece.ref.app.casefold() == p.ref.app.casefold() for p in prior) else
            "时间相邻；需人工确认")
    return tuple(reasons)


def continuations(events):
    """Adjacent day suggestions only for a shared exact spanning source, not titles."""
    starts = {}
    projects = []
    for i, group in enumerate(events):
        projects.append({p.ref.project.casefold() for p in group.pieces if p.ref.project})
        for p in group.pieces:
            if p.start < p.end:
                starts.setdefault((group.day, p.ref.identity(), p.ref.revision, p.start), []).append(i)
    links = set()
    for i, group in enumerate(events):
        for p in group.pieces:
            if p.start >= p.end:
                continue
            for j in starts.get((group.day + DAY, p.ref.identity(), p.ref.revision, p.end), ()):
                if projects[i] and projects[j] and projects[i].isdisjoint(projects[j]):
                    continue
                links.add((i+1, j+1))
    return tuple(sorted(links))



def _cue_lines(event):
    words = Counter()
    tasks = {}
    for i, p in enumerate(event.pieces, 1):
        src = p.ref
        if src.project:
            words[_flat(src.project, 24)] += 4
        for w in SPLIT.split((src.title + " " + src.excerpt).casefold()):
            if 2 <= len(w) <= 18 and w not in IGNORE and not w.isnumeric():
                words[w] += 1
        for task in src.candidates:
            tasks.setdefault(task, i)
    ranked = sorted(words, key=lambda w: (-words[w], w))[:8]
    lines = ["关键词建议：" + ("、".join(ranked) or "无")]
    lines.extend(f"□ {task} ［依据 {i}］" for task, i in list(tasks.items())[:8])
    return lines


def render_event(event, *, zone=None):
    lines = ["记录事实 · 快照", f"{event.day.isoformat()}  {_hm(event.start, zone, event.day)}–{_hm(event.end, zone, event.day)}",
             facts(event), "时间接近只表示同一候选组，不证明同一活动或因果关系。",
             "", "自动线索 · 待核实", *_cue_lines(event), "", "来源快照 · 逐条核对"]
    for i, (p, reason) in enumerate(zip(event.pieces, grouping_reasons(event)), 1):
        src = p.ref
        lines.append(f"[{i}] {_hm(p.start, zone, p.day)}–{_hm(p.end, zone, p.day)}  {src.label()} · {src.title} · {reason}")
        if src.excerpt:
            lines.append("    " + src.excerpt)
    return "\n".join(lines)


def render_period(events, first, last, *, zone=None, names=None):
    names = names or [None] * len(events)
    unique = {p.ref.identity() for event in events for p in event.pieces}
    lines = ["记录事实 · 定稿前请核对",
             f"{first.isoformat()} 至 {last.isoformat()} · {len(events)} 组 · {len(unique)} 个不同来源记录",
             "按本机日期分组；各组可能重叠，不把组间时长相加。",
             foreground_text(events),
             ""]
    for a, b in continuations(events):
        lines.append(f"第 {a} 组与第 {b} 组可能跨日连续：同一来源跨越本地午夜。")
    for i, event in enumerate(events, 1):
        lines.append(f"[{i}] {event.day.isoformat()} {_hm(event.start, zone, event.day)}–{_hm(event.end, zone, event.day)} · {names[i - 1] or event.title}")
        lines.append("    " + facts(event))
    lines.extend(("", "自动线索 · 待核实"))
    tasks = {}
    for index, event in enumerate(events, 1):
        for piece in event.pieces:
            for candidate in piece.ref.candidates:
                tasks.setdefault(candidate, index)
    lines.extend(f"□ {task} ［第 {index} 组］" for task, index in list(tasks.items())[:12])
    if not tasks:
        lines.append("未提取到候选待办。")
    lines.append("保存的是独立快照笔记；确认保存后可在「已存事件」回查本机引用。")
    return "\n".join(lines)
