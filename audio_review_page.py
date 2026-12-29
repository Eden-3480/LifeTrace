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
            self.note.setText("原件缺失或校验失败，请重新接收。")
            self.refresh()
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
