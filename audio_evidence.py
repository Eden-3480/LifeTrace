"""Locate quoted text and audition a short, explicitly requested clip in memory."""
from dataclasses import dataclass
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import stat

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtWidgets import QWidget, QHBoxLayout, QLabel, QPushButton, QFileDialog

import hub
import hub_audio
from media_sync import MAX_SIZE, DIGEST
import recording_review
import windows

_CLOCK = r"(?:[0-9]{1,2}:)?[0-5]?[0-9]:[0-5][0-9](?:[.,][0-9]{1,3})?"
_MARKER = re.compile(rf"(?m)^[ \t]*(?:\[({_CLOCK})\]|({_CLOCK})(?=[ \t]))")
_NOTE = re.compile(r"录音 ([a-f0-9]{10}) · (.+)")

# Only the relative timestamp is passed as an argument. The selected audio uses stdin.
# Decoding and playback take place in the same killable process, without a plaintext file.
SLICE = r"""
import wave
start=int(sys.argv[1])*32
portion=samples[start:start+15*32000]
if not portion:
    sys.exit(4)
buf=io.BytesIO()
with wave.open(buf,"wb") as clip:
    clip.setparams((1,2,16000,0,"NONE",""))
    clip.writeframes(portion)
"""
PLAY = recording_review.DECODER + SLICE + r"""
import winsound
winsound.PlaySound(buf.getvalue(),winsound.SND_MEMORY|winsound.SND_NODEFAULT)
"""


def milliseconds(clock):
    if not re.fullmatch(_CLOCK,clock):
        return None
    whole,_,fraction = clock.replace(",",".").partition(".")
    seconds = 0
    for part in whole.split(":"):
        seconds = seconds*60+int(part)
    return seconds*1000+int(fraction.ljust(3,"0"))


def display(ms):
    seconds,frac = divmod(ms,1000)
    return f"{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}.{frac:03}"


def locate(body, phrase, duration_ms, srt=None):
    """Return an exact cue start in milliseconds. Never interpolate a time from text length."""
    phrase = phrase.strip().strip("…").strip()
    start = body.find(phrase)
    if not phrase or start < 0 or body.find(phrase,start+1) >= 0:
        return None
    if srt is not None:
        original, cues = hub_audio.srt_transcript(srt)
        if original != body:
            return None
    else:
        cues = ((m.start(),m[1] or m[2]) for m in _MARKER.finditer(body))
    selected = None
    for pos,clock in cues:
        if pos>start:
            break
        selected = milliseconds(clock)
    return selected if selected is not None and selected<duration_ms else None


@dataclass(frozen=True)
class Source:
    uid: str
    sha: str
    duration: int
    body: str
    local: bool


def resolve(db,hit):
    """Require a current event and either its link or an explicitly reselected original."""
    if hit.kind not in ("audio","notes") or hit.read(db) is None:
        return None
    if hit.kind=="audio":
        rows=db.execute("""SELECT e.uid,e.payload,m.digest FROM hub_events e
            LEFT JOIN media_links m USING(uid) WHERE e.uid=? AND e.kind='audio'""",hit.uid)
    else:
        note=db.execute("SELECT title,body,day,stamp FROM notes WHERE id=?",hit.uid).fetchone()
        match=_NOTE.fullmatch(note[0]) if note else None
        if not match:
            return None
        rows=db.execute("""SELECT e.uid,e.payload,m.digest FROM hub_events e
            JOIN media_links m USING(uid) WHERE e.kind='audio' AND e.day=? AND m.digest LIKE ?""",
            (note[2],match[1]+"%"))
    candidates=[]
    for uid,payload,digest in rows:
        event=json.loads(payload)
        data=event["data"]
        if (event["source"]!="watch_audio" or hub.validate(event,True)[0]!=uid
                or not DIGEST.fullmatch(event["id"]) or not 0<data["duration_ms"]<=1800000):
            continue
        if digest is not None and digest!=event["id"]:
            continue
        if digest is None and not data["path"]:
            continue
        if hit.kind=="notes":
            if (hub.instant(event["start"]).strftime("%H:%M:%S")!=note[3]
                    or data["title"][:80]!=match[2]):
                continue
            body=note[1]
        else:
            body=data["transcript"]
        candidates.append(Source(uid,event["id"],data["duration_ms"],body,digest is None))
    return candidates[0] if len(candidates)==1 else None


def local_clip(source,selected,phrase):
    # Do not follow a path from imported metadata or a restored archive.
    path=hub_audio._local(Path(selected))
    if not source.local or path.suffix.lower() not in (".wav",".m4a"):
        raise ValueError()
    with path.open("rb") as stream:
        raw=stream.read(MAX_SIZE+1)
    if len(raw)>MAX_SIZE or hashlib.sha256(raw).hexdigest()!=source.sha:
        raise ValueError()
    offset=locate(source.body,phrase,source.duration)
    if offset is None:
        srt=hub_audio.sidecar_text(path,".srt")
        if srt:
            offset=locate(source.body,phrase,source.duration,srt)
    if offset is None:
        raise ValueError()
    return raw,offset


class _FileBasicInfo(c.Structure):
    _fields_ = [(name,c.c_longlong) for name in
                ("creation","access","write","change")] + [("attributes",w.DWORD)]


_open_attributes=windows.bind(windows.kernel,"CreateFileW",w.HANDLE,w.LPCWSTR,
                             w.DWORD,w.DWORD,c.c_void_p,w.DWORD,w.DWORD,w.HANDLE)
_file_basic=windows.bind(windows.kernel,"GetFileInformationByHandleEx",w.BOOL,w.HANDLE,
                         c.c_int,c.c_void_p,w.DWORD)


def original_stamp(media,digest):
    """Check identity/size/change metadata, not the contents, on a live guard tick."""
    try:
        path=media.clip(digest)
        info=path.stat()
        if (not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=MAX_SIZE+65536
                or path.is_symlink() or path.parent.is_symlink() or path.parent.is_junction()):
            return None
        # Python's Windows st_ctime denotes creation, not NTFS change time.
        # Read attributes only, share all access and close immediately; a
        # same-size write with restored mtime still changes ChangeTime.
        handle=_open_attributes(str(path),0x80,7,None,3,0x00200000,None)
        if handle==c.c_void_p(-1).value:
            return None
        try:
            basic=_FileBasicInfo()
            if not _file_basic(handle,0,c.byref(basic),c.sizeof(basic)) or basic.attributes&0x400:
                return None
        finally:
            windows.close(handle)
        return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,
                info.st_ctime_ns,basic.change)
    except (OSError,ValueError,AttributeError):
        return None


def read_original(media,digest,expected=None):
    before=original_stamp(media,digest)
    if before is None or expected is not None and before!=expected:
        raise ValueError("original unavailable")
    raw=media.read(digest)
    if (not raw or len(raw)>MAX_SIZE or hashlib.sha256(raw).hexdigest()!=digest
            or original_stamp(media,digest)!=before):
        raise ValueError("original changed")
    return raw,before


def dispose_process(proc):
    # PySide signal lambdas retain both the widget and its QProcess. Disconnect
    # them before killing/waiting: the wait emits finished synchronously, and
    # leaving the closure registered until DeferredDelete can abort the next Qt
    # modal event loop on Windows. Delete only after the current callback unwinds.
    proc.finished.disconnect()
    proc.errorOccurred.disconnect()
    if proc.state()!=QProcess.NotRunning:
        proc.kill()
        proc.waitForFinished(2000)
    proc.deleteLater()


class PlaybackBar(QWidget):
    def __init__(self,host):
        super().__init__()
        self.host=host
        self.process=None
        self.limit=QTimer(self)
        self.limit.setSingleShot(True)
        self.limit.timeout.connect(self.stop)
        self.guard=QTimer(self)
        self.guard.timeout.connect(self.check)
        layout=QHBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        self.status=QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.start=QPushButton("试听片段")
        self.start.clicked.connect(self.play)
        self.end=QPushButton("停止")
        self.end.clicked.connect(self.stop)
        layout.addWidget(self.status,1)
        layout.addWidget(self.start)
        layout.addWidget(self.end)
        self.clear()

    def bind(self,hit,quote=None):
        self.clear()
        if hit.kind not in ("audio","notes"):
            return
        try:
            source=resolve(self.host.store.db,hit)
        except (sqlite3.Error,ValueError,TypeError,KeyError):
            return
        if not source:
            return
        self.hit,self.source=hit,source
        self.update_phrase(quote or hit.snippet)
        self.show()

    def track_selection(self,editor):
        def selected():
            if not self.source:
                return
            cursor=editor.textCursor()
            if cursor.hasSelection():
                self.stop()
                self.update_phrase(cursor.selectedText().replace("\u2029","\n"))
        editor.selectionChanged.connect(selected)

    def update_phrase(self,phrase):
        self.phrase=phrase
        source=self.source
        self.offset=locate(source.body,phrase,source.duration)
        self.start.setText("选原件试听" if source.local else "试听片段")
        self.start.setEnabled(self.offset is not None or source.local)
        if self.offset is not None:
            self.status.setText(display(self.offset)+"  ·  可选中短句定位，最多试听 15 秒")
        elif source.local:
            self.status.setText("选择原录音以核对同名 SRT 和时间码")
        else:
            self.status.setText("无法唯一定位，请选中带时间码的短句。")

    def clear(self):
        self.stop()
        self.source=self.hit=self.phrase=self.offset=None
        self.status.clear()
        self.hide()

    def current(self):
        try:
            return (self.source is not None and windows.unlocked()
                    and resolve(self.host.store.db,self.hit)==self.source)
        except (sqlite3.Error,ValueError,TypeError,KeyError):
            return False

    def play(self):
        if self.process or not self.current():
            self.clear()
            return
        source=self.source
        runtime=recording_review.local_runtime()
        if not runtime:
            self.status.setText("请先安装本机 Python 和 PyAV。")
            return
        selected=None
        if source.local:
            selected,_=QFileDialog.getOpenFileName(self,"重选对应录音，必要时读取同名 SRT","","录音 (*.wav *.m4a)")
            if not selected or self.source is not source or not self.current():
                return
        if not self.host.confirm("本地试听","将原件交给以下 Python 和 PyAV 在内存解码并播放最多 15 秒。"
                                 "请先确认程序可信、环境适合播放。\n"+runtime):
            return
        if self.source is not source or not self.current():
            return
        try:
            if selected:
                raw,self.offset=local_clip(source,selected,self.phrase)
            else:
                raw=self.host.sync_page.core.media.read(source.sha)
            if self.offset is None or len(raw)>MAX_SIZE:
                raise ValueError()
        except (ValueError,OSError):
            self.status.setText("请核对原件、同名字幕、时间码和大小。")
            return
        if not self.current():
            self.clear()
            return
        self.status.setText("正在试听  ·  "+display(self.offset))
        self.start.setEnabled(False)
        self.end.setEnabled(True)
        proc=self.process=QProcess(self)
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.setStandardOutputFile(QProcess.nullDevice())
        proc.finished.connect(lambda code,state:self.finish(proc,code))
        proc.errorOccurred.connect(lambda err:self.finish(proc,-1) if err==QProcess.FailedToStart else None)
        self.version=self.host.store.db.total_changes
        self.limit.start(60000)
        self.guard.start(500)
        proc.start(runtime,["-I","-c",PLAY,str(self.offset)])
        if self.process is proc:
            proc.write(raw)
            proc.closeWriteChannel()

    def check(self):
        if not self.process:
            return
        db=self.host.store.db
        if not windows.unlocked() or (db.total_changes!=self.version and not self.current()):
            self.clear()
            return
        self.version=db.total_changes

    def finish(self,proc,code):
        if proc is self.process:
            self.stop()
            self.status.setText("已试听  ·  "+display(self.offset) if code==0 else
                                "无法播放，请检查 Python、PyAV、音频设备和时间码。")

    def stop(self):
        proc=self.process
        self.process=None
        self.limit.stop()
        self.guard.stop()
        self.end.setEnabled(False)
        if proc:
            dispose_process(proc)
            self.start.setEnabled(True)
            self.status.setText("试听已停止")

    def hideEvent(self,event):
        self.stop()
        super().hideEvent(event)


# Structured playback slices only explicitly selected millisecond ranges.
# Audio is decrypted to stdin and decoded in this killable child process;
# neither the source nor the audition sequence is ever written to disk.
RANGE_SLICE = r"""
import json,wave
ranges=json.loads(sys.argv[1])
if not isinstance(ranges,list) or not 1<=len(ranges)<=2000:
    sys.exit(4)
last=0
buf=io.BytesIO()
with wave.open(buf,"wb") as clip:
    clip.setparams((1,2,16000,0,"NONE",""))
    for a,b in ranges:
        if not (type(a) is int and type(b) is int and last<=a<b<=1800000):
            sys.exit(4)
        data=samples[a*32:b*32]
        if not data:
            sys.exit(4)
        clip.writeframesraw(data)
        last=b
"""
PLAY_RANGES = recording_review.DECODER + RANGE_SLICE + r"""
import winsound
raw=buf.getvalue()
while True:
    winsound.PlaySound(raw,winsound.SND_MEMORY|winsound.SND_NODEFAULT)
    if sys.argv[2]!="1":
        break
"""


class RangePlayback(QWidget):
    """A shared in-memory player for explicitly selected checked ranges."""
    def __init__(self, host, media):
        super().__init__()
        self.host, self.media = host, media
        self.process = self.permission = self.original = None
        self.guard = QTimer(self)
        self.guard.timeout.connect(self.check)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.stop)
        layout=QHBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        self.status=QLabel("尚未播放原声。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.cancel=QPushButton("停止原声")
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.stop)
        layout.addWidget(self.status,1)
        layout.addWidget(self.cancel)

    def allowed(self, check):
        try:
            return windows.unlocked() and not getattr(self.host,"blocked",False) and bool(check())
        except (OSError, ValueError, sqlite3.Error, RuntimeError):
            return False

    def start(self, source, ranges, permission, loop=False):
        self.stop()
        previous=0
        if not isinstance(ranges,(tuple,list)) or not 1<=len(ranges)<=2000:
            return False
        for a,b in ranges:
            if type(a) is not int or type(b) is not int or not previous<=a<b<=source.duration_ms:
                return False
            previous=b
        if not self.allowed(permission):
            return False
        runtime=recording_review.local_runtime()
        if not runtime:
            self.status.setText("请安装本机 Python 与 PyAV，未打开原件。")
            return False
        desc=("将只播放本次所选的原声音频区间。确认周围环境适合播放；"
              "锁屏、权限失效或关闭窗口立即停止。")
        if not self.host.confirm("确认播放原声",desc) or not self.allowed(permission):
            return False
        try:
            raw,stamp=read_original(self.media,source.digest)
        except (ValueError,OSError):
            self.status.setText("本机加密原件缺失或校验失败。")
            return False
        if not self.allowed(permission):
            return False
        self.permission=permission
        self.original=(source.digest,stamp)
        proc=self.process=QProcess(self)
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.setStandardOutputFile(QProcess.nullDevice())
        proc.finished.connect(lambda code,_: self.finished(proc,code))
        proc.errorOccurred.connect(lambda error:self.finished(proc,-1)
                                   if error==QProcess.FailedToStart else None)
        timer=300000 if loop else sum(b-a for a,b in ranges)+60000
        argv=["-I","-c",PLAY_RANGES,json.dumps(ranges,separators=(",",":")),"1" if loop else "0"]
        self.guard.start(200)
        self.deadline.start(timer)
        self.cancel.setEnabled(True)
        self.status.setText("播放中 · "+display(ranges[0][0])+("（循环最多 5 分钟）" if loop else ""))
        proc.start(runtime,argv)
        if self.process is proc:
            proc.write(raw)
            proc.closeWriteChannel()
        return self.process is proc

    def check(self):
        original=self.original
        if self.process is not None and (not original or not self.allowed(self.permission)
                or original_stamp(self.media,original[0])!=original[1]):
            self.stop()
            self.status.setText("本次权限或原件已失效，播放已停止。")

    def finished(self,proc,code):
        if proc is self.process:
            self.stop()
            self.status.setText("播放完成。" if code==0 else
                                "无法播放；请核对本机 Python、PyAV、音频设备与原件时间码。")

    def stop(self,*_):
        self.guard.stop()
        self.deadline.stop()
        proc,self.process=self.process,None
        self.permission=self.original=None
        self.cancel.setEnabled(False)
        if proc:
            dispose_process(proc)
            self.status.setText("原声已停止。")

    def hideEvent(self,event):
        self.stop()
        super().hideEvent(event)
