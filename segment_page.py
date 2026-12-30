"""Local segment editor and one authorization-scoped citation viewer."""
import sqlite3
import weakref

from PySide6.QtCore import QProcess, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget,
                               QPlainTextEdit, QPushButton, QSlider, QSpinBox, QVBoxLayout)

import audio_segments as seg
import audio_review
from audio_review_page import Waveform
from audio_evidence import RangePlayback, display, dispose_process, original_stamp, read_original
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
    return original_stamp(media,src.digest) is not None


def _original(media, src):
    return read_original(media,src.digest)[0]


class SegmentEditor(QDialog):
    def __init__(self, parent, host, source, draft=(), allowed=lambda:True):
        super().__init__(parent)
        self.host,self.source,self.allowed=host,source,allowed
        self.media=_media(host)
        self.db=host.store.db
        self.old=seg.get(self.db,source)
        self.stamp=original_stamp(self.media,source.digest)
        self.items=list(self.old.segments if self.old else draft)
        self.suggestions=()
        self.suggested=False
        self.silence_ready=False
        self.analysis=None
        self.wave_process=None
        self.closed=False
        self.selection_epoch=0
        self.setWindowTitle("录音片段校对与定位")
        self.resize(700,610)
        layout=QVBoxLayout(self)
        self.hint=_hint("以未更改的原件时间轴为准。先试听并核对时间码与文字，再勾选校对状态。"
                        "缺少时间码的文字请保存为普通转写笔记。")
        layout.addWidget(self.hint)
        self.list=QListWidget()
        self.list.setAccessibleName("录音片段列表")
        layout.addWidget(self.list,2)
        self.wave=Waveform(source.duration_ms,self)
        layout.addWidget(self.wave)
        waves=QHBoxLayout()
        layout.addLayout(waves)
        self.wave_button=_button(waves,"加载波形",self.load_wave)
        self.wave_cancel=_button(waves,"取消",self.abort_wave)
        self.wave_cancel.setEnabled(False)
        self.zoom=QCheckBox("局部30秒")
        waves.addWidget(self.zoom)
        self.pan=QSlider(Qt.Horizontal)
        self.pan.setAccessibleName("波形局部窗口开始")
        self.pan.setRange(0,max(0,source.duration_ms-30000))
        self.pan.setEnabled(False)
        waves.addWidget(self.pan,1)
        self.zoom.toggled.connect(self.zoom_view)
        self.pan.valueChanged.connect(self.pan_view)
        self.wave.chosen.connect(self.drag_range)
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
        self.add_button=_button(editing,"添加句",self.add_cue)
        self.loop=QCheckBox("循环播放")
        editing.addWidget(self.loop)
        self.player=RangePlayback(host,self.media)
        self.loop.toggled.connect(self.player.stop)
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
        self.progress_button=_button(actions,"保存进度标记",self.save_progress)
        self.project_button=_button(actions,"关联项目",lambda:self.project(False))
        self.unproject_button=_button(actions,"撤销关联",lambda:self.project(True))
        actions.addStretch()
        _button(actions,"确认保存片段",self.commit)
        self.list.currentRowChanged.connect(self.select)
        for key,direction in (("Alt+Left",-1),("Alt+Right",1)):
            shortcut=QShortcut(QKeySequence(key),self)
            shortcut.activated.connect(lambda d=direction:self.step(d))
        self.checked.toggled.connect(lambda *_:self.update_projects())
        self.wave_timeout=QTimer(self)
        self.wave_timeout.setSingleShot(True)
        self.wave_timeout.timeout.connect(self.abort_wave)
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
        marker,_=audio_review.marker(self.host.store,source)
        index=next((i for i,cue in enumerate(self.items)
                    if marker and (cue.start_ms,cue.end_ms)==(marker.start_ms,marker.end_ms)),
                   -1 if marker else 0)
        self.draw(index)
        if marker and index<0:
            self.a.setValue(marker.start_ms)
            self.b.setValue(marker.end_ms)
            self.hint.setText("已恢复安全时间标记；未保存文字不恢复，请重新校对。")

    def current(self):
        try:
            return (not self.closed and _ok(self.host,self.allowed) and self.host.store.db is self.db
                    and seg.source(self.db,self.source.key)==self.source and self.stamp is not None
                    and original_stamp(self.media,self.source.digest)==self.stamp
                    and seg.version(self.db,self.source)==(self.old.revision if self.old else None))
        except (OSError,ValueError,sqlite3.Error,RuntimeError):
            return False

    def guard(self):
        if not self.current():
            self.reject()

    def uncheck(self,*_):
        self.selection_epoch+=1
        self.checked.setChecked(False)
        self.player.stop()
        self.wave.selected(self.a.value(),self.b.value())
        self.project_button.setEnabled(False)
        self.unproject_button.setEnabled(False)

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
        self.selection_epoch+=1
        self.player.stop()
        cue=self.items[index] if 0<=index<len(self.items) else seg.Segment(0,self.source.duration_ms,"")
        with QSignalBlocker(self.a),QSignalBlocker(self.b),QSignalBlocker(self.body):
            self.a.setValue(cue.start_ms)
            self.b.setValue(cue.end_ms)
            self.body.setPlainText(cue.text)
        self.checked.setChecked(cue.checked)
        self.wave.selected(cue.start_ms,cue.end_ms)
        if self.zoom.isChecked():
            self.zoom_view(True)
        self.update_projects()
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
        elif cue.text.strip():
            values.append(cue)
            values.sort(key=lambda item:item.start_ms)
            index=values.index(cue)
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

    def step(self,direction):
        i=self.list.currentRow()
        if 0<=i<len(self.items) and self.candidate()!=self.items[i] and not self.apply():
            return
        self.list.setCurrentRow(max(0,min(len(self.items)-1,i+direction)) if self.items else -1)

    def add_cue(self):
        self.list.setCurrentRow(-1)
        self.select(-1)
        if self.items:
            self.a.setValue(self.items[-1].end_ms)
            self.b.setValue(self.source.duration_ms)

    def drag_range(self,a,b):
        if not self.current():
            self.reject()
            return
        self.a.setValue(a)
        self.b.setValue(b)
        self.uncheck()

    def zoom_view(self,on):
        self.pan.setEnabled(on)
        if on:
            self.pan.setValue(max(0,self.a.value()-15000))
            self.pan_view(self.pan.value())
        else:
            self.wave.view(0,self.source.duration_ms)

    def pan_view(self,left):
        if self.zoom.isChecked():
            self.wave.view(left,30000)

    def load_wave(self):
        if self.wave_process or not self.current():
            return
        runtime=recording_review.local_runtime()
        if not runtime:
            self.hint.setText("请本机准备 Python 与 PyAV；可继续手工输入时间。")
            return
        if not self.host.confirm("加载本机波形","仅将原件在本机内存解码，退出时清空。") or not self.current():
            return
        try:
            raw,_=read_original(self.media,self.source.digest,self.stamp)
        except (OSError,ValueError):
            self.reject()
            return
        proc=self.wave_process=QProcess(self)
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.finished.connect(lambda code,_:self.wave_done(proc,code))
        proc.errorOccurred.connect(lambda err:self.wave_done(proc,-1) if err==QProcess.FailedToStart else None)
        self.wave_button.setEnabled(False)
        self.wave_cancel.setEnabled(True)
        self.wave_timeout.start(120000)
        proc.start(runtime,["-I","-c",recording_review.WAVEFORM,str(self.source.duration_ms)])
        if proc is self.wave_process:
            proc.write(raw)
            proc.closeWriteChannel()

    def wave_done(self,proc,code):
        if proc is not self.wave_process:
            return
        raw=bytes(proc.readAllStandardOutput())
        self.abort_wave()
        if not self.current():
            self.reject()
            return
        try:
            if code!=0:
                raise ValueError()
            peaks,active=recording_review.parse_waveform(raw,self.source.duration_ms)
        except ValueError:
            self.hint.setText("波形无法读取，仍可输入原件毫秒。")
            return
        self.wave.data(peaks,active)
        self.hint.setText("蓝色为信号、灰底为估算静音；拖动选段，长录音可局部放大。Alt+左右键切换句子。")

    def abort_wave(self,*_):
        proc,self.wave_process=self.wave_process,None
        self.wave_timeout.stop()
        self.wave_button.setEnabled(True)
        self.wave_cancel.setEnabled(False)
        if proc:
            dispose_process(proc)

    def save_progress(self):
        a,b=self.a.value(),self.b.value()
        revision=self.old.revision if self.old else None
        if not self.current() or not self.host.confirm("保存安全校对进度","仅保存原件版本、毫秒范围，不保存草稿、波形或授权。"):
            return
        if not self.current() or (a,b)!=(self.a.value(),self.b.value()):
            return
        try:
            read_original(self.media,self.source.digest,self.stamp)
            audio_review.save(self.host.store,self.source,a,b,revision)
            self.hint.setText("安全时间标记已保存；重新授权后继续校对。")
        except (ValueError,OSError,sqlite3.Error):
            self.hint.setText("进度无法保存；请检查保留期、原件与转写版本。")

    def selected_ref(self):
        if not self.old or not self.current():
            return None
        cue=self.candidate()
        if not cue.checked or cue not in self.old.segments:
            return None
        return seg.confirmed_ref(self.db,self.source,cue.start_ms,cue.end_ms)

    def update_projects(self):
        ready=bool(self.selected_ref())
        self.project_button.setEnabled(ready)
        self.unproject_button.setEnabled(ready)

    def project(self,remove):
        ref=self.selected_ref()
        if not ref:
            return
        try:
            import project_relations as relations
            choices=relations.choices(self.db)
            if remove:
                linked=set(relations.associations(self.db,ref))
                choices=tuple(x for x in choices if x[0] in linked)
            if not choices:
                self.hint.setText("没有可选的已确认项目或关联。")
                return
            labels=[label for _,label in choices]
            label,ok=QInputDialog.getItem(self,"选择已确认项目","明确选择项目身份",labels,0,False)
            if not ok or not self.current() or self.selected_ref()!=ref:
                return
            pid=choices[labels.index(label)][0]
            action="撤销关联" if remove else "确认关联"
            if not self.host.confirm(action,"仅对当前已校对、已保存的片段与所选项目执行此操作。"):
                return
            if not self.current() or self.selected_ref()!=ref:
                return
            read_original(self.media,self.source.digest,self.stamp)
            if remove:
                relations.disassociate(self.host.store,pid,ref)
            else:
                relations.associate(self.host.store,pid,ref)
            self.hint.setText(action+"完成。")
        except (ImportError,ValueError,OSError,sqlite3.Error):
            self.hint.setText("项目、片段或原件已变化，未修改项目关联。")

    def play(self):
        a,b=self.a.value(),self.b.value()
        epoch=self.selection_epoch
        self.player.start(self.source,((a,b),),lambda:self.current() and self.selection_epoch==epoch and
                          (a,b)==(self.a.value(),self.b.value()),self.loop.isChecked())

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
            dispose_process(proc)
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
        pending=tuple(self.items)
        candidate=self.candidate()
        if not self.host.confirm("确认保存录音片段","在本机加密库保存片段及本次安全时间标记。未勾选校对的文字不会进入回查或归档；原件不会改写。"):
            return
        if not self.current() or tuple(self.items)!=pending or self.candidate()!=candidate:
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
        if audio_review.retained(self.host.store,self.source):
            try:
                audio_review.save(self.host.store,self.source,candidate.start_ms,candidate.end_ms,self.old.revision)
            except (OSError,ValueError,sqlite3.Error):
                self.hint.setText("片段已保存；安全时间标记未保存，可另行重试。")
        self.update_projects()

    def wipe(self,*_):
        self.closed=True
        for modal in self.findChildren(QInputDialog):
            modal.setTextValue('')
            modal.reject()
        self.live.stop()
        self.abort_wave()
        self.wave.clear()
        self.abort()
        self.player.stop()
        self.items.clear()
        self.suggestions=()
        self.old=None
        self.a.setValue(0)
        self.b.setValue(0)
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
        self.transcript_revision=self.file_stamp=None
        self.file_verified=False
        self.permits=(False,False)
        self.selection_epoch=0
        self.closed=False
        self.setWindowTitle("已校对录音片段 · 本次回查")
        self.resize(650,470)
        layout=QVBoxLayout(self)
        self.intro="仅显示本次日期内的片段。跨界和未校对的文字不展示；收听原声需单独允许。请选中需要的时间段。"
        self.note=_hint(self.intro)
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
        try:
            return (not self.closed and _ok(self.host,self.allowed) and self.viewer_source is not None
                    and self.host.store.db is self.db and seg.source(self.db,self.key)==self.viewer_source)
        except (ValueError,sqlite3.Error,RuntimeError):
            return False

    def selection(self):
        i=self.list.currentRow()
        return (self.rows[i].start,self.rows[i].end) if 0<=i<len(self.rows) else None

    def visible_rows(self):
        return seg.scoped(self.db,self.key,self.since,self.until,audio_allowed=True,
                          text_allowed=self.text_ok.isChecked() and self.file_verified)

    def refresh(self,*_):
        if not self.current():
            self.reject()
            return
        selection=self.selection()
        db_revision=self.db.total_changes
        permits=(self.text_ok.isChecked(),self.audio_ok.isChecked())
        stamp=original_stamp(self.media,self.viewer_source.digest)
        try:
            revision=seg.version(self.db,self.viewer_source)
            initialized=self.revision is not None
            revoked=any(old and not new for old,new in zip(self.permits,permits))
            invalidated=initialized and (revoked or revision!=self.transcript_revision or stamp!=self.file_stamp)
            if stamp!=self.file_stamp:
                self.file_verified=False
            if stamp is not None and any(permits) and not self.file_verified and (
                    not initialized or stamp!=self.file_stamp or permits!=self.permits):
                # The first grant or changed on-disk identity is verified once.
                # Unrelated DB writes and timer ticks never decrypt/hash it again.
                try:
                    read_original(self.media,self.viewer_source.digest,stamp)
                    self.file_verified=True
                except (ValueError,OSError):
                    self.file_verified=False
            rows=self.visible_rows()
        except (ValueError,sqlite3.Error,RuntimeError):
            self.reject()
            return
        if not self.current() or original_stamp(self.media,self.viewer_source.digest)!=stamp:
            self.reject()
            return
        self.revision,self.transcript_revision=db_revision,revision
        self.file_stamp,self.permits=stamp,permits
        # No index-based fallback. A selection is valid only for this exact
        # source/transcript revision and the same authorized time boundaries.
        index=next((i for i,r in enumerate(rows) if (r.start,r.end)==selection),-1)
        if invalidated or index<0 and selection is not None:
            self.selection_epoch+=1
            self.player.stop()
            index=-1
        if rows!=self.rows or index!=self.list.currentRow():
            self.rows=rows
            with QSignalBlocker(self.list):
                self.list.clear()
                for row in rows:
                    self.list.addItem(f"{row.start.isoformat(timespec='milliseconds')} — "
                                      f"{row.end.isoformat(timespec='milliseconds')}")
                self.list.setCurrentRow(index)
        # A no-op refresh must not stop a playing selection or reset its row.
        self.render_selection(index)
        if stamp is None or any(permits) and not self.file_verified:
            self.note.setText("本机原件缺失或校验失败。仅显示时间；重新接收原件后请重新选段。")
        else:
            self.note.setText(self.intro)

    def render_selection(self,i):
        row=self.rows[i] if 0<=i<len(self.rows) else None
        body=(row.text or "只显示授权区间时间：未授权文字、未核对或跨界。") if row else ""
        if self.body.toPlainText()!=body:
            self.body.setPlainText(body)
        self.play_button.setEnabled(bool(row and self.audio_ok.isChecked() and self.file_verified))

    def pick(self,i):
        self.selection_epoch+=1
        self.player.stop()
        self.render_selection(i)

    def guard(self):
        if not self.current():
            self.reject()
        elif (self.revision!=self.db.total_changes or
              self.file_stamp!=original_stamp(self.media,self.viewer_source.digest)):
            self.refresh()

    def play(self):
        self.guard()
        selection=self.selection()
        if not selection or not self.audio_ok.isChecked() or not self.file_verified or not self.current():
            return
        src=self.viewer_source
        revision,stamp,epoch=self.transcript_revision,self.file_stamp,self.selection_epoch
        # Round inward; even a non-millisecond scope must not disclose samples
        # outside the authorized window.
        def micros(dt):
            instant=dt-src.start
            return (instant.days*86400+instant.seconds)*1_000_000+instant.microseconds
        a=(micros(selection[0])+999)//1000
        b=micros(selection[1])//1000
        def permitted():
            return (self.current() and self.audio_ok.isChecked() and self.selection_epoch==epoch
                    and self.selection()==selection and self.file_verified and self.file_stamp==stamp
                    and original_stamp(self.media,src.digest)==stamp
                    and seg.version(self.db,src)==revision)
        self.player.start(src,((a,b),),permitted)

    def wipe(self,*_):
        self.closed=True
        self.selection_epoch+=1
        self.poll.stop()
        self.player.stop()
        with QSignalBlocker(self.list),QSignalBlocker(self.text_ok),QSignalBlocker(self.audio_ok):
            self.list.clear()
            self.text_ok.setChecked(False)
            self.audio_ok.setChecked(False)
        self.body.clear()
        self.rows=()
        self.file_verified=False
        self.play_button.setEnabled(False)


def open_scoped(parent, host, key, since, until, allowed):
    """A reusable citation entrypoint for events, reports and project reviews."""
    if not _ok(host,allowed) or not hasattr(host,"sync_page"):
        return
    dialog=ScopedDialog(parent,host,key,since,until,allowed)
    _SCOPED.add(dialog)
    try:
        if not dialog.closed:
            dialog.exec()
    finally:
        _SCOPED.discard(dialog)
        dialog.wipe()
        dialog.deleteLater()


def close_scoped(host):
    for dialog in tuple(_SCOPED):
        if dialog.host is host:
            dialog.reject()


# Mask bins at the sample boundary, not after taking maxima for the whole
# recording. Even the first and last partially overlapping bins contain only
# the authorized cue. The original timeline remains absolute milliseconds.
_SCOPED_WAVE = recording_review.DECODER + r"""
import array,json
duration,a,b=map(int,sys.argv[1:])
if not 0<=a<b<=duration or b*32>len(samples):
    sys.exit(4)
pcm=array.array("h")
pcm.frombytes(samples[a*32:b*32])
if sys.byteorder!="little":
    pcm.byteswap()
peaks=[0]*((duration+99)//100)
for i in range(a//100,(b+99)//100):
    l=max(0,i*1600-a*16)
    r=min(len(pcm),(i+1)*1600-a*16)
    peaks[i]=max((abs(n) for n in pcm[l:r]),default=0)
sys.stdout.buffer.write(json.dumps({"peaks":peaks,"active":[]},separators=(",",":")).encode("ascii"))
"""


class ExactCueDialog(QDialog):
    """Only one checked, authorized recording hit, without segment editing."""
    def __init__(self,parent,host,scope,hit,allowed):
        super().__init__(parent)
        self.host,self.scope,self.hit,self.allowed=host,scope,hit,allowed
        self.db=host.store.db
        self.media=_media(host)
        self.db_revision=self.db.total_changes
        self.closed=False
        self.wave_process=None
        self.setWindowTitle("已校对片段 · 原声定位")
        self.resize(640,360)
        layout=QVBoxLayout(self)
        a,b=hit.ref.start_ms,hit.ref.end_ms
        self.note=_hint(f"本次精确授权区间：{display(a)} — {display(b)}（{a}–{b} 毫秒）。不读取相邻句。")
        layout.addWidget(self.note)
        self.body=QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setAccessibleName("当前授权片段的校对文字")
        self.body.setPlainText(hit.text)
        layout.addWidget(self.body)
        self.wave=Waveform(hit.source.duration_ms,self)
        self.wave.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.wave.setAccessibleName("当前授权片段的原件时间轴")
        self.wave.setToolTip("只显示本次授权区间内的信号，时间仍是原件毫秒。")
        self.wave.view(a,b-a)
        self.wave.selected(a,b)
        layout.addWidget(self.wave)
        self.audio_ok=QCheckBox("本次允许此区间的原声与波形")
        self.audio_ok.toggled.connect(self.audio_changed)
        layout.addWidget(self.audio_ok)
        self.player=RangePlayback(host,self.media)
        layout.addWidget(self.player)
        row=QHBoxLayout()
        layout.addLayout(row)
        self.wave_button=_button(row,"加载波形",self.load_wave)
        self.wave_cancel=_button(row,"取消波形",self.abort_wave)
        self.play_button=_button(row,"回听当前句",self.play)
        row.addStretch()
        _button(row,"关闭",self.reject)
        self.timeout=QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.abort_wave)
        self.poll=QTimer(self)
        self.poll.timeout.connect(self.guard)
        self.poll.start(200)
        self.finished.connect(self.wipe)
        self.audio_changed()

    def current(self, force=False):
        from cue_search import still_current
        try:
            if (self.closed or not _ok(self.host,self.allowed) or self.host.store.db is not self.db):
                return False
            now=self.db.total_changes
            valid=still_current(self.db,self.media,self.scope,self.hit,
                                data=force or self.db_revision!=now)
            if valid:
                self.db_revision=now
            return valid
        except (OSError,ValueError,sqlite3.Error,RuntimeError):
            return False

    def guard(self):
        if not self.current():
            self.reject()

    def permitted(self):
        return self.audio_ok.isChecked() and self.current()

    def audio_changed(self,*_):
        if not self.audio_ok.isChecked():
            self.player.stop()
            self.abort_wave()
            self.wave.clear()
        self.wave_button.setEnabled(self.audio_ok.isChecked() and self.wave_process is None)
        self.play_button.setEnabled(self.audio_ok.isChecked())
        self.wave_cancel.setEnabled(self.wave_process is not None)

    def play(self):
        self.guard()
        if self.permitted():
            ref=self.hit.ref
            self.player.start(self.hit.source,((ref.start_ms,ref.end_ms),),self.permitted)

    def load_wave(self):
        self.guard()
        if self.wave_process or not self.permitted():
            return
        runtime=recording_review.local_runtime()
        if not runtime:
            self.note.setText("本机尚未准备 Python 与 PyAV，仍可查看原件毫秒区间。")
            return
        try:
            raw,_=read_original(self.media,self.hit.source.digest,self.hit.stamp)
        except (ValueError,OSError):
            self.reject()
            return
        if not self.permitted():
            return
        process=self.wave_process=QProcess(self)
        process.setStandardErrorFile(QProcess.nullDevice())
        process.finished.connect(lambda code,_:self.wave_done(process,code))
        process.errorOccurred.connect(lambda error:self.wave_done(process,-1)
                                      if error==QProcess.FailedToStart else None)
        self.audio_changed()
        self.timeout.start(120000)
        a,b=self.hit.ref.start_ms,self.hit.ref.end_ms
        process.start(runtime,["-I","-c",_SCOPED_WAVE,str(self.hit.source.duration_ms),str(a),str(b)])
        if self.wave_process is process:
            process.write(raw)
            process.closeWriteChannel()

    def wave_done(self,process,code):
        if process is not self.wave_process:
            return
        raw=bytes(process.readAllStandardOutput())
        self.abort_wave()
        if not self.permitted():
            return
        try:
            if code!=0:
                raise ValueError()
            peaks,active=recording_review.parse_waveform(raw,self.hit.source.duration_ms)
            a,b=self.hit.ref.start_ms,self.hit.ref.end_ms
            if (len(peaks)!=(self.hit.source.duration_ms+99)//100 or active or
                    any(peaks[:a//100]) or any(peaks[(b+99)//100:])):
                raise ValueError()
        except ValueError:
            self.note.setText("无法读取所选区间的波形，仍可核对原件毫秒。")
            return
        self.wave.data(peaks,())

    def abort_wave(self,*_):
        process,self.wave_process=self.wave_process,None
        self.timeout.stop()
        if process:
            dispose_process(process)
        self.wave_button.setEnabled(not self.closed and self.audio_ok.isChecked())
        self.wave_cancel.setEnabled(False)

    def wipe(self,*_):
        if self.closed:
            return
        self.closed=True
        self.poll.stop()
        self.player.stop()
        self.abort_wave()
        self.wave.clear()
        self.body.clear()
        self.note.clear()
        self.hit=None
        with QSignalBlocker(self.audio_ok):
            self.audio_ok.setChecked(False)
        self.play_button.setEnabled(False)


def open_exact(parent, host, scope, ref, allowed, *, relation=None, expected=None):
    """Shared exact B/C citation viewer. No project or time/title fallback."""
    from cue_search import locate, still_current
    if not _ok(host,allowed) or not hasattr(host,"sync_page"):
        return False
    db,media=host.store.db,_media(host)
    def active():
        return _ok(host,allowed) and host.store.db is db
    try:
        hit=locate(db,media,scope,ref,relation=relation,active=active)
        if expected is not None:
            if (hit is None or expected.ref!=ref or expected.relation!=relation or
                    expected.stamp!=hit.stamp or not still_current(db,media,scope,expected,active=active)):
                return False
            hit=expected
    except (ValueError,OSError,sqlite3.Error,RuntimeError):
        return False
    if hit is None or not active():
        return False
    dialog=ExactCueDialog(parent,host,scope,hit,allowed)
    _SCOPED.add(dialog)
    try:
        dialog.exec()
        return True
    finally:
        _SCOPED.discard(dialog)
        dialog.wipe()
        dialog.deleteLater()
