"""Explicit, batched local indexing. Only the UI thread reads or writes the store."""
import queue
import sqlite3
import threading
import time
from PySide6.QtCore import QDate, QTimer, Qt
from PySide6.QtWidgets import (QDialog,QDateEdit,QVBoxLayout,QLabel,QPushButton,QComboBox,
                               QHBoxLayout,QPlainTextEdit,QMessageBox)
import assistant_page as ai
import semantic_index as ix
import knowledge as kb
import windows


def embed(out,raw):
    try:
        data=ai.request_model(ix.URL,raw,"",timeout=120)
        out.put(data["embeddings"])
    except Exception:
        out.put(None)


class IndexDialog(QDialog):
    def __init__(self,page):
        super().__init__(page)
        self.setWindowTitle("本机向量索引")
        self.resize(700,520)
        self.store=page.host.store
        self.sources={k for k,v in page.sources.items() if v.isChecked()}
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.parts=[]
        self.out=None
        self.scanner=None
        layout=QVBoxLayout(self)
        self.info=QLabel()
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        self.dates=[]
        for offset in (1-page.range.currentData(),0):
            d=QDateEdit(QDate.currentDate().addDays(offset))
            d.setDisplayFormat("yyyy-MM-dd")
            d.setMaximumDate(QDate.currentDate())
            d.setCalendarPopup(True)
            d.dateChanged.connect(self.reset)
            self.dates.append(d)
            bar.addWidget(d)
        self.plan=QPushButton("检查覆盖并预览")
        self.plan.clicked.connect(self.prepare)
        bar.addWidget(self.plan)
        self.coverage=QLabel()
        self.coverage.setWordWrap(True)
        layout.addWidget(self.coverage)
        self.batches=QComboBox()
        self.batches.currentIndexChanged.connect(self.preview)
        layout.addWidget(self.batches)
        self.content=QPlainTextEdit()
        self.content.setReadOnly(True)
        layout.addWidget(self.content)
        self.status=QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons=QHBoxLayout()
        layout.addLayout(buttons)
        self.purge=QPushButton("清空全部索引")
        self.purge.clicked.connect(self.erase)
        buttons.addWidget(self.purge)
        buttons.addStretch()
        self.cancel=QPushButton("取消更新")
        self.cancel.clicked.connect(self.cancel_work)
        buttons.addWidget(self.cancel)
        cancel=QPushButton("关闭并停止")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.go=QPushButton("确认发送全部预览批次")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.start)
        buttons.addWidget(self.go)
        self.reset()

    def reset(self,*args):
        self.timer.stop()
        if self.scanner is not None:
            self.scanner.close()
            self.scanner=None
        self.cancel.setEnabled(False)
        self.coverage.clear()
        self.out=None
        self.offset=0
        self.parts=[]
        self.batches.clear()
        self.content.clear()
        self.go.setEnabled(False)
        self.info.setText(f"全库索引 {ix.count(self.store.db)} / {ix.MAX_CHUNKS} 段    ·    BGE-M3    ·    "+ix.URL+
                          "\n按下方日期及勾选来源建索引，不按问题或人物筛选。仅使用可信本机模型。来源为 "+
                          ("、".join(kb.SOURCES[k] for k in kb.SOURCES if k in self.sources) or "未选择"))
        self.status.setText("每次最多 512 段，可重复预览接续。关闭后放弃在途结果，已完成批次会保留。")
        for w in [*self.dates,self.plan,self.purge]:
            w.setEnabled(True)

    def cancel_work(self):
        n=self.offset
        self.reset()
        self.status.setText(f"已取消，保留本次完成的 {n} 段。在途请求无法撤回，返回结果将被放弃。")

    def prepare(self):
        self.reset()
        self.scanner=ix.scan(self.store.db,self.sources,*(d.text() for d in self.dates))
        self.cancel.setEnabled(True)
        for w in [*self.dates,self.plan,self.purge]:
            w.setEnabled(False)
        self.advance()

    def advance(self):
        try:
            report=next(self.scanner)
            if not report.complete:
                self.status.setText(f"正在检查覆盖，已扫描 {report.records:,} 条。此步骤不会发送数据。")
                self.timer.start(5)
                return
            self.reset()
            self.coverage.setText(report.summary())
            self.parts=report.pending
            for i in range(0,len(self.parts),ix.BATCH):
                self.batches.addItem(f"预览第 {i//ix.BATCH+1} 批    ·    分段 {i+1} – {min(i+ix.BATCH,len(self.parts))}")
            self.go.setEnabled(bool(self.parts))
            self.status.setText(f"将发送 {len(self.parts)} 段。请从下拉框逐批核对完整请求。" if self.parts else
                                ("索引已满。" if report.total>report.indexed else "范围内没有需要更新的记录。"))
        except (ValueError,sqlite3.Error):
            self.reset()
            self.status.setText("请检查日期、来源和本机库。")

    def raw(self,offset):
        return ix.body([p.text for p in self.parts[offset:offset+ix.BATCH]])

    def preview(self,n):
        if n>=0 and self.parts:
            self.content.setPlainText(self.raw(n*ix.BATCH).decode())

    def start(self):
        if not self.parts or self.out is not None:
            return
        self.cancel.setEnabled(True)
        for w in [*self.dates,self.go,self.plan,self.purge]:
            w.setEnabled(False)
        self.dispatch()

    def dispatch(self):
        if not windows.unlocked():
            self.reject()
            return
        if self.offset>=len(self.parts):
            n=self.offset
            self.reset()
            self.status.setText(f"已保存 {n} 个分段。可再次预览检查剩余记录。")
            return
        if not ix.valid(self.store.db,self.parts[self.offset:self.offset+ix.BATCH]):
            self.reset()
            self.status.setText("原文有变更，已停止。请重新预览。")
            return
        self.out=queue.Queue()
        self.deadline=time.monotonic()+135
        self.status.setText(f"已完成 {self.offset} / {len(self.parts)} 段，正在请求本机模型。")
        threading.Thread(target=embed,args=(self.out,self.raw(self.offset)),daemon=True).start()
        self.timer.start(120)

    def poll(self):
        if self.scanner is not None:
            if not windows.unlocked():
                self.reject()
                return
            self.advance()
            return
        if self.out is None:
            return
        try:
            result=self.out.get_nowait()
        except queue.Empty:
            if time.monotonic()<self.deadline:
                return
            result=None
        if not windows.unlocked():
            self.reject()
            return
        self.timer.stop()
        self.out=None
        batch=self.parts[self.offset:self.offset+ix.BATCH]
        try:
            ix.commit(self.store.db,batch,result)
            self.store.flush()
        except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError):
            self.reset()
            self.status.setText("未能完成，请核对本机服务、模型、原文及磁盘空间。模型变化后请清空并重建。")
            return
        self.offset+=len(batch)
        self.dispatch()

    def erase(self):
        if QMessageBox.question(self,"清空全部索引","将移除所有来源的向量，不会删除原始记录。继续？",
                                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        try:
            if ix.count(self.store.db):
                with self.store.db as db:
                    db.execute("DELETE FROM semantic_vectors")
                self.store.flush()
            self.reset()
            self.status.setText("已清空。选择日期后可重新建立索引。")
        except (OSError,sqlite3.Error):
            self.status.setText("清理未能保存，请检查磁盘。")

    def done(self,result):
        self.reset()
        super().done(result)
