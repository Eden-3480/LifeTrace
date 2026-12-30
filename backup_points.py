"""Independent, immutable, explicitly created encrypted restore points."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
import ctypes
import os
import re
import shutil
import stat

import memory_migration as memory_index

# Only date, random ID and opted-in component flags appear in the name.
PATTERN = re.compile(r"LifeTrace-Point-(\d{8}T\d{12}Z)-([0-9a-f]{32})-([01]{3})-([01]{5})\.lta")
OPTIONS = ("tasks","projects","reports","segments","segment_projects")


@dataclass(frozen=True)
class Identity:
    path: Path
    device: int
    inode: int
    volume: int


def _volume(path):
    if os.name!="nt":
        return 0
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    root=ctypes.create_unicode_buffer(32768)
    if not kernel.GetVolumePathNameW(str(path),root,len(root)):
        raise ctypes.WinError(ctypes.get_last_error())
    serial=ctypes.c_ulong()
    if not kernel.GetVolumeInformationW(root.value,None,0,ctypes.byref(serial),None,None,None,0):
        raise ctypes.WinError(ctypes.get_last_error())
    return serial.value


def identify(directory):
    direct=Path(directory)
    if direct.is_symlink() or direct.is_junction():
        raise OSError("请选择实际归档目录，而非链接。")
    path=direct.resolve(strict=True)
    s=path.stat()
    if not stat.S_ISDIR(s.st_mode):
        raise OSError("归档目录不存在。")
    return Identity(path,s.st_dev,s.st_ino,_volume(path))


def _check(directory, expected):
    if not isinstance(expected,Identity) or identify(directory)!=expected:
        raise OSError("归档磁盘或目录已变化；请重新明确选择。")
    return expected.path


@dataclass(frozen=True)
class Point:
    name: str
    timestamp: datetime
    id: str
    bytes: int
    scope: tuple # audio, links, evidence, memory options
    stamp: tuple
    verification: str = "unknown"

    @property
    def recoverability(self):
        return {"verified":"可核验恢复","failed":"未能核验","unknown":"尚未核验"}[self.verification]


def _point(path, verification="unknown"):
    match=PATTERN.fullmatch(path.name)
    if not match or path.is_symlink() or path.is_junction():
        raise ValueError("不支持的历史备份点。")
    s=path.stat()
    if not stat.S_ISREG(s.st_mode):
        raise ValueError("备份点不是文件。")
    when,uid,flags,options=match.groups()
    stamp=datetime.strptime(when,"%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    scope=(*(v=="1" for v in flags),frozenset(k for k,v in zip(OPTIONS,options) if v=="1"))
    return Point(path.name,stamp,uid,s.st_size,scope,(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns),verification)


def list_points(directory, *, expected):
    root=_check(directory,expected)
    points=[]
    for path in root.iterdir():
        if PATTERN.fullmatch(path.name):
            try:
                points.append(_point(path))
            except (ValueError,OSError):
                # A vanished or non-regular entry is not selectable.
                continue
    _check(directory,expected)
    return tuple(sorted(points,key=lambda p:(p.timestamp,p.id),reverse=True))


def _selected(directory,point,expected):
    root=_check(directory,expected)
    if not isinstance(point,Point) or not PATTERN.fullmatch(point.name):
        raise ValueError("请明确选择有效备份点。")
    path=root/point.name
    now=_point(path)
    if (now.id,now.stamp,now.scope)!=(point.id,point.stamp,point.scope):
        raise OSError("备份点已变化；请刷新并重新选择。")
    return path


def _scope(scope):
    audio,links,refs,options=scope
    return dict(include_audio=audio,include_links=links,include_refs=refs,memory_options=options)


def _read(store,path,password,point,*,records=None,rehearsal=False,preview_only=False,confirmed=None,guard=None):
    import archive_page as archive
    return archive._write(store,path,password,None,True,records,create=False,
                          rehearsal=rehearsal,preview_only=preview_only,confirmed=confirmed,
                          point_name=point.name,guard=guard,**_scope(point.scope))


def _reconstruct(path,password,point,*,records=None,guard=None):
    from activity import Store
    target=Store(":memory:")
    with closing(target.db):
        target.db.execute("PRAGMA temp_store=MEMORY")
        return _read(target,path,password,point,records=records,rehearsal=True,guard=guard)[0]


def _reserve(store,root,rows):
    # Conservative reserve for encrypted rows, SQLite overhead and unique
    # protected clips. A later OS write failure still aborts publication.
    import json
    from media_sync import Media
    needed=8*1048576+2*sum(len(json.dumps(v,ensure_ascii=False).encode("utf-8"))+128 for v in rows.values())
    media=Media(store)
    for digest in {r[1] for k,r in rows.items() if k[0]=="media_links"}:
        needed+=media.clip(digest).stat().st_size+65536
    if shutil.disk_usage(root).free<needed:
        raise OSError("备份点空间不足。")


def _publish(temp,path):
    # Never replace an existing independently verified point.
    if os.name=="nt":
        os.rename(temp,path)
    else:
        os.link(temp,path)
        temp.unlink()


def create(store,directory,password,*,expected,include_audio=False,include_links=False,
           include_refs=False,memory_options=(),guard=None,records=None):
    import archive_page as archive
    root=_check(directory,expected)
    if len(password)<12:
        raise ValueError("独立备份口令至少 12 个字符。")
    options=memory_index.selection(memory_options)
    scope=include_audio,include_links,include_refs,options
    name=("LifeTrace-Point-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+
          "-"+uuid4().hex+"-"+"".join(str(int(v)) for v in scope[:3])+
          "-"+"".join(str(int(v in options)) for v in OPTIONS)+".lta")
    path=root/name
    def checked():
        _check(directory,expected)
        if guard:
            guard()
    checked()
    if records is None:
        records=archive.snapshot(store.db,**_scope(scope))
    _reserve(store,root,records)
    temp=None
    try:
        checked()
        with NamedTemporaryFile(dir=root,prefix="LifeTrace-Point-",suffix=".pending",delete=False) as f:
            temp=Path(f.name)
        archive._write(store,temp,password,None,False,records,create=True,point_name=name,
                       guard=checked,**_scope(scope))
        with temp.open("r+b") as f:
            f.flush()
            os.fsync(f.fileno())
        s=temp.stat()
        logical=Point(name,datetime.now(timezone.utc),name.split("-")[3],s.st_size,scope,())
        _reconstruct(temp,password,logical,records=records,guard=checked)
        checked()
        _publish(temp,path)
        return _point(path,"verified")
    finally:
        # Never delete a similarly named file on an unexpectedly replaced disk.
        if temp is not None:
            try:
                _check(directory,expected)
                temp.unlink(missing_ok=True)
            except OSError:
                pass


@dataclass(frozen=True)
class Rehearsal:
    point: Point
    rows: int
    preview: object

    @property
    def ready(self):
        return self.preview.ready


def rehearse(store,directory,point,password,*,expected,guard=None):
    path=_selected(directory,point,expected)
    def checked():
        _selected(directory,point,expected)
        if guard:
            guard()
    rows=_reconstruct(path,password,point,guard=checked)
    diff=_read(store,path,password,point,preview_only=True,guard=checked)
    checked()
    return Rehearsal(_point(path,"verified"),rows,diff)


def restore(store,directory,point,password,*,expected,confirmed,guard=None):
    """Recheck the chosen identity and preview; transaction refuses any fork."""
    if confirmed is None or not confirmed.ready:
        raise ValueError("必须先完成只读预览并明确确认。")
    path=_selected(directory,point,expected)
    def checked():
        _selected(directory,point,expected)
        if guard:
            guard()
    return _read(store,path,password,point,confirmed=confirmed,guard=checked)[0]


def delete(directory,point,*,expected,confirmed=False):
    if not confirmed:
        raise PermissionError("必须明确确认删除所选历史副本。")
    path=_selected(directory,point,expected)
    path.unlink()
