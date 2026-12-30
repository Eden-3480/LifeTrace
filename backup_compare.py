"""Read-only, directional comparison of independently authenticated history points.

No destination store or plaintext file is used. Only bounded category totals and
the two authenticated point descriptors leave this module.
"""
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from functools import lru_cache
import ctypes as c
import hashlib
import os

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


@dataclass(frozen=True, repr=False)
class FileSeal:
    change: tuple | None
    digest: bytes | None = None


@dataclass(frozen=True)
class Comparison:
    left: points.Point
    right: points.Point
    rows: tuple[Category, ...]
    risk: SegmentRisk
    seals: tuple[FileSeal, FileSeal]

    @property
    def needs_recheck(self):
        return any(seal.digest is not None for seal in self.seals)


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


@lru_cache(maxsize=1)
def _windows_api():
    from ctypes import wintypes as w
    kernel=c.WinDLL("kernel32",use_last_error=True)
    def bind(name,result,*args):
        fn=getattr(kernel,name)
        fn.restype,fn.argtypes=result,args
        return fn
    class Basic(c.Structure):
        _fields_=[(name,c.c_longlong) for name in ("created","accessed","written","change")] + [("attrs",w.DWORD)]
    class FileId(c.Structure):
        _fields_=[("volume",c.c_ulonglong),("id",c.c_ubyte*16)]
    return (
        bind("CreateFileW",w.HANDLE,w.LPCWSTR,w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,w.HANDLE),
        bind("CloseHandle",w.BOOL,w.HANDLE),
        bind("GetFileInformationByHandleEx",w.BOOL,w.HANDLE,c.c_int,c.c_void_p,w.DWORD),
        bind("GetVolumePathNameW",w.BOOL,w.LPCWSTR,w.LPWSTR,w.DWORD),
        bind("GetDriveTypeW",w.UINT,w.LPCWSTR),
        bind("GetVolumeInformationByHandleW",w.BOOL,w.HANDLE,w.LPWSTR,w.DWORD,
             c.c_void_p,c.c_void_p,c.c_void_p,w.LPWSTR,w.DWORD),
        Basic,FileId,
    )


def _change_token(path, *, classified=False):
    """Reliable local Windows metadata, not creation time or restored mtime.

    FAT/exFAT and remote volumes may not expose NTFS-style change time. Do
    not presume that a nonzero timestamp on such a file system is reliable.
    """
    if os.name!="nt":
        return None
    try:
        op,close,get,volume,drive,fs,Basic,FileId=_windows_api()
        if not classified:
            root=c.create_unicode_buffer(32768)
            if not volume(str(path),root,len(root)) or drive(root.value) not in (2,3):
                return None
        handle=op(str(path),0x80,7,None,3,0x00200000,None)
        if handle==c.c_void_p(-1).value:
            return None
        try:
            if not classified:
                name=c.create_unicode_buffer(64)
                if not fs(handle,None,0,None,None,None,name,len(name)) or name.value.upper() not in ("NTFS","REFS"):
                    return None
            info=Basic()
            identity=FileId()
            if (not get(handle,0,c.byref(info),c.sizeof(info)) or info.change<=0
                    or info.attrs & (0x400|0x10)
                    or not get(handle,18,c.byref(identity),c.sizeof(identity))):
                return None
            return identity.volume,bytes(identity.id),info.change
        finally:
            close(handle)
    except (OSError,AttributeError,ValueError):
        return None


@contextmanager
def _read_lease(args):
    # Without a reliable change stamp, file fingerprints alone cannot prove
    # that two sequential reads describe the same simultaneously held pair.
    # Windows share-mode enforcement blocks ordinary concurrent write/delete
    # on the authenticated input for the whole pair operation.
    path=selected_path(*args)
    if os.name!="nt":
        raise OSError("无法可靠固定此文件的只读比较。")
    op,close,get,_,_,_,Basic,_=_windows_api()
    handle=op(str(path),0x80000000,1,None,3,0x00200000,None)
    if handle==c.c_void_p(-1).value:
        raise OSError("无法固定比较文件；可能正在写入或不可访问。")
    try:
        info=Basic()
        if not get(handle,0,c.byref(info),c.sizeof(info)) or info.attrs & (0x400|0x10):
            raise OSError("无法固定比较文件。")
        selected_path(*args)
        yield
    finally:
        close(handle)


def hold_pair(bound):
    """Acquire both read-only leases or release everything and fail closed."""
    stack=ExitStack()
    try:
        for args in bound:
            stack.enter_context(_read_lease(args))
        return stack
    except BaseException:
        stack.close()
        raise


def _fingerprint(args, guard):
    """Read only encrypted bytes, with bounded buffering and cancellation."""
    path=selected_path(*args)
    digest=hashlib.sha256()
    def stamp(info):
        return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns
    with path.open("rb") as stream:
        if stamp(os.fstat(stream.fileno()))!=args[1].stamp:
            raise OSError("比较文件身份已变化。")
        while True:
            guard()
            block=stream.read(1024*1024)
            if not block:
                break
            digest.update(block)
        if stamp(os.fstat(stream.fileno()))!=args[1].stamp:
            raise OSError("比较文件身份已变化。")
    guard()
    selected_path(*args)
    return digest.digest()


def _check_seals(bound, seals, *, deep=False, guard=None):
    def checked():
        if guard is not None:
            guard()
        for args, seal in zip(bound,seals,strict=True):
            path=selected_path(*args)
            # The reliable FS classification belongs only to this already
            # pinned file and verified directory/volume identity. Reopen the
            # current path and check its native ID and ChangeTime every time.
            if seal is not None and seal.change is not None and _change_token(path,classified=True)!=seal.change:
                raise OSError("历史点验证后已变化。")
    checked()
    if deep:
        for args, seal in zip(bound,seals,strict=True):
            if seal.digest is not None and _fingerprint(args,checked)!=seal.digest:
                raise OSError("历史点验证后已变化。")
        checked()


def validate(bound, result, *, deep=False, guard=None):
    """Check both verified files. Full-byte fallback must run off the UI thread."""
    if deep and result.needs_recheck:
        with hold_pair(bound):
            _check_seals(bound,result.seals,deep=True,guard=guard)
    else:
        _check_seals(bound,result.seals,deep=deep,guard=guard)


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
    bound=(left_args,right_args)
    seals=[None,None]

    def checked():
        _check_seals(bound,seals,guard=guard)

    def read(args, password):
        directory, point, expected = args
        path = selected_path(directory, point, expected)
        scope = points._scope(point.scope)
        rows = archive._inspect_point(path, password, point.name, guard=checked, **scope)
        return points._point(path, "verified"), rows, set(archive.tables(**scope))

    checked()
    if left_point.id == right_point.id:
        raise ValueError("请选择两个不同的历史备份点，而不是同一点的副本。")
    # Establish both identities before reading either archive. With no
    # trustworthy change stamp, hash encrypted bytes before and after auth.
    changes=tuple(_change_token(selected_path(*args)) for args in bound)
    with ExitStack() as handles:
        if None in changes:
            handles.enter_context(hold_pair(bound))
        for i,(args,change) in enumerate(zip(bound,changes,strict=True)):
            seals[i]=FileSeal(change) if change is not None else FileSeal(None,_fingerprint(args,checked))
        checked()
        left, lrows, lscope = read(left_args, left_password)
        right, rrows, rscope = read(right_args, right_password)
        rows = _categories(lrows, rrows, lscope, rscope, checked)
        risk = _risk(lrows, rrows, lscope, rscope, checked)
        _check_seals(bound,seals,deep=True,guard=guard)
        return Comparison(left, right, rows, risk, tuple(seals))
