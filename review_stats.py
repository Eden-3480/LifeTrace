"""Summarize only the selected evidence in a cross-device review."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from memory import fmt, span


FRONT = {"local": "电脑", "archive": "电脑", "phone": "手机"}
SOURCES = {**FRONT, "audio": "录音", "notes": "笔记", "health": "健康", "bill": "账单"}
DEVICES = ("电脑", "手机")
APP_LIMIT = 3
MICROSECOND = timedelta(microseconds=1)



def foreground_totals(intervals):
    """UTC clipped half-open (kind, start, end) intervals; return integer microseconds.

    Duplicate and overlapping intervals are unioned; audio and notes are not foreground.
    """
    items = {device: [] for device in DEVICES}
    for kind, start, end in intervals:
        if kind not in FRONT or start.utcoffset() is None or end.utcoffset() is None:
            continue
        a = start.astimezone(timezone.utc)
        b = end.astimezone(timezone.utc)
        if a < b:
            items[FRONT[kind]].append({"start": (a - datetime(1970, 1, 1, tzinfo=timezone.utc)) // MICROSECOND,
                                      "end": (b - datetime(1970, 1, 1, tzinfo=timezone.utc)) // MICROSECOND})
    computer, phone = (span(items[device]) for device in DEVICES)
    union = span(items["电脑"] + items["手机"])
    return computer, phone, computer + phone - union, union


def foreground_text(intervals):
    computer, phone, overlap, union = foreground_totals(intervals)
    return (f"前台区间并集 电脑 {_clock(computer)} · 手机 {_clock(phone)}；"
            f"同时前台 {_clock(overlap)} · 任一前台 {_clock(union)}")

def _clock(micros):
    seconds, fraction = divmod(micros, 1_000_000)
    return fmt(seconds) + (f".{fraction:06d}".rstrip("0") if fraction else "")


def _app_label(app):
    name = " ".join(app.split())
    return name if len(name) <= 36 else name[:35] + "…"


def _foreground(start, end, matches):
    intervals = {device: [] for device in DEVICES}
    per_app = {device: defaultdict(list) for device in DEVICES}
    for match in matches:
        item = match.item
        if item.kind not in FRONT:
            continue
        lo = max(start, item.start.astimezone(timezone.utc))
        hi = min(end, item.end.astimezone(timezone.utc))
        if lo >= hi:
            continue
        interval = {"start": (lo - start) // MICROSECOND, "end": (hi - start) // MICROSECOND}
        device = FRONT[item.kind]
        intervals[device].append(interval)
        if item.app.strip():
            per_app[device][item.app].append(interval)

    computer, phone = (span(intervals[device]) for device in DEVICES)
    combined = span(intervals["电脑"] + intervals["手机"])
    simultaneous = computer + phone - combined
    lines = [
        f"录音内前台（去重）  电脑 {_clock(computer)} · 手机 {_clock(phone)}",
        f"同时前台 {_clock(simultaneous)} · 任一前台 {_clock(combined)}",
    ]
    for device in DEVICES:
        ranked = sorted((-span(records), app) for app, records in per_app[device].items())
        if ranked:
            display = "、".join(
                f"{_app_label(app)} {_clock(-duration)}" for duration, app in ranked[:APP_LIMIT]
            )
            lines.append(f"主要应用（{device}）  {display}")
    return lines


def _clues(matches):
    sources = defaultdict(set)
    for match in matches:
        item = match.item
        label = SOURCES[item.kind]
        names = sources[label]
        if item.kind in FRONT and (app := _app_label(item.app)):
            names.add(app)

    details = []
    for label in dict.fromkeys(SOURCES.values()):
        if label not in sources:
            continue
        names = sources[label]
        if names:
            apps = "、".join(sorted(names)[:APP_LIMIT])
            suffix = "等" if len(names) > APP_LIMIT else ""
            label += f"（{apps}{suffix}）"
        details.append(label)
    return "、".join(details)


def summary(anchor, matches) -> str:
    """Use offset-aware Event timestamps and Match relations from the displayed list."""
    start = anchor.start.astimezone(timezone.utc)
    end = anchor.end.astimezone(timezone.utc)
    groups = {"之前": [], "当中": [], "之后": []}
    for match in matches:
        phase = "当中" if match.relation in ("同时", "重叠") else match.relation
        groups[phase].append(match)
    before, current, after = groups.values()
    total = len(before) + len(current) + len(after)

    if anchor.kind != "notes" and start < end:
        lines = [
            f"已选依据 {total} 条（参照前 {len(before)} 条 · 参照内 {len(current)} 条 · 参照后 {len(after)} 条）"
        ]
        lines.extend(_foreground(start, end, current))
    else:
        lines = [f"已选依据 {total} 条", f"当刻记录 {len(current)} 条"]
        if current:
            lines[-1] += " · " + _clues(current)
        for phase, nearby in (("之前", before), ("之后", after)):
            line = f"{phase}线索 {len(nearby)} 条"
            if nearby:
                nearest = min(match.seconds for match in nearby)
                gap = (
                    f"最近相隔 {_clock(timedelta(seconds=nearest) // MICROSECOND)}"
                    if nearest
                    else "紧邻"
                )
                evidence = _clues(match for match in nearby if match.seconds == nearest)
                line += f" · {gap} · {evidence}"
            lines.append(line)
    return "\n".join(lines)



class FullStats:
    """One scan; keep clipped intervals, not source records/transcripts."""

    def __init__(self, anchor):
        self.start = anchor.start.astimezone(timezone.utc)
        self.end = anchor.end.astimezone(timezone.utc)
        self.counts = dict.fromkeys(("之前", "当中", "之后"), 0)
        self.apps = {device: defaultdict(list) for device in DEVICES}
        self.duration = anchor.kind != "notes" and self.start < self.end

    def add(self, match):
        phase = "当中" if match.relation in ("同时", "重叠") else match.relation
        self.counts[phase] += 1
        item = match.item
        if phase != "当中" or not self.duration or item.kind not in FRONT:
            return
        lo = max(self.start, item.start.astimezone(timezone.utc))
        hi = min(self.end, item.end.astimezone(timezone.utc))
        if lo < hi:
            self.apps[FRONT[item.kind]][item.app].append(
                ((lo - self.start) // MICROSECOND, (hi - self.start) // MICROSECOND)
            )

    @staticmethod
    def _union(intervals):
        """Merge sorted half-open intervals, keeping only disjoint spans."""
        merged = []
        for lo, hi in intervals:
            if merged and lo <= merged[-1][1]:
                if hi > merged[-1][1]:
                    merged[-1] = (merged[-1][0], hi)
            else:
                merged.append((lo, hi))
        return merged

    @staticmethod
    def _duration(intervals):
        return sum(hi - lo for lo, hi in intervals)

    def text(self):
        from heapq import merge

        before, current, after = self.counts.values()
        lines = [
            f"全部附近记录 {before + current + after} 条"
            f"（参照前 {before} 条 · 参照内 {current} 条 · 参照后 {after} 条）"
        ]
        if not self.duration:
            return "\n".join(lines)
        per_device = {}
        rankings = {}
        for device in DEVICES:
            groups = self.apps[device]
            for name, intervals in groups.items():
                intervals.sort()
                groups[name] = self._union(intervals)
            per_device[device] = self._union(merge(*groups.values()))
            rankings[device] = sorted(
                (-self._duration(intervals), app) for app, intervals in groups.items() if app.strip()
            )[:APP_LIMIT]
        computer, phone = (self._duration(per_device[device]) for device in DEVICES)
        combined = self._duration(self._union(merge(*per_device.values())))
        lines.extend([
            f"全部前台（去重）  电脑 {_clock(computer)} · 手机 {_clock(phone)}",
            f"同时前台 {_clock(computer + phone - combined)} · 任一前台 {_clock(combined)}",
        ])
        for device, apps in rankings.items():
            if apps:
                value = "、".join(f"{_app_label(app)} {_clock(-d)}" for d, app in apps)
                lines.append(f"主要应用（{device}）  {value}")
        return "\n".join(lines)
