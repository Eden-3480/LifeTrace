"""Read-only, directional comparison of independently authenticated history points.

No destination store or plaintext file is used. Only bounded category totals and
the two authenticated point descriptors leave this module.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import audio_segments as audio
import backup_points as points
import event_sources
import review_sources
import hub
import memory_migration as memory_index


@dataclass(frozen=True)
class Category:
    category: str
    title: str
    left_only: int = 0
    right_only: int = 0
    same: int = 0
    changed: int = 0
    incomparable: int = 0
    scope: Literal["both", "left", "right"] = "both"


@dataclass(frozen=True)
class SegmentRisk:
    left_markers: int | None
    right_markers: int | None
    left_retires_right: int | None
    right_retires_left: int | None
    left_new: int | None
    right_new: int | None
    left_missing_dependencies: int | None
    right_missing_dependencies: int | None


@dataclass(frozen=True)
class Comparison:
    left: points.Point
    right: points.Point
    rows: tuple[Category, ...]
    risk: SegmentRisk


# Section IDs come only from the supported archive formats, never user text.
_TITLES = {
    "activity_intervals": "本机电脑活动",
    "archive": "导入的电脑活动",
    "notes": "笔记快照",
    "tags": "标签",
    "media_links": "无线录音原件关联",
    "reviewed_links": "已确认的实体关联",
    event_sources.TABLE: "已存事件证据索引",
    review_sources.TABLE: "已存回顾证据索引",
    memory_index.PROJECTS: "已确认项目关系",
    memory_index.REPORTS: "报告来源引用",
    memory_index.SEGMENTS: "已校对转写版本",
    memory_index.SEGMENT_PROJECTS: "活动片段项目关系",
    memory_index.RETIREMENTS: "明确退休标记",
}


def selected_path(directory, point, expected):
    """Ensure the pinned point is still a standalone file on the selected volume."""
    path = points._selected(directory, point, expected)
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            Path(str(path) + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("历史点有并发事务文件；请选择独立、已关闭的副本。")
    return path


def _category(table, row):
    if table == "hub_events":
        kind = row[2]
        return f"{table}:{kind}", "中心记录 · " + hub.NAMES[kind]
    if table == memory_index.TASKS:
        kind = row[1][1]
        return f"{table}:{kind}", "任务历史" if kind == "task" else "决定历史"
    return table, _TITLES.get(table, "已存证据索引")


def _categories(left, right, left_tables, right_tables, guard):
    counts = defaultdict(Counter)
    labels = {}
    for n, (key, row) in enumerate(left.items()):
        if n % 256 == 0:
            guard()
        table = key[0]
        code, title = _category(table, row)
        labels[code] = title
        other = right.get(key)
        if table not in right_tables:
            counts[code]["incomparable"] += 1
        elif other is None:
            counts[code]["left_only"] += 1
        else:
            counts[code]["same" if row == other else "changed"] += 1
    for n, (key, row) in enumerate(right.items()):
        if n % 256 == 0:
            guard()
        if key in left:
            continue
        table = key[0]
        code, title = _category(table, row)
        labels[code] = title
        counts[code]["right_only" if table in left_tables else "incomparable"] += 1
    # Retain zero rows for known sections including empty portable extensions.
    # This makes "included but empty" distinct from "not archived on this side".
    for table in left_tables | right_tables:
        if table not in ("hub_events", memory_index.TASKS):
            labels.setdefault(table, _TITLES.get(table, "已存证据索引"))
    result = []
    for code in sorted(labels):
        table = code.split(":", 1)[0]
        scope = "both" if table in left_tables and table in right_tables else (
            "left" if table in left_tables else "right")
        result.append(Category(code, labels[code], scope=scope, **counts[code]))
    return tuple(result)


def _relation_facts(rows, tables, guard):
    if memory_index.SEGMENT_PROJECTS not in tables:
        return None
    markers, active = set(), {}
    projects, checked = memory_index._project_ids(rows), {}
    unavailable = 0
    for n, (key, row) in enumerate(rows.items()):
        if n % 256 == 0:
            guard()
        table = key[0]
        if table == memory_index.RETIREMENTS:
            memory_index._validate(table, row, rows)
            markers.add(row[0])
        elif table == memory_index.SEGMENT_PROJECTS:
            memory_index._validate(table, row, rows)
            active[row[0]] = row
    if markers.intersection(active):
        raise ValueError("归档包含同一活动／退休关系身份。")
    for n, row in enumerate(active.values()):
        if n % 256 == 0:
            guard()
        _, uid, source_revision, transcript_revision, start, end, _ = row
        if not memory_index._has_origin(rows, row, projects):
            unavailable += 1
            continue
        if uid not in checked:
            segment = rows[(memory_index.SEGMENTS, uid)]
            # Use the same checked/versioned transcript decoder that the
            # portable reader uses; never just infer coverage from file names.
            doc = audio._decode(segment, portable=True)
            event, link = rows[("hub_events", uid)], rows[("media_links", uid)]
            src = doc.source
            if (event[2] != "audio" or audio._hash(event[-1]) != src.revision or link[1] != src.digest):
                checked[uid] = None
            else:
                checked[uid] = src.revision, doc.revision, {(s.start_ms, s.end_ms) for s in doc.segments}
        dep = checked[uid]
        if dep is None or dep[:2] != (source_revision, transcript_revision) or (start, end) not in dep[2]:
            unavailable += 1
    return markers, set(active), unavailable


def _risk(left, right, left_tables, right_tables, guard):
    a = _relation_facts(left, left_tables, guard)
    b = _relation_facts(right, right_tables, guard)
    if a is None or b is None:
        return SegmentRisk(len(a[0]) if a else None, len(b[0]) if b else None, None, None, None, None,
                           a[2] if a else None, b[2] if b else None)
    at, aa, am = a
    bt, ba, bm = b
    return SegmentRisk(len(at), len(bt), len(at & ba), len(bt & aa),
                       len(aa - ba - bt), len(ba - aa - at), am, bm)


def compare(left_dir, left_point, left_password, right_dir, right_point, right_password,
            *, left_expected, right_expected, guard=None):
    """Authenticate both standalone files, then return non-content summaries.

    A changed volume/file, an integrity error or a cancelling guard aborts the
    whole comparison. Missing sections are not counterfactual deletions.
    """
    import archive_page as archive
    left_args = left_dir, left_point, left_expected
    right_args = right_dir, right_point, right_expected

    def checked():
        if guard is not None:
            guard()
        selected_path(*left_args)
        selected_path(*right_args)

    def read(args, password):
        directory, point, expected = args
        path = selected_path(directory, point, expected)
        scope = points._scope(point.scope)
        rows = archive._inspect_point(path, password, point.name, guard=checked, **scope)
        return points._point(path, "verified"), rows, set(archive.tables(**scope))

    checked()
    if left_point.id == right_point.id:
        raise ValueError("请选择两个不同的历史备份点，而不是同一点的副本。")
    left, lrows, lscope = read(left_args, left_password)
    right, rrows, rscope = read(right_args, right_password)
    rows = _categories(lrows, rrows, lscope, rscope, checked)
    risk = _risk(lrows, rrows, lscope, rscope, checked)
    checked()
    return Comparison(left, right, rows, risk)
