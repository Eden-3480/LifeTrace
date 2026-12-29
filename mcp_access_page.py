"""Explicit local desktop MCP authorization. Does not persist credentials."""
from datetime import date,timedelta
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget,QVBoxLayout,QLabel,QLineEdit,QCheckBox,QPushButton,QPlainTextEdit
import windows
import mcp_memory
from mcp_broker import Broker

class AccessPage(QWidget):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        self.broker=None
        layout=QVBoxLayout(self)
        layout.addWidget(QLabel("本地只读 MCP；授权仅本次连接，锁屏或撤销立即断开。"))
        self.first=QLineEdit((date.today()-timedelta(days=6)).isoformat())
        self.last=QLineEdit(date.today().isoformat())
        for title,edit in (("开始日期",self.first),("结束日期",self.last)):
            layout.addWidget(QLabel(title));layout.addWidget(edit)
        self.sources={}
        from cross_review import LABELS
        for kind,label in LABELS.items():
            box=QCheckBox(label)
            self.sources[kind]=box;layout.addWidget(box)
        self.start_button=QPushButton("确认范围并生成一次性客户端授权")
        self.stop_button=QPushButton("撤销授权")
        self.start_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.stop)
        layout.addWidget(self.start_button);layout.addWidget(self.stop_button)
        self.output=QPlainTextEdit();self.output.setReadOnly(True);layout.addWidget(self.output)
        self.timer=QTimer(self);self.timer.timeout.connect(self.pump)
        for edit in (self.first,self.last):edit.textChanged.connect(self.stop)
        for box in self.sources.values():box.toggled.connect(self.stop)

    def allowed(self):
        return bool(getattr(self.window,"ready",False) and not getattr(self.window,"blocked",True)
                    and windows.unlocked() and self.window.store is self.store)

    def start(self):
        self.stop()
        try:
            from vault import Vault
            self.store=self.window.store
            if not isinstance(self.store,Vault) or not self.allowed():raise ValueError()
            selected=[k for k,v in self.sources.items() if v.isChecked()]
            session=mcp_memory.Session(self.store.db,self.first.text(),self.last.text(),selected,unlocked=self.allowed)
            self.broker=Broker(session)
            self.timer.start(20)
            self.output.setPlainText("仅将以下一次性授权交给受信任的本机客户端：\n"
               "命令：LifeTrace-MCP.exe "+self.broker.name+"\n"
               "环境变量 LIFETRACE_MCP_TOKEN="+self.broker.token)
        except Exception:
            self.stop()
            self.output.setPlainText("授权未开启：请检查日期、来源与本地未锁定会话。")

    def pump(self):
        if self.broker:
            self.broker.pump()
            if self.broker.handle is None:self.stop()

    def stop(self,*_):
        self.timer.stop()
        if self.broker:self.broker.stop();self.broker=None
        self.output.clear()
