"""Review list and bounded in-memory waveform widgets."""
from PySide6.QtCore import Qt, Signal, QTimer, QRect
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QListWidget,QListWidgetItem,
                               QLabel,QPushButton,QWidget)

import audio_review
import audio_segments as seg
from audio_evidence import display,read_original
import recording_review
import windows
import sqlite3


class Waveform(QWidget):
    chosen=Signal(int,int)

    def __init__(self,duration,parent=None):
        super().__init__(parent)
        self.duration=duration
        self.peaks=self.active=()
        self.left,self.right=0,duration
        self.selection=(0,duration)
        self.anchor=None
        self.setMinimumHeight(72)
        self.setAccessibleName("原件波形，拖动选择时间段；也可用毫秒输入框")
        self.setToolTip("灰底为估算静音，蓝色为实际信号；蓝框仅本次选段，不裁剪。")

    def data(self,peaks,active):
        self.peaks,self.active=tuple(peaks),tuple(active)
        self.update()

    def clear(self):
        self.data((),())
        self.anchor=None

    def view(self,left,span):
        span=min(max(1,span),self.duration)
        self.left=max(0,min(left,self.duration-span))
        self.right=self.left+span
        self.update()

    def selected(self,a,b):
        self.selection=(a,b)
        self.update()

    def time_at(self,x):
        return max(self.left,min(self.right,round(self.left+(self.right-self.left)*x/max(1,self.width()-1))))

    def x_at(self,ms):
        return round((ms-self.left)*(self.width()-1)/max(1,self.right-self.left))

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton and self.peaks:
            self.anchor=self.time_at(event.position().x())
            self.selected(self.anchor,self.anchor)
            event.accept()

    def mouseMoveEvent(self,event):
        if self.anchor is not None:
            self.selected(*sorted((self.anchor,self.time_at(event.position().x()))))
            event.accept()

    def mouseReleaseEvent(self,event):
        if self.anchor is not None and event.button()==Qt.LeftButton:
            a,b=sorted((self.anchor,self.time_at(event.position().x())))
            self.anchor=None
            if a<b:
                self.chosen.emit(a,b)
            event.accept()

    def paintEvent(self,event):
        p=QPainter(self)
        w,h=self.width(),self.height()
        p.fillRect(self.rect(),self.palette().base())
        if not self.peaks:
            p.setPen(self.palette().text().color())
            p.drawText(self.rect(),Qt.AlignCenter,"尚未读取原件波形")
            return
        height=max(1,(h-22)//2)
        mid=height+1
        p.fillRect(0,0,w,2*height+2,QColor("#dddddd"))
        for a,b in self.active:
            x,y=max(0,self.x_at(a)),min(w,self.x_at(b))
            if x<y:
                p.fillRect(x,0,y-x,2*height+2,QColor("#d7e9f4"))
        p.setPen(QPen(QColor("#25628c")))
        for x in range(w):
            start=self.time_at(x)//100
            end=max(start+1,(self.time_at(x+1)+99)//100)
            peak=max(self.peaks[start:end],default=0)
            size=round(height*peak/32768)
            p.drawLine(x,mid-size,x,mid+size)
        a,b=self.selection
        x,y=max(0,self.x_at(a)),min(w-1,self.x_at(b))
        if x<=y:
            p.setPen(QPen(QColor("#17689d"),2))
            p.drawRect(QRect(x,0,max(1,y-x),2*height+1))
        p.setPen(self.palette().text().color())
        p.drawText(2,h-4,display(self.left))
        p.drawText(self.rect().adjusted(0,0,-2,-1),Qt.AlignRight|Qt.AlignBottom,display(self.right))


class ReviewBoard(QDialog):
    def __init__(self,parent,host,session,allowed,prepared=lambda:False):
        super().__init__(parent)
        self.host,self.session,self.allowed,self.prepared=host,session,allowed,prepared
        self.db=host.store.db
        self.media=host.sync_page.core.media
        self.offset=0
        self.closed=False
        self.editor=None
        self.setWindowTitle("录音待校对列表")
        self.resize(650,480)
        layout=QVBoxLayout(self)
        self.note=QLabel("仅显示已接收原件及安全进度，不加载转写正文。选中后单独授权校对。")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.list=QListWidget()
        self.list.setAccessibleName("已接收待校对录音")
        layout.addWidget(self.list)
        row=QHBoxLayout()
        layout.addLayout(row)
        self.prev=QPushButton("上一页")
        self.next=QPushButton("下一页")
        self.open=QPushButton("授权并校对选中原件")
        refresh=QPushButton("刷新")
        close=QPushButton("关闭")
        for b in (self.prev,self.next,refresh,self.open,close):row.addWidget(b)
        self.prev.clicked.connect(lambda:self.turn(-1))
        self.next.clicked.connect(lambda:self.turn(1))
        refresh.clicked.connect(self.refresh)
        self.open.clicked.connect(self.open_editor)
        close.clicked.connect(self.reject)
        self.list.currentRowChanged.connect(self.select)
        self.list.itemActivated.connect(lambda *_:self.open_editor())
        self.poll=QTimer(self)
        self.poll.timeout.connect(self.guard)
        self.poll.start(200)
        self.finished.connect(self.wipe)
        self.refresh()

    def current(self):
        try:
            return (not self.closed and windows.unlocked() and not getattr(self.host,"blocked",False)
                    and self.allowed() and self.host.store.db is self.db)
        except (OSError,ValueError,sqlite3.Error,RuntimeError):
            return False

    def guard(self):
        if not self.current():
            self.reject()

    def turn(self,n):
        self.offset=max(0,self.offset+n*200)
        self.refresh()

    def refresh(self,*_):
        if not self.current():
            self.reject()
            return
        try:
            prepared=self.prepared() or recording_review.model_prepared()
            self.rows,more=audio_review.entries(self.host.store,self.media,prepared,self.session(),self.offset)
            self.note.setText("仅显示已接收原件及安全进度，不加载转写正文。选中后单独授权校对。"
                if prepared else "缺模型：请在本机准备 Python 3.12、PyAV、openai-whisper 及官方多语言 tiny.pt；"
                "从录音转写入口手动选模型，不自动下载。也可直接授权并手工校对。")
        except (ValueError,sqlite3.Error,OSError):
            self.rows=()
            more=False
        self.list.clear()
        for item in self.rows:
            marker=(" · 进度 "+display(item.progress.start_ms)+"—"+display(item.progress.end_ms)) if item.progress else ""
            w=QListWidgetItem(f"{item.start[:16]} · {item.state}{marker}\n{item.title}")
            self.list.addItem(w)
        self.prev.setEnabled(self.offset>0)
        self.next.setEnabled(more)
        self.select(-1)

    def select(self,i):
        self.open.setEnabled(bool(0<=i<len(getattr(self,"rows",())) and self.rows[i].available))

    def open_editor(self):
        i=self.list.currentRow()
        if not self.current() or not 0<=i<len(self.rows):
            return
        key=self.rows[i].key
        src=seg.source(self.db,key)
        if not src or not self.host.confirm("本次读取录音与校对文字",
            "允许在本机读取此原件及已保存的片段文字？未保存正文不从旧进度恢复。") or not self.current():
            return
        if seg.source(self.db,key)!=src or not audio_review.retained(self.host.store,src):
            self.refresh()
            return
        try:
            read_original(self.media,src.digest)
        except (ValueError,OSError):
            self.refresh()
            self.note.setText("原件缺失或校验失败，请重新接收。")
            return
        from segment_page import SegmentEditor
        clip=self.session().get(key[0])
        cues=clip.segments if clip and clip.source_revision==src.revision else ()
        d=self.editor=SegmentEditor(self,self.host,src,cues,self.current)
        try:
            d.exec()
        finally:
            self.editor=None
            d.deleteLater()
        if self.current():self.refresh()

    def wipe(self,*_):
        self.closed=True
        self.poll.stop()
        if self.editor is not None:self.editor.reject()
        self.list.clear()
        self.rows=()
        self.open.setEnabled(False)


class CueSearchBoard(QDialog):
    """Per-dialog checked-text grant, paginated in-memory search, exact locator."""
    def __init__(self,parent,host,allowed):
        from datetime import date,timedelta
        import project_relations
        from PySide6.QtCore import QDate
        from PySide6.QtGui import QKeySequence,QShortcut
        from PySide6.QtWidgets import QCheckBox,QComboBox,QDateEdit,QLineEdit
        super().__init__(parent)
        self.host,self.allowed=host,allowed
        self.db=host.store.db
        self.media=host.sync_page.core.media
        self.closed=False
        self.runner=self.result=self.scope=None
        self.visible=()
        self.offset=0
        self.epoch=0
        self.db_revision=self.db.total_changes
        self.setWindowTitle("跨录音搜索已校对片段")
        self.resize(670,480)
        layout=QVBoxLayout(self)
        dates=QHBoxLayout()
        layout.addLayout(dates)
        today=date.today()
        self.first=QDateEdit(QDate(*(today-timedelta(days=6)).timetuple()[:3]))
        self.last=QDateEdit(QDate(*today.timetuple()[:3]))
        for label,widget in (("开始日期",self.first),("截止日期（含）",self.last)):
            dates.addWidget(QLabel(label))
            dates.addWidget(widget)
            widget.setAccessibleName(label)
            widget.setDisplayFormat("yyyy-MM-dd")
            widget.setMinimumDate(QDate(1971,1,1))
            widget.setMaximumDate(QDate(*today.timetuple()[:3]))
            widget.setCalendarPopup(True)
        dates.addStretch()
        filters=QHBoxLayout()
        layout.addLayout(filters)
        self.keyword=QLineEdit()
        self.keyword.setPlaceholderText("输入一句话或关键词")
        self.keyword.setAccessibleName("片段搜索词")
        self.keyword.setMaxLength(128)
        self.keyword.setClearButtonEnabled(True)
        filters.addWidget(self.keyword,1)
        self.project=QComboBox()
        self.project.setAccessibleName("可选的已确认项目")
        self.project.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.project.setMinimumContentsLength(12)
        self.project.addItem("不限项目",None)
        if self.current():
            try:
                for identity,label in project_relations.choices(self.db):
                    self.project.addItem(label,identity)
            except (ValueError,sqlite3.Error):
                # Don't silently fall back from a selected project. No named
                # grant is available if the project index cannot be read.
                self.project.setEnabled(False)
        filters.addWidget(self.project)
        grants=QHBoxLayout()
        layout.addLayout(grants)
        self.text_ok=QCheckBox("本次允许读取所选范围的已校对文字")
        grants.addWidget(self.text_ok,1)
        self.search_button=QPushButton("搜索")
        self.cancel_button=QPushButton("取消搜索")
        grants.addWidget(self.search_button)
        grants.addWidget(self.cancel_button)
        self.note=QLabel("只查本机已校对句子。选中结果不会播放；原声另行授权。")
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.PlainText)
        layout.addWidget(self.note)
        self.list=QListWidget()
        self.list.setAccessibleName("命中的已校对录音片段")
        self.list.setWordWrap(True)
        layout.addWidget(self.list,1)
        pages=QHBoxLayout()
        layout.addLayout(pages)
        self.prev=QPushButton("上一页")
        self.next=QPushButton("下一页")
        self.up=QPushButton("上一处")
        self.down=QPushButton("下一处")
        for widget in (self.prev,self.next,self.up,self.down):
            pages.addWidget(widget)
        pages.addStretch()
        actions=QHBoxLayout()
        layout.addLayout(actions)
        self.wave_button=QPushButton("在原件波形定位…")
        actions.addWidget(self.wave_button)
        actions.addStretch()
        close=QPushButton("关闭")
        actions.addWidget(close)
        close.clicked.connect(self.reject)
        self.wave_button.clicked.connect(self.open_hit)
        self.list.itemActivated.connect(self.open_hit)
        self.list.currentRowChanged.connect(self.controls)
        self.prev.clicked.connect(lambda:self.turn(-1))
        self.next.clicked.connect(lambda:self.turn(1))
        self.up.clicked.connect(lambda:self.step(-1))
        self.down.clicked.connect(lambda:self.step(1))
        for key,step in (("Alt+Left",-1),("Alt+Right",1)):
            jump=QShortcut(QKeySequence(key),self)
            jump.activated.connect(lambda direction=step:self.step(direction))
        self.advance=QTimer(self)
        self.advance.setInterval(1)
        self.advance.timeout.connect(self.pump)
        self.poll=QTimer(self)
        self.poll.timeout.connect(self.guard)
        self.poll.start(200)
        self.first.dateChanged.connect(self.filter_changed)
        self.last.dateChanged.connect(self.filter_changed)
        self.project.currentIndexChanged.connect(self.filter_changed)
        self.keyword.textChanged.connect(self.new_keyword)
        self.keyword.returnPressed.connect(self.start_search)
        self.text_ok.toggled.connect(self.permission_changed)
        self.search_button.clicked.connect(self.start_search)
        self.cancel_button.clicked.connect(self.cancel_search)
        self.finished.connect(self.wipe)
        self.controls()

    def current(self):
        try:
            return (not self.closed and windows.unlocked() and not getattr(self.host,"blocked",False)
                    and self.allowed() is True and self.host.store.db is self.db)
        except (OSError,ValueError,sqlite3.Error,RuntimeError):
            return False

    def active(self,epoch):
        return self.current() and self.epoch==epoch and self.text_ok.isChecked()

    def controls(self,*_):
        from cue_search import PAGE_SIZE
        selected=self.list.currentRow()
        count=len(self.result.hits) if self.result is not None else 0
        self.wave_button.setEnabled(0<=selected<len(self.visible) and not self.closed)
        self.prev.setEnabled(self.offset>0)
        self.next.setEnabled(self.offset+PAGE_SIZE<count)
        self.up.setEnabled(count>0 and self.offset+selected>0)
        self.down.setEnabled(count>0 and self.offset+selected<count-1)
        self.search_button.setEnabled(not self.closed and self.text_ok.isChecked()
                                      and bool(self.keyword.text().strip()) and self.runner is None)
        self.cancel_button.setEnabled(self.runner is not None)

    def reset(self):
        self.epoch+=1
        self.advance.stop()
        runner,self.runner=self.runner,None
        if runner:
            runner.close()
        self.result=self.scope=None
        self.visible=()
        self.offset=0
        self.list.clear()
        self.controls()

    def invalidate(self):
        from PySide6.QtCore import QSignalBlocker
        with QSignalBlocker(self.text_ok):
            self.text_ok.setChecked(False)
        self.reset()
        self.note.setText("授权、片段版本、项目关联或原件已变化。旧搜索结果已清空，请重新授权搜索。")

    def filter_changed(self,*_):
        self.invalidate()

    def new_keyword(self,*_):
        if self.scope is not None or self.runner is not None or self.result is not None:
            self.reset()
            self.note.setText("搜索词已更改，请重新搜索。")
        self.controls()

    def permission_changed(self,granted):
        if not granted:
            self.reset()
            self.note.setText("已撤销本次搜索文字授权，并清空结果。")
        self.controls()

    def start_search(self):
        from datetime import datetime,time as walltime,timedelta
        from cue_search import Scope,search_steps
        if not self.current() or not self.text_ok.isChecked() or self.runner is not None:
            return
        first,last=self.first.date().toPython(),self.last.date().toPython()
        if first>last:
            self.note.setText("开始日期不能晚于截止日期。")
            return
        self.reset()
        try:
            # Convert both local midnights separately: daylight-saving shifts
            # don't extend or shrink the UTC grant beyond the chosen days.
            self.scope=Scope(datetime.combine(first,walltime.min).astimezone(),
                             datetime.combine(last+timedelta(days=1),walltime.min).astimezone(),
                             self.project.currentData(),True)
        except ValueError:
            self.note.setText("请选择有效的搜索日期。")
            return
        self.db_revision=self.db.total_changes
        epoch=self.epoch
        self.runner=search_steps(self.db,self.media,self.scope,self.keyword.text(),
                                 active=lambda:self.active(epoch))
        self.note.setText("正在搜索本机已校对片段，可取消。")
        self.advance.start()
        self.controls()

    def pump(self):
        from time import perf_counter
        if not self.current():
            self.reject()
            return
        if self.runner is None:
            return
        deadline=perf_counter()+.010
        try:
            for _ in range(16):
                next(self.runner)
                if perf_counter()>=deadline:
                    break
        except StopIteration as end:
            self.runner=None
            self.advance.stop()
            if end.value.cancelled or not self.active(self.epoch):
                self.invalidate()
                return
            self.result=end.value
            if self.check_result():
                self.show_page()
        except (ValueError,sqlite3.Error,OSError,RuntimeError):
            self.reset()
            self.note.setText("无法完成搜索。请确认搜索词、日期和本机录音是否可用。")

    def cancel_search(self):
        self.reset()
        self.note.setText("已取消，未保留部分结果。")

    def check_result(self,rows=()):
        from cue_search import data_current,still_current
        if not self.active(self.epoch):
            self.invalidate()
            return False
        try:
            now=self.db.total_changes
            if now!=self.db_revision and not data_current(self.db,self.result.hits):
                self.invalidate()
                return False
            self.db_revision=now
            stamps={}
            if not all(still_current(self.db,self.media,self.scope,h,data=False,stamps=stamps)
                       for h in rows):
                self.invalidate()
                return False
            return True
        except (ValueError,OSError,sqlite3.Error,RuntimeError):
            self.invalidate()
            return False

    def guard(self):
        if not self.current():
            self.reject()
        elif self.result is not None:
            self.check_result(self.visible)

    def show_page(self,index=-1):
        from cue_search import PAGE_SIZE
        if self.result is None:
            return
        hits=self.result.page(self.offset)
        if not self.check_result(hits):
            return
        self.visible=hits
        self.list.clear()
        for hit in hits:
            time=hit.start.astimezone().isoformat(sep=" ",timespec="seconds")
            self.list.addItem(f"{time} · {hit.ref.start_ms}–{hit.ref.end_ms} 毫秒\n{hit.text}")
        self.list.setCurrentRow(index)
        count=len(self.result.hits)
        page=self.offset//PAGE_SIZE+1
        pages=max(1,(count+PAGE_SIZE-1)//PAGE_SIZE)
        statement=(f"列出 {count} 条（达到搜索上限，非全部结果），请缩小范围。"
                   if self.result.truncated else f"匹配 {count} 条已核对片段。")
        if self.result.unavailable:
            statement+=" 有无法核验的本机原件或片段，未展示其内容。"
        self.note.setText(f"{statement} 第 {page}/{pages} 页。")
        self.controls()

    def turn(self,direction):
        from cue_search import PAGE_SIZE
        if self.result is None:
            return
        offset=self.offset+direction*PAGE_SIZE
        if 0<=offset<len(self.result.hits):
            self.offset=offset
            self.show_page()

    def step(self,direction):
        from cue_search import PAGE_SIZE
        if self.result is None:
            return
        index=self.offset+self.list.currentRow()+direction
        if not 0<=index<len(self.result.hits):
            return
        page=index//PAGE_SIZE*PAGE_SIZE
        if page==self.offset and self.check_result(self.visible):
            self.list.setCurrentRow(index-page)
        elif self.result is not None:
            self.offset=page
            self.show_page(index-page)

    def open_hit(self,*_):
        from segment_page import open_exact
        i=self.list.currentRow()
        if self.result is None or not 0<=i<len(self.visible) or not self.check_result(self.visible):
            return
        hit=self.visible[i]
        scope,epoch=self.scope,self.epoch
        if not open_exact(self,self.host,scope,hit.ref,lambda:self.active(epoch),
                          relation=hit.relation,expected=hit):
            if self.current():
                self.invalidate()
        else:
            self.guard()

    def wipe(self,*_):
        from PySide6.QtCore import QSignalBlocker
        self.closed=True
        self.poll.stop()
        self.reset()
        with QSignalBlocker(self.keyword),QSignalBlocker(self.text_ok):
            self.keyword.clear()
            self.text_ok.setChecked(False)
        self.project.clear()
        self.note.clear()
