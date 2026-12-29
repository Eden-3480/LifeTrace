"""Local segment editor and one authorization-scoped citation viewer."""
import hashlib
import sqlite3
import weakref

from PySide6.QtCore import QProcess, QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget,
                               QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout)

import audio_segments as seg
from audio_evidence import RangePlayback, display
from media_sync import MAX_SIZE
import recording_review
import windows

_SCOPED = weakref.WeakSet()


def _ok(host, permitted):
    try:
        return windows.unlocked() and not getattr(host, "blocked", False) and permitted() is True
    except (OSError, ValueError, sqlite3.Error, RuntimeError):
        return False


def _hint(text):
    w=QLabel(text)
    w.setWordWrap(True)
    w.setTextFormat(Qt.PlainText)
    return w


def _button(layout, title, fn):
    b=QPushButton(title)
    b.clicked.connect(fn)
    layout.addWidget(b)
    return b


def _media(host):
    return host.sync_page.core.media


def _file_available(media, src):
    try:
        path=media.clip(src.digest)
        return (path.is_file() and not path.is_symlink() and not path.parent.is_symlink()
                and not path.parent.is_junction() and 0 < path.stat().st_size <= MAX_SIZE+65536)
    except (ValueError,OSError,AttributeError):
        return False


def _original(media, src):
    if not _file_available(media,src):
        raise ValueError("原件缺失或内容校验失败。")
    data=media.read(src.digest)
    if not data or len(data)>MAX_SIZE or hashlib.sha256(data).hexdigest()!=src.digest:
        raise ValueError("原件缺失或内容校验失败。")
    return data


class SegmentEditor(QDialog):
    def __init__(self, parent, host, source, draft=(), allowed=lambda:True):
        super().__init__(parent)
        self.host,self.source,self.allowed=host,source,allowed
        self.media=_media(host)
        self.db=host.store.db
        self.old=seg.get(self.db,source)
        self.items=list(self.old.segments if self.old else draft)
        self.suggestions=()
        self.suggested=False
        self.silence_ready=False
        self.analysis=None
        self.closed=False
        self.setWindowTitle("录音片段校对与定位")
        self.resize(650,520)
        layout=QVBoxLayout(self)
        self.hint=_hint("以未更改的原件时间轴为准。先试听并核对时间码与文字，再勾选校对状态。"
                        "缺少时间码的文字请保存为普通转写笔记。")
        layout.addWidget(self.hint)
        self.list=QListWidget()
        self.list.setAccessibleName("录音片段列表")
        layout.addWidget(self.list,2)
        bounds=QHBoxLayout()
        layout.addLayout(bounds)
        self.a,self.b=QSpinBox(),QSpinBox()
        for widget,name in ((self.a,"开始毫秒"),(self.b,"结束毫秒")):
            bounds.addWidget(QLabel(name))
            widget.setAccessibleName(name)
            widget.setRange(0,source.duration_ms)
            bounds.addWidget(widget)
        self.checked=QCheckBox("已核对时间码和文字")
        bounds.addWidget(self.checked)
        self.body=QPlainTextEdit()
        self.body.setAccessibleName("选段文字")
        layout.addWidget(self.body,2)
        editing=QHBoxLayout()
        layout.addLayout(editing)
        self.apply_button=_button(editing,"应用当前修改",self.apply)
        self.split_button=_button(editing,"拆分（指定切点）",self.split)
        self.merge_button=_button(editing,"与下一段合并",self.merge)
        self.loop=QCheckBox("循环播放")
        editing.addWidget(self.loop)
        self.player=RangePlayback(host,self.media)
        player_row=QHBoxLayout()
        layout.addLayout(player_row)
        self.listen=_button(player_row,"试听当前选段",self.play)
        self.analyze_button=_button(player_row,"分析静音",self.analyze)
        self.stop_button=_button(player_row,"取消分析",self.abort)
        self.stop_button.setEnabled(False)
        self.use=_button(player_row,"应用静音建议",self.toggle_suggestion)
        self.use.setEnabled(False)
        self.listen_suggestion=_button(player_row,"试听建议区间",self.play_suggestions)
        self.listen_suggestion.setEnabled(False)
        layout.addWidget(self.player)
        actions=QHBoxLayout()
        layout.addLayout(actions)
        _button(actions,"关闭",self.reject)
        actions.addStretch()
        _button(actions,"确认保存片段",self.commit)
        self.list.currentRowChanged.connect(self.select)
        for widget in (self.a,self.b,self.body):
            # Substantive changes invalidate a prior check. A user explicitly
            # re-checks AFTER editing; mere navigation never changes it.
            signal=widget.valueChanged if isinstance(widget,QSpinBox) else widget.textChanged
            signal.connect(self.uncheck)
        self.analysis_timeout=QTimer(self)
        self.analysis_timeout.setSingleShot(True)
        self.analysis_timeout.timeout.connect(self.abort)
        self.live=QTimer(self)
        self.live.timeout.connect(self.guard)
        self.live.start(200)
        self.finished.connect(self.wipe)
        self.draw(0)

    def current(self):
        return (not self.closed and _ok(self.host,self.allowed) and seg.source(self.db,self.source.key)==self.source
                and _file_available(self.media,self.source))

    def guard(self):
        if not self.current():
            self.reject()

    def uncheck(self,*_):
        self.checked.setChecked(False)
        self.player.stop()

    def draw(self,index):
        with QSignalBlocker(self.list):
            self.list.clear()
            for cue in self.items:
                text=cue.text.split("\n",1)[0][:32]
                self.list.addItem(f"{display(cue.start_ms)} – {display(cue.end_ms)}  "
                                  f"{'已核对' if cue.checked else '待核对'}  {text}")
            self.list.setCurrentRow(index if 0<=index<len(self.items) else -1)
        self.select(self.list.currentRow())

    def select(self,index):
        self.player.stop()
        cue=self.items[index] if 0<=index<len(self.items) else seg.Segment(0,self.source.duration_ms,"")
        with QSignalBlocker(self.a),QSignalBlocker(self.b),QSignalBlocker(self.body):
            self.a.setValue(cue.start_ms)
            self.b.setValue(cue.end_ms)
            self.body.setPlainText(cue.text)
        self.checked.setChecked(cue.checked)
        self.split_button.setEnabled(0<=index<len(self.items))
        self.merge_button.setEnabled(0<=index<len(self.items)-1)
        self.apply_button.setText("应用当前修改" if index>=0 else "添加有可信时间码的片段")

    def candidate(self):
        return seg.Segment(self.a.value(),self.b.value(),self.body.toPlainText(),self.checked.isChecked())

    def apply(self):
        if not self.current():
            self.reject()
            return False
        index=self.list.currentRow()
        values=list(self.items)
        cue=self.candidate()
        if index>=0:
            values[index]=cue
        elif cue.text.strip() and not values:
            values.append(cue)
            index=0
        else:
            return False
        try:
            self.items=list(seg._validated(values,self.source.duration_ms))
        except ValueError as exc:
            self.hint.setText(str(exc))
            return False
        self.draw(index)
        return True

    def split(self):
        i=self.list.currentRow()
        if i<0 or not self.apply():
            return
        cue=self.items[i]
        a,b=cue.start_ms,cue.end_ms
        if b-a<2:
            return
        mid,ok=QInputDialog.getInt(self,"手工指定拆分切点","原件时间轴上的切点（毫秒）",
                                   (a+b)//2,a+1,b-1)
        if not ok or not self.current():
            return
        left,ok=QInputDialog.getMultiLineText(self,"前一段文字","请按原声输入切点前的实际文字",cue.text)
        if not ok or not self.current():
            return
        right,ok=QInputDialog.getMultiLineText(self,"后一段文字","请按原声输入切点后的实际文字")
        if not ok or not self.current():
            return
        try:
            values=self.items[:i]+list(seg.split(cue,mid,left,right))+self.items[i+1:]
            self.items=list(seg._validated(values,self.source.duration_ms))
            self.draw(i)
        except ValueError as exc:
            self.hint.setText(str(exc))

    def merge(self):
        i=self.list.currentRow()
        if not 0<=i<len(self.items)-1 or not self.apply():
            return
        try:
            values=self.items[:i]+[seg.merge(*self.items[i:i+2])]+self.items[i+2:]
            self.items=list(seg._validated(values,self.source.duration_ms))
            self.draw(i)
        except ValueError as exc:
            self.hint.setText(str(exc))

    def play(self):
        a,b=self.a.value(),self.b.value()
        self.player.start(self.source,((a,b),),self.current,self.loop.isChecked())

    def analyze(self):
        if self.analysis or not self.current():
            return
        runtime=recording_review.local_runtime()
        if not runtime:
            self.hint.setText("本机缺少 Python/PyAV；仍可手工定位和保存文字。")
            return
        if not self.host.confirm("本机分析静音","仅用本机解码器在内存检测，不联网，不写回原件。") or not self.current():
            return
        try:
            raw=_original(self.media,self.source)
        except (OSError,ValueError):
            self.hint.setText("本机加密原件缺失或校验失败。")
            return
        proc=self.analysis=QProcess(self)
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.finished.connect(lambda code,_:self.analyzed(proc,code))
        proc.errorOccurred.connect(lambda error:self.analyzed(proc,-1)
                                   if error==QProcess.FailedToStart else None)
        self.analyze_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.analysis_timeout.start(120000)
        self.hint.setText("本机分析中，可随时取消。")
        proc.start(runtime,["-I","-c",recording_review.SILENCE,str(self.source.duration_ms)])
        if self.analysis is proc:
            proc.write(raw)
            proc.closeWriteChannel()

    def analyzed(self,proc,code):
        if proc is not self.analysis:
            return
        data=bytes(proc.readAllStandardOutput())
        self.abort()
        if not self.current():
            return
        try:
            if code!=0:
                raise ValueError()
            self.suggestions=recording_review.parse_silence(data,self.source.duration_ms)
        except ValueError:
            self.hint.setText("静音分析失败；可继续使用原件手动定位。")
            return
        self.silence_ready=True
        self.suggested=False
        self.use.setText("应用静音建议")
        self.use.setEnabled(bool(self.suggestions))
        self.listen_suggestion.setEnabled(False)
        self.hint.setText(f"检测到 {len(self.suggestions)} 个非静音播放区间；原件未改变。"
                          if self.suggestions else "未发现满足阈值的非静音区间。仍可直接试听原件。")

    def abort(self,*_):
        proc,self.analysis=self.analysis,None
        self.analysis_timeout.stop()
        self.analyze_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        if proc:
            if proc.state()!=QProcess.NotRunning:
                proc.kill()
                proc.waitForFinished(2000)
            proc.deleteLater()
            self.hint.setText("分析已停止。")

    def toggle_suggestion(self):
        self.player.stop()
        self.suggested=not self.suggested and self.silence_ready and bool(self.suggestions)
        self.use.setText("撤销静音建议" if self.suggested else "应用静音建议")
        self.listen_suggestion.setEnabled(self.suggested)
        self.hint.setText("已应用至本次试听，时间码和原件仍不变。"
                          if self.suggested else "已撤销，仍可按原件时间轴选择。")

    def play_suggestions(self):
        if self.suggested:
            self.player.start(self.source,self.suggestions,lambda:self.suggested and self.current(),
                              self.loop.isChecked())

    def commit(self):
        if not self.apply():
            return
        if not self.host.confirm("确认保存录音片段","仅在本机加密库保存片段。未勾选校对的文字不会进入回查或归档；原件不会改写。"):
            return
        if not self.current():
            self.reject()
            return
        try:
            _original(self.media,self.source)
            self.old=seg.save(self.host.store,self.source,self.items,
                              expected=self.old.revision if self.old else None)
        except (ValueError,sqlite3.Error,OSError) as exc:
            self.hint.setText(str(exc) if isinstance(exc,ValueError) else "无法保存片段，请核对本机存储。")
            return
        self.hint.setText("已保存片段；原件未改变。")

    def wipe(self,*_):
        self.closed=True
        for modal in self.findChildren(QInputDialog):
            modal.setTextValue('')
            modal.reject()
        self.live.stop()
        self.abort()
        self.player.stop()
        self.items.clear()
        self.suggestions=()
        self.old=None
        with QSignalBlocker(self.list),QSignalBlocker(self.body):
            self.list.clear()
            self.body.clear()


class ScopedDialog(QDialog):
    """Read/show/play only when the caller's live scope still grants access."""
    def __init__(self, parent, host, key, since, until, allowed):
        super().__init__(parent)
        self.host,self.key,self.since,self.until,self.allowed=host,key,since,until,allowed
        self.db=host.store.db
        self.media=_media(host)
        self.viewer_source=seg.source(self.db,key) if _ok(host,allowed) else None
        self.revision=None
        self.setWindowTitle("已校对录音片段 · 本次回查")
        self.resize(650,470)
        layout=QVBoxLayout(self)
        self.note=_hint("仅显示本次日期内的片段。跨界和未校对的文字不展示；收听原声需单独允许。")
        layout.addWidget(self.note)
        toggles=QHBoxLayout()
        layout.addLayout(toggles)
        self.text_ok=QCheckBox("本次允许已校对文字")
        self.audio_ok=QCheckBox("本次允许回听原声")
        toggles.addWidget(self.text_ok)
        toggles.addWidget(self.audio_ok)
        self.list=QListWidget()
        self.list.setAccessibleName("授权范围内片段")
        layout.addWidget(self.list,2)
        self.body=QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setAccessibleName("已授权片段原文")
        layout.addWidget(self.body,2)
        self.player=RangePlayback(host,self.media)
        layout.addWidget(self.player)
        buttons=QHBoxLayout()
        layout.addLayout(buttons)
        self.play_button=_button(buttons,"回听所选授权区间",self.play)
        _button(buttons,"关闭",self.reject)
        self.rows=()
        self.poll=QTimer(self)
        self.poll.timeout.connect(self.guard)
        self.poll.start(200)
        self.text_ok.toggled.connect(self.refresh)
        self.audio_ok.toggled.connect(self.refresh)
        self.list.currentRowChanged.connect(self.pick)
        self.finished.connect(self.wipe)
        self.refresh()

    def current(self):
        return (_ok(self.host,self.allowed) and self.viewer_source is not None
                and seg.source(self.db,self.key)==self.viewer_source)

    def visible_rows(self):
        text_allowed=self.text_ok.isChecked() and _file_available(self.media,self.viewer_source)
        return seg.scoped(self.db,self.key,self.since,self.until,audio_allowed=True,text_allowed=text_allowed)

    def refresh(self,*_):
        self.player.stop()
        try:
            self.rows=self.visible_rows() if self.current() else ()
        except (ValueError,sqlite3.Error):
            self.rows=()
        self.revision=self.db.total_changes
        with QSignalBlocker(self.list):
            self.list.clear()
            for row in self.rows:
                self.list.addItem(f"{row.start.isoformat(timespec='milliseconds')} — "
                                  f"{row.end.isoformat(timespec='milliseconds')}")
            self.list.setCurrentRow(0 if self.rows else -1)
        self.pick(self.list.currentRow())
        if self.viewer_source and not _file_available(self.media,self.viewer_source):
            self.note.setText("本机原件缺失。仅显示时间；重新接收原件后可核对文字和原声。")

    def pick(self,i):
        self.player.stop()
        row=self.rows[i] if 0<=i<len(self.rows) else None
        self.body.setPlainText((row.text or "只显示授权区间时间：未授权文字、未核对或跨界。") if row else "")
        self.play_button.setEnabled(bool(row and self.audio_ok.isChecked() and
                                         _file_available(self.media,self.viewer_source)))

    def guard(self):
        if not self.current():
            self.reject()
        elif self.revision!=self.db.total_changes or not _file_available(self.media,self.viewer_source):
            self.refresh()

    def play(self):
        i=self.list.currentRow()
        if not self.audio_ok.isChecked() or not 0<=i<len(self.rows) or not self.current():
            return
        row=self.rows[i]
        src=self.viewer_source
        # Round inward; even a non-millisecond scope must not disclose samples
        # outside the authorized window.
        def micros(dt):
            instant=dt-src.start
            return (instant.days*86400+instant.seconds)*1_000_000+instant.microseconds
        a=(micros(row.start)+999)//1000
        b=micros(row.end)//1000
        self.player.start(src,((a,b),),lambda:self.audio_ok.isChecked() and self.current()
                          and _file_available(self.media,src) and row in self.visible_rows())

    def wipe(self,*_):
        self.poll.stop()
        self.player.stop()
        with QSignalBlocker(self.list),QSignalBlocker(self.text_ok),QSignalBlocker(self.audio_ok):
            self.list.clear()
            self.text_ok.setChecked(False)
            self.audio_ok.setChecked(False)
        self.body.clear()
        self.rows=()


def open_scoped(parent, host, key, since, until, allowed):
    """A reusable citation entrypoint for events, reports and project reviews."""
    if not _ok(host,allowed) or not hasattr(host,"sync_page"):
        return
    dialog=ScopedDialog(parent,host,key,since,until,allowed)
    _SCOPED.add(dialog)
    try:
        dialog.exec()
    finally:
        _SCOPED.discard(dialog)
        dialog.wipe()
        dialog.deleteLater()


def close_scoped(host):
    for dialog in tuple(_SCOPED):
        if dialog.host is host:
            dialog.reject()
