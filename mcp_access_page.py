"""Explicit local desktop MCP authorization. Does not persist credentials."""
from datetime import date,timedelta
import sqlite3
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QLineEdit,QCheckBox,QPushButton,QPlainTextEdit,QComboBox,QScrollArea)
import windows
import mcp_memory
from mcp_broker import Broker

class AccessPage(QWidget):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        self.broker=None
        shell=QVBoxLayout(self)
        shell.setContentsMargins(0,0,0,0)
        # Keep the privacy controls visible even if the form needs scrolling at
        # a narrow window, larger system font or per-monitor DPI.
        self.scroll=QScrollArea()
        self.scroll.setWidgetResizable(True)
        shell.addWidget(self.scroll,1)
        panel=QWidget()
        self.scroll.setWidget(panel)
        layout=QVBoxLayout(panel)
        intro=QLabel("本地只读 MCP 默认关闭。仅授权本次连接；锁屏、关闭或撤销后断开。"
                     "只把一次性令牌交给受信任的客户端；客户端可能向其模型发送结果。")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        dates=QGridLayout()
        self.first=QLineEdit((date.today()-timedelta(days=6)).isoformat())
        self.last=QLineEdit(date.today().isoformat())
        for i,(title,edit) in enumerate((("开始日期",self.first),("结束日期",self.last))):
            dates.addWidget(QLabel(title),i,0)
            dates.addWidget(edit,i,1)
        layout.addLayout(dates)
        self.sources={}
        from cross_review import LABELS
        choices=QGridLayout()
        for i,(kind,label) in enumerate(LABELS.items()):
            box=QCheckBox(label)
            self.sources[kind]=box
            choices.addWidget(box,i//3,i%3)
        layout.addLayout(choices)
        self.project_enabled=QCheckBox("另行授权项目回顾")
        self.project_load=QPushButton("查找范围内已确认项目")
        self.project=QComboBox()
        self.project.setAccessibleName("本次授权的已确认项目")
        self.project.setMinimumContentsLength(10)
        self.project.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        project_row=QHBoxLayout()
        for field in (self.project_enabled,self.project_load,self.project):
            project_row.addWidget(field)
        layout.addLayout(project_row)
        self.project_history=QCheckBox("允许读取已确认任务历史")
        self.project_comparison=QCheckBox("另行授权完整双周对比")
        self.project_text=QCheckBox("允许读取已校对片段文字")
        self.project_open_items=QCheckBox("另行授权双周未结事项")
        self.project_open_body=QCheckBox("另行授权未结事项正文")
        extra=QHBoxLayout()
        extra.addWidget(self.project_history);extra.addWidget(self.project_text)
        layout.addLayout(extra)
        layout.addWidget(self.project_comparison)
        layout.addWidget(self.project_open_items)
        layout.addWidget(self.project_open_body)
        self.project_enabled.toggled.connect(self._project_toggled)
        self.project_load.clicked.connect(self.load_projects)
        for control,signal in ((self.project,self.project.currentIndexChanged),
                               (self.project_history,self.project_history.toggled),
                               (self.project_text,self.project_text.toggled),
                               (self.project_comparison,self.project_comparison.toggled),
                               (self.project_open_items,self.project_open_items.toggled),
                               (self.project_open_body,self.project_open_body.toggled)):
            signal.connect(self._scope_toggled)
        self.consent=QCheckBox("我确认以上日期和来源，并信任将接收结果的本机客户端。")
        shell.addWidget(self.consent)
        self.start_button=QPushButton("生成一次性客户端授权")
        self.stop_button=QPushButton("撤销授权")
        self.start_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.stop)
        buttons=QHBoxLayout()
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        shell.addLayout(buttons)
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setUndoRedoEnabled(False)
        self.output.setMaximumBlockCount(8)
        layout.addWidget(self.output,1)
        self.status=QLabel("未授权")
        shell.addWidget(self.status)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.pump)
        for edit in (self.first,self.last):edit.textChanged.connect(self.stop)
        for box in self.sources.values():box.toggled.connect(self.stop)
        self.consent.toggled.connect(self._consent_changed)
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self._project_controls()

    def _project_controls(self):
        enabled=self.project_enabled.isChecked()
        self.project_load.setEnabled(enabled)
        self.project.setEnabled(enabled)
        self.project_history.setEnabled(enabled and self.sources["notes"].isChecked())
        self.project_text.setEnabled(enabled and self.sources["audio"].isChecked())
        self.project_comparison.setEnabled(enabled)
        detail=(enabled and self.project_history.isEnabled() and self.project_history.isChecked()
                and self.project_comparison.isChecked())
        self.project_open_items.setEnabled(detail)
        self.project_open_body.setEnabled(detail and self.project_open_items.isChecked())
        from PySide6.QtCore import QSignalBlocker
        for field in (self.project_open_items,self.project_open_body):
            if not field.isEnabled():
                with QSignalBlocker(field):field.setChecked(False)

    def _scope_toggled(self,*_):
        self.stop(keep_project=True)
        self._project_controls()

    def _project_toggled(self,*_):
        self.stop()
        self._project_controls()

    def load_projects(self,*_):
        self.stop()
        if not self.project_enabled.isChecked():
            return
        try:
            import entity_trends
            import project_review
            from vault import Vault
            self.store=self.window.store
            if not isinstance(self.store,Vault) or not self.allowed():
                raise ValueError()
            first,last=mcp_memory.range_days(self.first.text(),self.last.text())
            sources=mcp_memory.kinds([k for k,v in self.sources.items() if v.isChecked()])
            scope=entity_trends.Scope(first,last,sources)
            choices=project_review.projects(self.store.db,scope)
            if not self.allowed():
                raise ValueError()
            from PySide6.QtCore import QSignalBlocker
            with QSignalBlocker(self.project):
                self.project.addItem("请选择项目（同名仍独立）",None)
                for idx,(key,label) in enumerate(choices,1):
                    self.project.addItem(f"{label} · {idx}（本次序号）",key)
            self.status.setText("请选项目，按需勾选历史或片段文字，然后确认本次授权。" if choices else
                                "范围内无可核对的已确认项目。")
        except (ValueError,TypeError,sqlite3.Error,AttributeError):
            self.status.setText("未载入项目，请检查日期、来源与当前会话。")

    def _consent_changed(self,checked):
        if not checked:self.stop()
        else:self.start_button.setEnabled(True)

    def allowed(self):
        return bool(getattr(self.window,"ready",False) and not getattr(self.window,"blocked",True)
                    and windows.unlocked() and self.window.store is self.store)

    def start(self):
        if not self.consent.isChecked():return
        self.stop(keep_project=True)
        try:
            from vault import Vault
            self.store=self.window.store
            if not isinstance(self.store,Vault) or not self.allowed():raise ValueError()
            selected=[k for k,v in self.sources.items() if v.isChecked()]
            project=self.project.currentData() if self.project_enabled.isChecked() else None
            if self.project_enabled.isChecked() and project is None:
                self.status.setText("请先加载并明确选择一个已确认项目。")
                return
            session=mcp_memory.Session(self.store.db,self.first.text(),self.last.text(),selected,
              unlocked=self.allowed,project=project,history=self.project_history.isChecked(),
              text=self.project_text.isChecked(),comparison=self.project_comparison.isChecked(),
              open_items=self.project_open_items.isEnabled() and self.project_open_items.isChecked(),
              open_items_body=self.project_open_body.isEnabled() and self.project_open_body.isChecked())
            self.broker=Broker(session)
            self.timer.start(20)
            self.stop_button.setEnabled(True)
            self.status.setText("已授权本次连接（含选定项目回顾）" if project else "已授权本次连接")
            self.output.setPlainText("仅将以下一次性授权交给受信任的本机客户端：\n"
               "命令：LifeTrace-MCP.exe "+self.broker.name+"\n"
               "环境变量 LIFETRACE_MCP_TOKEN="+self.broker.token)
        except Exception:
            self.stop()
            self.status.setText("授权未开启：请检查日期、来源与本地未锁定会话。")

    def pump(self):
        if self.broker:
            self.broker.pump()
            if self.broker.handle is None:self.stop()

    def stop(self,*_,keep_project=False):
        self.timer.stop()
        if self.broker:self.broker.stop();self.broker=None
        self.output.clear()
        self.status.setText("未授权")
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.consent.blockSignals(True)
        self.consent.setChecked(False)
        self.consent.blockSignals(False)
        if not keep_project:
            from PySide6.QtCore import QSignalBlocker
            with (QSignalBlocker(self.project), QSignalBlocker(self.project_history), QSignalBlocker(self.project_text),
                  QSignalBlocker(self.project_comparison), QSignalBlocker(self.project_open_items),
                  QSignalBlocker(self.project_open_body)):
                self.project.clear()
                self.project_history.setChecked(False)
                self.project_text.setChecked(False)
                self.project_comparison.setChecked(False)
                self.project_open_items.setChecked(False)
                self.project_open_body.setChecked(False)
            self._project_controls()
