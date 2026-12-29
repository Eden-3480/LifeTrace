"""Desktop presentation for the same bounded read-only project service as MCP."""
import sqlite3

from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget)

import cross_review
import project_review as service
import windows

LABEL = dict(evidence="原件", segment="录音片段", task="待办", decision="决定",
             change="版本变更", suggestion="未核实建议", event="关联事件", report="关联报告",
             history_unknown="未知历史")
STATE = dict(open="待完成",done="已完成",active="现行",superseded="已被取代",
             unknown="未知",not_created="尚未建立",not_granted="未授权",no_evidence="无可核对历史",
             verified="已核对",unverified="未核实")
METRIC = dict(computer_seconds="电脑",phone_seconds="手机",overlap_seconds="重叠",
              combined_seconds="前台并集",audio_seconds="录音时长（单列）")


class ProjectReviewDialog(QDialog):
    PAGE=40
    def __init__(self,parent,scope,node,allowed):
        super().__init__(parent)
        self.parent_page=parent
        self.host=parent.owner.host
        self.store=parent.owner.store()
        self.scope=scope
        self.node=node
        self.allowed=allowed
        self.result=None
        self.page=0
        self.selected=None
        self.setWindowTitle("项目回顾")
        self.resize(760,540)
        outer=QVBoxLayout(self)
        scroll=QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        panel=QWidget()
        scroll.setWidget(panel)
        layout=QVBoxLayout(panel)
        intro=QLabel("仅按已确认项目和当前授权的日期/来源回顾。未核实建议不是事实；不调用模型。")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        options=QHBoxLayout()
        self.history=QCheckBox("授权待办与决定历史")
        self.history.setEnabled("notes" in scope.sources)
        self.text=QCheckBox("授权录音片段文字")
        self.text.setEnabled("audio" in scope.sources)
        refresh=QPushButton("生成项目回顾")
        refresh.clicked.connect(self.refresh)
        for widget in (self.history,self.text,refresh):
            options.addWidget(widget)
        layout.addLayout(options)
        self.status=QLabel("勾选所需的单独权限，再生成回顾。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.summary=QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setMaximumHeight(102)
        layout.addWidget(self.summary)
        controls=QHBoxLayout()
        self.previous=QPushButton("上一页")
        self.next=QPushButton("下一页")
        self.previous.clicked.connect(lambda:self.turn(-1))
        self.next.clicked.connect(lambda:self.turn(1))
        for widget in (self.previous,self.next):
            controls.addWidget(widget)
        layout.addLayout(controls)
        self.items=QListWidget()
        self.items.setAccessibleName("按时间排列的项目回顾结果，方向键浏览，回车回查")
        self.items.setMinimumHeight(100)
        layout.addWidget(self.items)
        self.items.currentRowChanged.connect(self.pick)
        self.items.itemActivated.connect(lambda _:self.pick(self.items.currentRow()))
        detail_controls=QHBoxLayout()
        self.citations=QComboBox()
        self.citations.setAccessibleName("项目证据原件")
        self.citations.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.citations.setMinimumContentsLength(12)
        self.open=QPushButton("核对原件 / 定位片段")
        self.open.clicked.connect(self.open_source)
        detail_controls.addWidget(self.citations,1)
        detail_controls.addWidget(self.open)
        layout.addLayout(detail_controls)
        revisions=QHBoxLayout()
        self.version_button=QPushButton("核对当时版本")
        self.current_button=QPushButton("查看当前状态")
        self.version_button.clicked.connect(self.open_version)
        self.current_button.clicked.connect(self.open_current)
        revisions.addWidget(self.version_button);revisions.addWidget(self.current_button)
        layout.addLayout(revisions)
        self.detail=QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(80)
        layout.addWidget(self.detail,1)
        self.history.toggled.connect(self.clear)
        self.text.toggled.connect(self.clear)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.check)
        self.finished.connect(self.close_content)
        self.timer.start(300)
        self.clear()

    def valid(self):
        return bool(self.allowed() and windows.unlocked() and
                    self.store is self.parent_page.owner.store() and
                    not getattr(self.host,"blocked",False))

    def check(self):
        if not self.valid():
            self.reject()

    def close_content(self,*_):
        self.timer.stop()
        self.clear()

    def clear(self,*_):
        self.result=None
        self.selected=None
        self.page=0
        with QSignalBlocker(self.items):
            self.items.clear()
        self.citations.clear()
        self.open.setEnabled(False)
        self.version_button.setEnabled(False)
        self.current_button.setEnabled(False)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        for widget in (self.summary,self.detail):
            widget.clear()
        self.status.setText("权限或选择已更新，请重新生成项目回顾。")

    def refresh(self,*_):
        self.clear()
        if not self.valid():
            self.reject()
            return
        try:
            self.result=service.build(self.store.db,self.scope,self.node,
                                      history=self.history.isChecked(),text=self.text.isChecked())
            if not self.valid():
                self.reject()
                return
            r=self.result
            history=STATE.get(r.history_status,r.history_status)
            totals=" · ".join(f"{METRIC[k]} {n/60:g} 分" for k,n in r.totals.items())
            days="\n".join(f"{d} 前台并集 {x['combined_seconds']/60:g} 分" for d,x in r.days.items())
            self.summary.setPlainText(f"{r.label} · {r.source_count} 个独立原件 · 任务历史：{history}\n{totals}\n{days}")
            self.populate()
        except (ValueError,sqlite3.Error) as exc:
            self.status.setText(str(exc) if isinstance(exc,ValueError) else "项目资料无法读取，请缩小范围。")

    def turn(self,n):
        if not self.valid():
            self.reject()
            return
        if self.result:
            self.page=max(0,min((len(self.result.rows)-1)//self.PAGE,self.page+n))
            self.populate()

    def populate(self):
        if not self.result:
            return
        start=self.page*self.PAGE
        with QSignalBlocker(self.items):
            self.items.clear()
            for r in self.result.rows[start:start+self.PAGE]:
                t=r.start.astimezone(self.scope.zone).strftime("%m-%d %H:%M")
                title=r.title or cross_review.LABELS[r.source]
                item=QListWidgetItem(f"{t} · {LABEL[r.category]} · {title[:72]}")
                item.setData(Qt.UserRole,r)
                self.items.addItem(item)
        self.status.setText(f"核对记录 · 第 {self.page+1} 页 · {len(self.result.rows)} 项")
        self.previous.setEnabled(self.page>0)
        self.next.setEnabled(start+self.PAGE<len(self.result.rows))
        self.pick(-1)

    def fresh(self,row):
        if not self.valid():
            raise ValueError("会话、项目或日期授权已失效。")
        return service.recheck(self.store.db,self.scope,self.node,row,
                    history=self.history.isChecked(),text=self.text.isChecked())

    def pick(self,index):
        self.detail.clear()
        self.citations.clear()
        self.open.setEnabled(False)
        self.version_button.setEnabled(False)
        self.current_button.setEnabled(False)
        self.selected=None
        if index<0 or not self.items.item(index):
            return
        try:
            r=self.fresh(self.items.item(index).data(Qt.UserRole))
            self.selected=r
            stat=dict(r.details)
            lines=[r.title,r.excerpt]
            if "start_state" in stat:
                lines.append("期初："+STATE[stat["start_state"]]+"；期末："+STATE[stat["end_state"]])
                if "current_state" in stat:
                    lines.append("当前："+STATE[stat["current_state"]]+"；期内新建/完成/取代："+"/".join(
                        "是" if stat[k] else "否" for k in ("new","completed","superseded")))
            if "historical_version" in stat:
                lines.append(f"所示历史版本 {stat['historical_version']}")
            if "action" in stat:
                lines.append(f"{stat['action']} · {STATE.get(stat['state'],stat['state'])}")
            self.detail.setPlainText("\n".join(x for x in lines if x))
            for num,key in enumerate(r.support,1):
                self.citations.addItem(f"来源 {num} · {cross_review.LABELS[key[0]]}",key)
            self.open.setEnabled(bool(r.support))
            self.version_button.setEnabled(r.category in {"task","decision","change"} and "historical_version" in stat)
            self.current_button.setEnabled("current_state" in stat)
        except (ValueError,sqlite3.Error):
            self.clear()
            self.status.setText("原件、项目或授权已变化。请重新生成项目回顾。")

    def open_version(self,*_):
        if self.selected is None:
            return
        try:
            row=self.fresh(self.selected)
            history=service.task_version(self.store.db,self.scope,self.node,row,
                          history=self.history.isChecked(),text=self.text.isChecked())
            if not self.valid():
                self.reject()
                return
            self.detail.setPlainText(f"历史版本 {history.sequence} · {history.stamp} · "
                f"{STATE.get(history.state,history.state)}\n{history.draft.title}\n\n{history.draft.detail}")
        except (ValueError,sqlite3.Error):
            self.detail.clear()
            self.status.setText("旧版本或原件无法核对，重新生成回顾后再试。")

    def open_current(self,*_):
        if self.selected is None:
            return
        try:
            state=dict(self.fresh(self.selected).details)
            if "current_state" in state:
                label=STATE[state["current_state"]]
                version=state.get("current_version")
                self.detail.setPlainText(f"当前状态（不等同期末）：{label}"+(f" · 当前版本 {version}" if version else ""))
        except (ValueError,sqlite3.Error):
            self.detail.clear()
            self.status.setText("当前状态或原件无法核对，请重新生成。")

    def open_source(self,*_):
        if not self.selected or not self.result:
            return
        key=self.citations.currentData()
        if not key:
            return
        try:
            row=self.selected
            self.fresh(row)
            original=next((x for x in self.result.rows if x.key==("source",*key)),None)
            if original is None:
                raise ValueError("原件不在当前项目授权内。")
            self.fresh(original)
            if key[0]=="audio":
                from segment_page import open_scoped
                lo,hi=self.scope.bounds()
                if row.category=="segment":
                    lo,hi=row.start,row.end
                if lo>=hi:
                    raise ValueError("录音时长不足以定位。")
                def allowed():
                    try:
                        return self.selected is row and self.fresh(row) is not None
                    except (ValueError,sqlite3.Error):
                        return False
                open_scoped(self,self.host,key[1],lo,hi,allowed)
            elif original.clipped:
                self.detail.setPlainText("原件跨越授权范围，仅展示时段："+original.start.isoformat()+" — "+original.end.isoformat())
            else:
                item,raw=cross_review.source_row(self.store.db,*key)
                if item is None or not self.valid():
                    raise ValueError("原件已失效。")
                self.detail.setPlainText(cross_review.source_body(item,raw)[:4000])
        except (ValueError,sqlite3.Error,ImportError) as exc:
            self.detail.clear()
            self.status.setText(str(exc) if isinstance(exc,ValueError) else "原件无法读取或录音片段入口尚不可用。")
