"""Read-only diagnostics and chart aggregation for LifeTrace timeline rows."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import shutil
import time

import hub
import memory


def source(row):
    e = row["event"]
    d = e["data"]
    return (row["kind"], e["source"], e["device"], d.get("origin", ""), d.get("metric", ""))


def title(key):
    kind, name, device, origin, metric = key
    label = hub.METRICS[metric][0] if metric else hub.NAMES[kind]
    return " · ".join(filter(None, (label, origin, name, device)))


def history(db, first):
    """Most recent archive date per known source before the selection."""
    previous = {}
    for kind, name, device, origin, metric, day in db.execute("""
            SELECT kind, json_extract(payload,'$.source'), json_extract(payload,'$.device'),
                   json_extract(payload,'$.data.origin'), json_extract(payload,'$.data.metric'), max(day)
            FROM hub_events WHERE day < ? GROUP BY 1,2,3,4,5""", (first.isoformat(),)):
        previous[kind, name, device, origin or "", metric or ""] = date.fromisoformat(day)
    for device, day in db.execute("""
            SELECT device,max(day) FROM (
                SELECT '本机' device,day FROM activity_intervals WHERE day < ?
                UNION ALL SELECT device,day FROM archive WHERE day < ?
            ) GROUP BY device""", (first.isoformat(), first.isoformat())):
        previous["windows", "windows.foreground", device, "", ""] = date.fromisoformat(day)
    return previous


def signature(row):
    """Ignore vendor IDs and device names. A match calls for review only."""
    e = row["event"]
    d = e["data"]
    kind = row["kind"]
    if kind == "health":
        content = (d["metric"], d["value"], d["unit"])
    elif kind == "bill":
        content = (d["direction"], d["amount_fen"], d["merchant"])
    elif kind == "audio":
        content = (d["title"], d["duration_ms"])
    else:
        content = d["app"]
    return kind, hub.instant(e["start"]), hub.instant(e["end"]), content


@dataclass
class Check:
    key: tuple
    latest: date | None = None
    days: set = field(default_factory=set)
    count: int = 0
    silent: int = 0
    ahead: int = 0
    duplicates: int = 0
    offsets: set = field(default_factory=set)

    def gaps(self, first, last):
        cursor = first
        for day in sorted(self.days):
            if cursor < day:
                yield cursor, day - timedelta(days=1)
            if day == last:
                return
            cursor = day + timedelta(days=1)
        if cursor <= last:
            yield cursor, last


def audit(rows, first, last, previous, now=None):
    """Inspect unfiltered rows. Today and future days never count towards silence."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    checks = {key: Check(key, day) for key, day in previous.items()}
    signatures = Counter(signature(r) for r in rows)
    issues = {"duplicates": [], "ahead": []}
    for row in rows:
        key = source(row)
        if key not in checks:
            checks[key] = Check(key)
        check = checks[key]
        day = date.fromisoformat(row["day"])
        check.days.add(day)
        check.count += 1
        if not check.latest or day > check.latest:
            check.latest = day
        sig = signature(row)
        for stamp in sig[1:3]:
            check.offsets.add(stamp.strftime("%z"))
        if signatures[sig] > 1:
            check.duplicates += 1
            issues["duplicates"].append(row)
        if sig[2].timestamp() > now + 300:
            check.ahead += 1
            issues["ahead"].append(row)
    for kind in hub.NAMES.keys() - {key[0] for key in checks}:
        key = (kind, "", "", "", "")
        checks[key] = Check(key)
    through = min(last, today - timedelta(days=1))
    for check in checks.values():
        if check.latest and check.key[0] in ("windows", "phone", "health"):
            age = (through - check.latest).days
            if age >= 3:
                check.silent = age
    def priority(c):
        return not (c.silent or c.ahead or c.duplicates), not c.count, c.key
    return sorted(checks.values(), key=priority), issues


def size(n):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}"
        n /= 1024


def storage(store):
    path = getattr(store, "path", None)
    if path is None:
        pages = store.db.execute("PRAGMA page_count").fetchone()[0]
        block = store.db.execute("PRAGMA page_size").fetchone()[0]
        return "内存库  " + size(pages * block)
    try:
        return f"加密库  {size(path.stat().st_size)}    ·    磁盘可用  {size(shutil.disk_usage(path.parent).free)}"
    except OSError:
        return "无法读取本机存储空间"


def series(rows):
    """Only offer measures present in the selection. Keep health feeds separate."""
    kinds = {r["kind"] for r in rows}
    yield "events", "记录数（条）"
    if kinds & {"phone", "windows"}:
        yield "foreground", "前台时长（每柱独立去重，分钟）"
    if "audio" in kinds:
        yield "audio", "录音时长（分钟）"
    directions = {r["event"]["data"]["direction"] for r in rows if r["kind"] == "bill"}
    for direction, label in hub.DIRECTIONS.items():
        if direction in directions:
            yield direction, label + "（元）"
    for key in sorted({source(r) for r in rows if r["kind"] == "health"}):
        metric = key[-1]
        prefix = "平均" if metric in ("heart_rate", "spo2") else ""
        yield key, prefix + title(key)


def measure(rows, key):
    if key == "events":
        return len(rows)
    if key == "foreground":
        return memory.span(rows) / 60
    if key == "audio":
        return sum(r["event"]["data"]["duration_ms"] for r in rows) / 60000
    if key in hub.DIRECTIONS:
        return sum(r["event"]["data"]["amount_fen"] for r in rows) / 100
    total = sum(r["event"]["data"]["value"] for r in rows)
    return total / len(rows) if key[-1] in ("heart_rate", "spo2") else total


def trend(rows, first, last, key):
    """Group by the event's own local time. Bound chart size for long date ranges."""
    days = (last - first).days + 1
    if days < 1:
        return []
    width = (days + 30) // 31
    groups = defaultdict(list)
    for row in rows:
        e = row["event"]
        kind = row["kind"]
        if key == "foreground" and kind not in ("phone", "windows"):
            continue
        if key == "audio" and kind != "audio":
            continue
        if key in hub.DIRECTIONS and e["data"].get("direction") != key:
            continue
        if isinstance(key, tuple) and source(row) != key:
            continue
        if days == 1:
            stamp = e["end"] if e["data"].get("metric") == "sleep" else e["start"]
            index = hub.instant(stamp).hour
        else:
            index = (date.fromisoformat(row["day"]) - first).days // width
        groups[index].append(row)
    points = []
    for i in range(24 if days == 1 else (days + width - 1) // width):
        if days == 1:
            label = f"{i:02}:00"
        else:
            start = first + timedelta(days=i * width)
            end = start + timedelta(days=min(width - 1, (last - start).days))
            label = start.isoformat() + (" 至 " + end.isoformat() if start != end else "")
        group = groups[i]
        points.append((label, measure(group, key) if group else None, group))
    return points
