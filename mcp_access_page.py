"""Explicit local desktop MCP authorization. Does not persist credentials."""
from datetime import date,timedelta
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QLineEdit,QCheckBox,QPushButton,QPlainTextEdit)
import windows
import mcp_memory
from mcp_broker import Broker

class AccessPage(QWidget):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        self.broker=None
        layout=QVBoxLayout(self)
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
        self.consent=QCheckBox("我确认以上日期和来源，并信任将接收结果的本机客户端。")
        layout.addWidget(self.consent)
        self.start_button=QPushButton("生成一次性客户端授权")
        self.stop_button=QPushButton("撤销授权")
        self.start_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.stop)
        buttons=QHBoxLayout()
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        layout.addLayout(buttons)
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setUndoRedoEnabled(False)
        self.output.setMaximumBlockCount(8)
        layout.addWidget(self.output,1)
        self.status=QLabel("未授权")
        layout.addWidget(self.status)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.pump)
        for edit in (self.first,self.last):edit.textChanged.connect(self.stop)
        for box in self.sources.values():box.toggled.connect(self.stop)
        self.consent.toggled.connect(self._consent_changed)
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(False)

    def _consent_changed(self,checked):
        if not checked:self.stop()
        else:self.start_button.setEnabled(True)

    def allowed(self):
        return bool(getattr(self.window,"ready",False) and not getattr(self.window,"blocked",True)
                    and windows.unlocked() and self.window.store is self.store)

    def start(self):
        if not self.consent.isChecked():return
        self.stop()
        try:
            from vault import Vault
            self.store=self.window.store
            if not isinstance(self.store,Vault) or not self.allowed():raise ValueError()
            selected=[k for k,v in self.sources.items() if v.isChecked()]
            session=mcp_memory.Session(self.store.db,self.first.text(),self.last.text(),selected,unlocked=self.allowed)
            self.broker=Broker(session)
            self.timer.start(20)
            self.stop_button.setEnabled(True)
            self.status.setText("已授权本次连接")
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

    def stop(self,*_):
        self.timer.stop()
        if self.broker:self.broker.stop();self.broker=None
        self.output.clear()
        self.status.setText("未授权")
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.consent.blockSignals(True)
        self.consent.setChecked(False)
        self.consent.blockSignals(False)
