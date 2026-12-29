import json
import os
import sqlite3
import sys
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import Qt, QFileInfo, QDate, QTimer, QLockFile, QSaveFile, QIODevice, QSignalBlocker
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDateEdit, QFileDialog, QFileIconProvider, QFrame,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QSystemTrayIcon, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget, QAbstractItemView
)
import windows
import workspace
import capture_health
import memory
from hub_page import HubPage
from sync_page import SyncPage
from storage_page import StoragePage
from home_page import HomePage
from memory_page import MemoryPage
from mcp_access_page import AccessPage
from navigation import Navigation
from content_search_page import ContentSearch
from theme import Theme
from vault import Vault
from archive_page import ArchivePage
from assistant_page import AssistantPage
from capture_page import CapturePage
from activity import Store, Tracker, local
from collection import ALL, EXCLUDE, SELECTED, TRIAL_PROFILE, VERSION, capture_mode

STYLE = """
QWidget {font: 14px 'Microsoft YaHei UI'; color:#19324a; background:#f4f7fb}
QLabel#brand {font-size:25px; font-weight:700; color:#103355}
QLabel#metric {font-size:23px; font-weight:700; color:#11695e}
QLabel#hint {color:#506780; font-size:13px}
QFrame#card, QFrame#card QLabel {background:white;border-radius:10px}
QPushButton,QDateEdit,QComboBox,QSpinBox {border:1px solid #d4dfeb;border-radius:7px;
 background:white;padding:7px 13px;min-height:20px}
QPushButton:hover {border-color:#128373;background:#ebf8f5}
QPushButton#primary {background:#11695e;color:white;font-weight:600;padding:8px 20px}
QPushButton#primary:hover {background:#0e8071}
QPushButton#danger {color:#af3c40}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#danger:disabled {color:#71859b;background:#edf1f6;border-color:#e2e9f1}
QTabWidget::pane,QScrollArea {border:none}
QTabBar::tab {background:transparent;color:#526781;padding:11px 8px}
QTabBar::tab:selected {color:#096859;border-bottom:3px solid #128373;font-weight:700}
QTableWidget {background:white; alternate-background-color:#f9fbfe;
 border:1px solid #e3eaf2;border-radius:8px;selection-background-color:#d5f4ed;selection-color:#19324a}
QHeaderView::section {border:none;background:#e8eff6;padding:9px;color:#38516a}
QMenu {background:white;padding:5px}
QMenu::item {padding:8px 20px}
QMenu::item:selected {background:#dcf5ee}
QCheckBox {spacing:8px;padding:4px}
"""
APPS = ["code.exe","msedge.exe","chrome.exe","firefox.exe","notepad.exe",
        "winword.exe","excel.exe","powerpnt.exe","wps.exe","explorer.exe",
        "pycharm64.exe","idea64.exe","devenv.exe","windowsterminal.exe","obsidian.exe"]


def icon(color):
    pix = QPixmap(64,64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawRoundedRect(2,2,60,60,16,16)
    p.setBrush(QColor("white"))
    for x,h in [(14,16),(28,34),(42,24)]:
        p.drawRoundedRect(x,48-h,8,h,4,4)
    p.end()
    return QIcon(pix)


def label(text, name="hint"):
    w = QLabel(text)
    w.setObjectName(name)
    return w


def button(text, fn, name=""):
    w = QPushButton(text)
    w.setObjectName(name)
    w.clicked.connect(lambda: fn())
    return w


def row(*items):
    layout = QHBoxLayout()
    layout.setSpacing(10)
    for w in items:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(37)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    return t


def fill(t, data):
    t.setRowCount(len(data))
    for i, cells in enumerate(data):
        for j, value in enumerate(cells):
            item = QTableWidgetItem(str(value))
            item.setTextAlignment(Qt.AlignCenter)
            t.setItem(i,j,item)


def duration(n):
    return f"{n//3600:02}:{n//60%60:02}:{n%60:02}"


class Window(QWidget):
    def __init__(self, store, *, startup_name=None):
        super().__init__()
        self.store = store
        self.confirmations = set()
        self.startup_name = startup_name
        self.exit_requested = False
        self.session_paused = False
        self.app_info = {}
        self.icon_provider = QFileIconProvider()
        self.tracker = Tracker(store)
        self.session = capture_health.Session(store)
        self.health_details = None
        self.recording = self.blocked = self.ready = False
        self.day = date.today()
        self.setWindowTitle(f"LifeTrace   /   个人数据中心   {VERSION}")
        self.resize(1140,800)
        self.setMinimumSize(900,640)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20,16,20,16)
        outer.setSpacing(10)
        self.status = label("")
        self.toggle = button("", self.switch, "primary")
        self.icon_off, self.icon_on, self.icon_error = [icon(c) for c in ("#59718c","#0a987b","#bd3746")]
        outer.addLayout(row(label("LifeTrace","brand"),label(f"个人数据中心   /   {VERSION}"),None,self.status,self.toggle))
        self.tabs = QTabWidget()
        page = self.activity_page = QWidget()
        self.tabs.addTab(page,"活动概览")
        body = QVBoxLayout(page)
        body.setSpacing(14)
        self.calendar = QDateEdit(QDate.currentDate())
        self.calendar.setCalendarPopup(True)
        self.calendar.setDisplayFormat("yyyy-MM-dd")
        self.calendar.setMaximumDate(QDate.currentDate())
        self.filter = QComboBox()
        self.filter.setMinimumWidth(170)
        body.addLayout(row(self.calendar,button("今天",lambda:self.calendar.setDate(QDate.currentDate())),
                           self.filter,None,button("导出当日记录",self.export)))
        cards = QHBoxLayout()
        self.metrics = []
        for title in ("估算活跃时长","使用应用","最长连续片段"):
            frame = QFrame()
            frame.setObjectName("card")
            col = QVBoxLayout(frame)
            col.setContentsMargins(18,14,18,14)
            col.addWidget(label(title))
            val = label("", "metric")
            self.metrics.append(val)
            col.addWidget(val)
            cards.addWidget(frame)
        body.addLayout(cards)
        self.notice = label("")
        body.addWidget(self.notice)
        self.lines = table(["应用","开始","结束","时长","用途（双击修改）","项目"])
        self.lines.cellDoubleClicked.connect(self.edit_tag)
        self.ranking = table(["应用","总时长","占比"])
        self.views = QTabWidget()
        self.views.addTab(self.lines,"使用时间线")
        self.views.addTab(self.ranking,"应用排行")
        body.addWidget(self.views,1)
        self.make_settings()
        self.library = workspace.Library(self)
        self.capture_page = CapturePage(self)
        self.assistant_page = AssistantPage(self)
        self.archive_page = ArchivePage(self)
        self.hub = HubPage(self)
        self.tabs.addTab(self.hub,"数据中心")
        self.sync_page = SyncPage(self,button,label,row,table,fill)
        self.tabs.addTab(self.sync_page,"设备同步")
        self.tabs.addTab(self.capture_page,"窗口识别")
        self.tabs.addTab(self.assistant_page,"AI 助理")
        self.tabs.addTab(self.archive_page,"加密归档")
        self.memory_page = MemoryPage(self)
        self.mcp_access = AccessPage(self)
        self.tabs.addTab(self.mcp_access, "本地 MCP")
        self.home = HomePage(self, open_example=self.open_offline_example)
        self.storage_page = StoragePage(self)
        self.tabs.addTab(self.storage_page,"存储管理")
        self.tabs.insertTab(0,self.home,"首页")
        self.tabs.insertTab(1,self.memory_page,"AI 记忆")
        self.content_search = ContentSearch(self)
        self.tabs.addTab(self.content_search,"内容搜索")
        self.navigation = Navigation(self)
        self.theme = Theme(self, STYLE)
        dark = self.store.get("night_theme", False) is True
        with QSignalBlocker(self.navigation.theme):
            self.navigation.theme.setChecked(dark)
        self.navigation.theme.setText("浅色" if dark else "深色")
        self.theme.apply(dark)
        outer.addWidget(self.navigation,1)
        self.tabs.currentChanged.connect(self.change_page)
        self.disk_status=label("本机加密   ·   Windows 当前账户" if isinstance(store,Vault) else "演示环境   ·   无持久化")
        self.privacy_state=label("")
        self.privacy_state.setWordWrap(True)
        self.privacy_state.setAccessibleName("前台采集及接收授权状态")
        self.privacy_state.setToolTip("前台采集与局域网接收是独立开关。录音接收须另外允许；模型外发需核对确认，本提示不判断已发出请求是否完成。")
        self.sync_page.toggle.clicked.connect(self.refresh_privacy)
        self.sync_page.audio.toggled.connect(self.refresh_privacy)
        footer=row(self.disk_status,self.privacy_state,
                            button("示例周报",self.demo),
                            button("最小化到托盘",self.to_tray),button("退出",self.quit_app))
        footer.setStretch(1, 1)
        outer.addLayout(footer)
        self.tray = QSystemTrayIcon(self)
        self.menu = QMenu(self)
        self.menu.addAction("打开 LifeTrace",self.reveal)
        self.action = self.menu.addAction("开始记录",self.switch)
        self.menu.addAction("彻底退出",self.quit_app)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.tray_click)
        self.set_status("上次中断 · 请手动开始" if self.session.interrupted else "已暂停")
        self.tray.show()
        self.calendar.dateChanged.connect(self.refresh)
        self.filter.currentIndexChanged.connect(self.refresh)
        self.load_config()
        self.refresh()
        self.tabs.setCurrentWidget(self.home)
        self.registered = windows.register(int(self.winId()),0)
        self.ready = True
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(2000)
        self.maintenance=QTimer(self)
        self.maintenance.timeout.connect(self.maintain)
        self.maintenance.start(10000)
        self.next_archive=time.monotonic()+30

    def open_offline_example(self):
        self.mcp_access.stop()
        review = self.memory_page.cross_review
        review.show_example()
        self.navigation.go("cross")
        review.show_timeline()

    def maintain(self):
        try:
            self.store.flush()
            if time.monotonic()>=self.next_archive:
                self.next_archive=time.monotonic()+30
                self.archive_page.tick()
            if isinstance(self.store,Vault):
                if self.tabs.currentWidget()==self.settings_page:
                    self.refresh_database_size()
                self.disk_status.setText("本机加密   ·   Windows 当前账户")
        except (OSError,sqlite3.Error,ValueError) as exc:
            self.disk_status.setText("写入失败   ·   请检查磁盘空间")
            self.fail(exc)

    def show_health(self,day):
        if self.health_details is not None:
            self.health_details.reject()
        self.health_details = capture_health.Details(self,day)
        self.health_details.setAttribute(Qt.WA_DeleteOnClose)
        self.health_details.finished.connect(lambda *_: setattr(self,"health_details",None))
        self.health_details.open()

    def lock_tools(self):
        # A native session lock can interrupt the nested event loop of confirm().
        for box in tuple(self.confirmations):
            box.setText("")
            box.setWindowTitle("")
            box.reject()
        actions = [self.mcp_access.stop,self.navigation.close_picker,self.content_search.lock,self.memory_page.lock,
                   self.sync_page.stop,self.capture_page.lock,self.assistant_page.lock,self.archive_page.lock]
        if self.health_details is not None:
            actions.append(self.health_details.reject)
        if self.hub.review is not None:
            actions.append(self.hub.review.reject)
        error = None
        # A failure in one tool must not leave other sensitive pages open.
        for action in actions:
            try:
                action()
            except (OSError,sqlite3.Error,ValueError) as exc:
                error = error or exc
        if error is not None:
            self.session.interrupted = True
            self.fail(error)
        self.refresh_privacy()
        return error is None

    def demo(self):
        from datetime import timedelta
        db = Store(":memory:")
        try:
            for i in range(7):
                t=int((datetime.now().replace(hour=8,minute=0,second=0)-timedelta(days=i)).timestamp())
                for j,(app,n) in enumerate([("code.exe",22+i*6),("msedge.exe",36-i*3),("notepad.exe",10+i)]):
                    off=int(datetime.fromtimestamp(t).astimezone().utcoffset().total_seconds()/60)
                    db.save(f"demo-{i}-{j}",app,t,t+n*60,off)
                    t+=n*60+300
            first=(date.today()-timedelta(days=6)).isoformat()
            last=date.today().isoformat()
            data=memory.analyze(db.db,first,last)
            d=workspace.QDialog(self)
            d.setWindowTitle("示例周报 · 模拟数据，不写入本机数据库")
            d.resize(860,650)
            layout=QVBoxLayout(d)
            layout.addWidget(label("示例周报   /   最近七天","brand"))
            layout.addWidget(label("仅展示模拟活动，关闭后丢弃。真实数据可在「检索与复盘」中查看。"))
            chart=workspace.Trends()
            layout.addWidget(chart)
            chart.show_data(data[0],first,last)
            output=workspace.QPlainTextEdit()
            output.setStyleSheet("background:white;border:1px solid #dde6ef;border-radius:8px;padding:10px")
            output.setReadOnly(True)
            output.setPlainText(memory.report(*data,first,last,"模拟数据"))
            layout.addWidget(output)
            d.exec()
        finally:
            db.db.close()

    def change_theme(self, dark):
        # Explicit per-library preference; this does not modify Windows settings.
        try:
            self.store.set(night_theme=bool(dark))
        except (OSError,sqlite3.Error,ValueError):
            with QSignalBlocker(self.navigation.theme):
                self.navigation.theme.setChecked(self.theme.active)
            self.navigation.theme.setToolTip("无法保存主题设置，请检查本机存储")
            return
        self.theme.apply(dark)
        self.navigation.theme.setText("浅色" if dark else "深色")
        self.navigation.theme.setToolTip("切换本应用外观")

    def open_content_record(self, record):
        """Navigate to the exact rechecked record, without asking any model."""
        if self.content_search.current() != record:
            return False
        day = QDate.fromString(record.day, "yyyy-MM-dd")
        if record.kind == "notes":
            if not self.library.discard() or self.content_search.current() != record:
                return False
            note = self.store.db.execute("SELECT id,title,body FROM notes WHERE id=?", record.key).fetchone()
            if note is None:
                return False
            self.library.populate(note["id"],note["title"],note["body"])
            self.library.find.clear()
            self.navigation.go("notes")
            self.library.list_notes()
            return True
        if record.kind == "local":
            self.calendar.setDate(day)
            self.filter.setCurrentIndex(0)
            self.navigation.go("timeline")
            self.refresh()
            pos = next((i for i,r in enumerate(self.displayed) if (r["id"],)==record.key),-1)
            if pos < 0:
                return False
            self.lines.setCurrentCell(pos,0)
            self.views.setCurrentWidget(self.lines)
            self.lines.scrollToItem(self.lines.item(pos,0))
            return True
        if self.hub.busy():
            return False
        self.hub.mode.setChecked(False)
        with QSignalBlocker(self.hub.start_day), QSignalBlocker(self.hub.end_day):
            self.hub.start_day.setDate(day)
            self.hub.end_day.setDate(day)
        self.navigation.go("hub")
        self.hub.reload()
        if record.kind == "archive":
            rows = [r for r in self.hub.rows if r["kind"]=="windows"
                    and (r["event"]["device"],r["event"]["id"])==record.key]
        else:
            rows = [r for r in self.hub.rows if r["kind"]==record.kind and (r["uid"],)==record.key]
        if len(rows)!=1:
            return False
        self.hub.locate(rows,"内容搜索")
        self.hub.grid.setCurrentCell(0,0)
        return True

    def change_page(self,*args):
        if self.tabs.currentWidget() is self.content_search:
            self.content_search.reload()
        if self.tabs.currentWidget() in (self.home,self.memory_page):
            self.tabs.currentWidget().reload()
        if self.tabs.currentWidget()==self.sync_page and not self.sync_page.listener:
            self.sync_page.scan_hosts()
        if self.tabs.currentWidget()==self.hub:
            self.hub.reload()
        if self.tabs.currentWidget()==self.activity_page:
            self.refresh()
        if self.tabs.currentWidget()==self.settings_page:
            self.refresh_app_list()
            self.refresh_database_size()
        if self.tabs.currentWidget()==self.library.report_page:
            self.library.search()
        elif self.tabs.currentWidget()==self.library.page:
            self.library.list_notes()

    def edit_tag(self,i,column):
        if 0<=i<len(self.displayed):
            workspace.tag(self,self.displayed[i])

    def make_settings(self):
        page = self.settings_page = QWidget()
        self.tabs.addTab(page,"采集与隐私")
        outer = QVBoxLayout(page)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setSpacing(9)
        scroll.setWidget(panel)
        outer.addWidget(scroll,1)

        layout.addWidget(label("应用记录范围","brand"))
        hint = label("记录当前会话的前台应用和使用时段。隐私浏览窗口计入对应浏览器。窗口识别需另行手动开启。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.scope = QComboBox()
        for title, mode in (("全部应用（推荐）",ALL),("全部应用，排除指定应用",EXCLUDE),
                            ("仅记录指定应用",SELECTED)):
            self.scope.addItem(title,mode)
        self.scope.setCurrentIndex(self.scope.findData(capture_mode(self.store)))
        layout.addLayout(row(self.scope,None))

        self.rules = {SELECTED:set(self.store.get("allowed",[])),
                      EXCLUDE:set(self.store.get("excluded",[]))}
        observed = self.store.db.execute("SELECT DISTINCT app FROM activity_intervals")
        self.known_apps = set(APPS).union(*self.rules.values(), (entry[0] for entry in observed))
        self.search_apps = QLineEdit()
        self.search_apps.setPlaceholderText("搜索应用或 .exe 文件名")
        self.search_apps.setAccessibleName("搜索应用")
        self.rule_hint = label("")
        layout.addWidget(self.rule_hint)
        layout.addLayout(row(self.search_apps,button("选择 .exe",self.choose),button("输入文件名",self.add_app_name)))
        self.app_list = QListWidget()
        self.app_list.setAccessibleName("已识别应用与采集规则")
        self.app_list.setMinimumHeight(130)
        self.app_list.setMaximumHeight(210)
        layout.addWidget(self.app_list)
        self.scope.currentIndexChanged.connect(self.refresh_app_list)
        self.search_apps.textChanged.connect(self.refresh_app_list)
        self.app_list.itemChanged.connect(self.change_rule)
        self.refresh_app_list()

        layout.addWidget(label("运行设置","brand"))
        self.startup = QCheckBox("登录 Windows 时启动")
        if self.startup_name:
            try:
                self.startup.setChecked(windows.startup_enabled(self.startup_name))
            except OSError:
                self.startup.setEnabled(False)
                self.startup.setToolTip("当前无法读取 Windows 登录启动设置")
        else:
            self.startup.setEnabled(False)
        self.startup_current = self.startup.isChecked()
        self.auto_start = QCheckBox("启动后自动开始记录")
        self.auto_start.setChecked(self.store.get("auto_start",False))
        self.close_to_tray = QCheckBox("关闭窗口时最小化到托盘")
        self.close_to_tray.setChecked(self.store.get("close_to_tray",False))
        self.resume_session = QCheckBox("解锁或唤醒后继续之前的记录")
        self.resume_session.setChecked(self.store.get("resume_session",True))
        layout.addLayout(row(self.startup,self.auto_start,None))
        layout.addLayout(row(self.close_to_tray,self.resume_session,None))
        session_hint = label("锁屏与睡眠时暂停。第一次采集需手动开始。")
        session_hint.setWordWrap(True)
        layout.addWidget(session_hint)

        layout.addWidget(label("记录规则","brand"))
        self.idle = QSpinBox()
        self.idle.setRange(1,120)
        self.idle.setValue(self.store.get("idle",5))
        self.idle.setSuffix(" 分钟")
        self.idle.setAccessibleName("无输入多久后停止计时")
        layout.addLayout(row(label("无输入多久后停止计时"),self.idle,None))
        idle_hint = label("阅读或看视频时如果没有键鼠输入，时长可能偏短。可以按使用习惯调高阈值。")
        idle_hint.setWordWrap(True)
        layout.addWidget(idle_hint)
        self.retention = QComboBox()
        for days in (7,30,90,365):
            self.retention.addItem(f"{days} 天",days)
        self.retention.addItem("自定义",None)
        self.retention.addItem("永久保留",0)
        saved_days = self.store.get("days",30)
        preset = self.retention.findData(saved_days)
        self.retention.setCurrentIndex(preset if preset>=0 else self.retention.findText("自定义"))
        self.days = QSpinBox()
        self.days.setRange(1,3650)
        self.days.setValue(saved_days or 30)
        self.days.setSuffix(" 天")
        self.days.setAccessibleName("自定义保留天数")
        self.days.setVisible(self.retention.currentData() is None)
        self.retention.currentIndexChanged.connect(lambda:self.days.setVisible(self.retention.currentData() is None))
        layout.addLayout(row(label("本机保留（含今天）"),self.retention,self.days,None))

        layout.addWidget(label("数据管理","brand"))
        path = label(str(getattr(self.store,"path","临时数据库")))
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        path.setWordWrap(True)
        layout.addWidget(path)
        self.database_size = label("")
        self.refresh_database_size()
        layout.addWidget(self.database_size)
        self.remove_day = button("",lambda:self.remove(False),"danger")
        layout.addLayout(row(self.remove_day,button("清空活动、数据中心与笔记",lambda:self.remove(True),"danger"),None))
        layout.addStretch(1)
        self.save_recording = button("保存并开始记录",lambda:self.save_config(True),"primary")
        outer.addLayout(row(None,button("保存设置",self.save_config),self.save_recording))

    def app_label(self,name):
        description, _ = self.app_info.get(name,("",None))
        description = description or {"chrome.exe":"Google Chrome","msedge.exe":"Microsoft Edge",
                      "code.exe":"Visual Studio Code","explorer.exe":"文件资源管理器",
                      "notepad.exe":"记事本","winword.exe":"Microsoft Word",
                      "excel.exe":"Microsoft Excel","powerpnt.exe":"Microsoft PowerPoint",
                      "wechat.exe":"微信","qq.exe":"QQ","codex.exe":"Codex"}.get(name)
        return f"{description} · {name}" if description and description.casefold()!=name else name

    def refresh_app_list(self):
        mode = self.scope.currentData()
        self.rule_hint.setText({ALL:"应用列表 · 记录全部可识别的前台应用",
                                EXCLUDE:"排除列表 · 勾选要排除的应用，取消勾选即可移出",
                                SELECTED:"允许列表 · 勾选要记录的应用"}[mode])
        search = self.search_apps.text().strip().casefold()
        self.app_list.blockSignals(True)
        self.app_list.clear()
        for name in sorted(self.known_apps):
            text = self.app_label(name)
            if search and search not in text.casefold():
                continue
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole,name)
            item.setToolTip(text)
            if mode in self.rules:
                item.setCheckState(Qt.Checked if name in self.rules[mode] else Qt.Unchecked)
            app_icon = self.app_info.get(name,("",None))[1]
            if app_icon:
                item.setIcon(app_icon)
            self.app_list.addItem(item)
        self.app_list.blockSignals(False)

    def change_rule(self,item):
        names = self.rules.get(self.scope.currentData())
        if names is not None:
            name = item.data(Qt.UserRole)
            if item.checkState()==Qt.Checked:
                names.add(name)
            else:
                names.discard(name)

    def remember_app(self,name,path=None):
        if name not in self.app_info and path and Path(path).name.lower()==name:
            try:
                description = windows.describe(path)
                if len(self.app_info)<512:
                    app_icon = self.icon_provider.icon(QFileInfo(path)) if description is not None else None
                    self.app_info[name] = description,app_icon
            except (OSError,RuntimeError):
                pass
        if name not in self.known_apps:
            self.known_apps.add(name)
            if self.tabs.currentWidget()==self.settings_page:
                self.refresh_app_list()

    def add_app(self,name,path=None):
        self.remember_app(name,path)
        rule = self.rules.get(self.scope.currentData())
        if rule is not None:
            rule.add(name)
        self.search_apps.setText(name)
        self.refresh_app_list()

    def choose(self):
        path,_ = QFileDialog.getOpenFileName(self,"选择程序（不会运行）","","程序 (*.exe)")
        if path:
            self.add_app(Path(path).name.lower(),path)

    def add_app_name(self):
        value,ok = QInputDialog.getText(self,"添加应用","程序文件名，例如 app.exe")
        if not ok:
            return
        name = value.strip().lower()
        if len(name)<=255 and name.endswith(".exe") and len(name)>4 and not any(c in name for c in '/\\:*?"<>|'):
            self.add_app(name)
        else:
            QMessageBox.information(self,"无法添加","请输入带 .exe 后缀的程序文件名。")

    def refresh_database_size(self):
        path = getattr(self.store,"path",None)
        try:
            size = f"{path.stat().st_size / 1024:,.1f} KiB" if path else "内存库"
        except OSError:
            size = "暂不可读"
        self.database_size.setText(f"数据库文件大小  ·  {size}")

    def load_config(self):
        self.tracker.mode = capture_mode(self.store)
        self.tracker.allowed = set(self.store.get("allowed",[]))
        self.tracker.excluded = set(self.store.get("excluded",[]))
        self.tracker.limit = self.store.get("idle",5)*60
        self.store.prune(date.today(),self.store.get("days",30))
        if self.library.key and not self.store.db.execute("SELECT 1 FROM notes WHERE id=?",(self.library.key,)).fetchone():
            self.library.populate(None,"","")
        self.library.list_notes()

    def confirm(self,title,msg):
        box = QMessageBox(self)
        box.setTextFormat(Qt.PlainText)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(title)
        box.setText(msg)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        self.confirmations.add(box)
        try:
            return box.exec() == QMessageBox.Yes
        finally:
            self.confirmations.discard(box)
            box.deleteLater()

    def save_config(self,start=False):
        preset = self.retention.currentData()
        days = self.days.value() if preset is None else preset
        previous = self.store.get("days",30)
        shorter = days!=0 and (previous==0 or days<previous)
        if shorter:
            import retention
            today = date.today()
            policy = retention.limits(self.store,days)
            counts = retention.impact(self.store,policy,today)
            if self.hub.busy() or self.archive_page.busy():
                self.set_status("请等导入或归档结束后再调整")
                return
            if not self.library.discard():
                return
            details = "\n".join(f"{retention.LABELS[k]}  {n} 条" for k,n in counts.items() if n)
            if not self.confirm("缩短保留期",f"将永久删除 {sum(counts.values())} 条超期记录。自动归档会同步删除。\n{details}\n确定继续？"):
                return
            if (date.today()!=today or retention.limits(self.store,days)!=policy or
                    retention.impact(self.store,policy,today)!=counts or self.archive_page.busy() or self.hub.busy()):
                self.set_status("数据或配置已变更，请重新保存")
                return
        if self.stop() is False:
            return
        requested = self.startup.isChecked()
        if self.startup_name and requested!=self.startup_current:
            try:
                windows.set_startup(self.startup_name,requested)
                self.startup_current = requested
            except OSError:
                QMessageBox.warning(self,"无法保存登录启动设置","Windows 拒绝了此次更改，请检查当前账户权限。")
                return
        if shorter:
            self.mcp_access.stop()
            self.memory_page.lock()
            self.content_search.lock()
            self.assistant_page.invalidate()
        self.store.set(capture_mode=self.scope.currentData(),
                       allowed=sorted(self.rules[SELECTED]), excluded=sorted(self.rules[EXCLUDE]),
                       idle=self.idle.value(),days=days,auto_start=self.auto_start.isChecked(),
                       close_to_tray=self.close_to_tray.isChecked(),resume_session=self.resume_session.isChecked())
        self.load_config()
        self.store.flush()
        self.refresh()
        self.refresh_database_size()
        self.set_status("已保存 · 已暂停")
        if start:
            self.start_recording()

    def remove(self,all_days):
        when = None if all_days else self.selected()
        if self.confirm("删除记录",f"将暂停采集并永久删除{when or '全部日期'}的本机活动、标注、导入记录、笔记和数据中心记录（包括账单、健康和录音转写）。不删除外部原件。确定？"):
            if self.stop() is False:
                return
            self.mcp_access.stop()
            self.memory_page.lock()
            self.content_search.lock()
            self.store.delete(when)
            self.session.changes.clear()
            self.assistant_page.invalidate()
            self.load_config()
            self.library.search()
            self.refresh()

    def selected(self):
        return self.calendar.date().toString("yyyy-MM-dd")

    def export(self):
        day = self.selected()
        if self.recording:
            if not self.confirm("结束当前片段","导出前将暂停记录，请在完成后手动恢复。继续？"):
                return
            if self.stop() is False:
                return
        events = self.store.events(day)
        if not events:
            QMessageBox.information(self,"导出","当天没有记录。")
            return
        apps = sorted({e["app_id"] for e in events})
        if not self.confirm("导出预览",f"{day} 全部 {len(events)} 段（不受筛选限制）\n{', '.join(apps)}\n包含时间及随机设备和事件标识。文件未加密，是否继续？"):
            return
        path,_ = QFileDialog.getSaveFileName(self,"保存到本机或移动硬盘",f"LifeTrace-{day}.jsonl","JSON Lines (*.jsonl)")
        if not path:
            return
        if Path(path).suffix.lower() != ".jsonl":
            QMessageBox.warning(self,"导出失败","请使用 .jsonl 文件扩展名。")
            return
        data = "".join(json.dumps(e,ensure_ascii=False)+"\n" for e in events).encode()
        out = QSaveFile(path)
        if not out.open(QIODevice.WriteOnly) or out.write(data)!=len(data) or not out.commit():
            QMessageBox.warning(self,"导出失败","请检查目标磁盘、权限和剩余空间。")
        else:
            QMessageBox.information(self,"已导出",f"已写入 {len(events)} 段记录。")

    def refresh(self,*args):
        day = self.selected()
        state = day,self.filter.currentText(),self.store.db.total_changes,self.tracker.limit
        if getattr(self,"last_render",None)==state:
            return
        self.last_render=state
        self.remove_day.setText("删除 "+day+" 的记录")
        rows = self.store.rows(day)
        names = ["全部应用"]+sorted({r["app"] for r in rows})
        chosen = self.filter.currentText()
        if names != [self.filter.itemText(i) for i in range(self.filter.count())]:
            self.filter.blockSignals(True)
            self.filter.clear()
            self.filter.addItems(names)
            if chosen in names:
                self.filter.setCurrentText(chosen)
            self.filter.blockSignals(False)
        if self.filter.currentIndex()>0:
            rows = [r for r in rows if r["app"]==self.filter.currentText()]
        totals = Counter()
        lines = []
        longest = 0
        self.displayed=rows[::-1]
        for r in self.displayed:
            n = r["end"]-r["start"]
            longest = max(n,longest)
            totals[r["app"]] += n
            times = [local(r[k],r["offset"]).strftime("%H:%M:%S") for k in ("start","end")]
            lines.append((self.app_label(r["app"]),*times,duration(n),memory.category(r),r["project"] or "—"))
        total = sum(totals.values())
        for metric,value in zip(self.metrics,[duration(total),str(len(totals)),duration(longest)]):
            metric.setText(value)
        fill(self.lines,lines)
        fill(self.ranking,[(self.app_label(a),duration(n),f"{n/total:.1%}") for a,n in totals.most_common()])
        self.notice.setText((f"共 {len(rows)} 段   ·   最新在前   ·   无输入 {self.tracker.limit//60} 分钟后停止计时，阅读和视频可能低估"
                             if rows else "暂无记录。开始记录后，在采集范围内的前台应用停留几秒。"))

    def refresh_privacy(self,*_):
        if not hasattr(self,"privacy_state"):
            return
        active = self.recording and not self.session_paused and not self.blocked
        receiving = self.sync_page.listener is not None
        text = ("采集开启" if active else "采集暂停") + " · " + (
            ("接收含录音" if self.sync_page.core.media.enabled else "仅数据接收")
            if receiving else "接收关闭")
        text += " · 模型需确认"
        if self.privacy_state.text()!=text:
            self.privacy_state.setText(text)

    def set_status(self,text,error=False):
        self.status.setText(text)
        self.refresh_privacy()
        image = self.icon_error if error else self.icon_on if self.recording else self.icon_off
        self.tray.setIcon(image)
        self.setWindowIcon(image)
        self.tray.setToolTip("LifeTrace · "+text)
        action = "暂停记录" if self.recording else "开始记录"
        self.action.setText(action)
        self.toggle.setText(action)
        self.save_recording.setText("保存并继续记录" if self.recording else "保存并开始记录")

    def switch(self):
        if self.recording:
            self.stop()
        else:
            self.start_recording()

    def start_recording(self, *, automatic=False):
        if automatic and self.session.interrupted:
            return
        if self.tracker.mode==SELECTED and not self.tracker.allowed:
            if not automatic:
                self.reveal()
                self.tabs.setCurrentWidget(self.settings_page)
                self.set_status("请先勾选应用并保存")
            return
        if self.recording:
            return
        if self.session.active and self.stop() is False:
            return
        previous = None
        try:
            previous = self._capture_flags()
            if not automatic and not self.store.get("started_once",False):
                self.store.set(started_once=True)
            # The session writes its open marker and flushes both flags together.
            self.session.start()
        except (OSError,sqlite3.Error,ValueError) as exc:
            self.session.active = False
            if previous is not None and not self._restore_capture_flags(previous):
                self.session.interrupted = True
            self.fail(exc)
            return
        self.recording = True
        self.poll()
        self.home.update_capture()

    def _capture_flags(self):
        return [tuple(row) for row in self.store.db.execute(
            "SELECT k,v FROM settings WHERE k IN ('started_once','capture_open')")]

    def _restore_capture_flags(self, previous):
        try:
            with self.store.db:
                self.store.db.execute("DELETE FROM settings WHERE k IN ('started_once','capture_open')")
                self.store.db.executemany("INSERT INTO settings VALUES(?,?)",previous)
            self.store.flush()
            return True
        except (OSError,sqlite3.Error,ValueError):
            return False

    def stop(self):
        was_recording = self.recording
        self.recording = False
        previous = None
        try:
            self.capture_page.stop()
            if was_recording and not self.session_paused and not self.blocked and windows.unlocked():
                self.track(None,0)
            self.tracker.discard()
            self.session_paused = False
            previous = self._capture_flags() if self.session.active else None
            self.session.finish()
            # From this point a successful stop is durable; errors in the
            # read-only refresh below must not restore the open-session flag.
            previous = None
            self.set_status("已暂停")
            self.home.update_capture()
            self.refresh()
            return True
        except (OSError,sqlite3.Error,ValueError) as exc:
            if previous is not None and not self._restore_capture_flags(previous):
                self.session.interrupted = True
            self.fail(exc)
            return False

    def track(self,app,idle):
        dt = datetime.now().astimezone()
        self.tracker.sample(int(dt.timestamp()),time.monotonic(),int(dt.utcoffset().total_seconds()/60),app,idle)

    def fail(self,exc):
        self.capture_page.stop()
        self.tracker.discard()
        self.recording = False
        self.session_paused = False
        self.session.mark("计时或存储异常")
        msg = str(exc) if isinstance(exc,ValueError) else "本地存储异常，请检查磁盘后重启"
        self.set_status("已停止 · "+msg,True)
        if not self.isVisible():
            self.tray.showMessage("LifeTrace",self.status.text())

    def poll(self):
        try:
            self.refresh_privacy()
            today = date.today()
            if today!=self.day:
                import retention
                if retention.limits(self.store)['local']==1:
                    self.tracker.discard()  # Expired intervals must never be extended back into the database.
                follow = self.selected()==self.day.isoformat()
                self.day = today
                self.calendar.setMaximumDate(QDate.currentDate())
                self.memory_page.until.setMaximumDate(QDate.currentDate())
                self.memory_page.event_memory.end.setMaximumDate(QDate.currentDate())
                self.memory_page.cross_review.day.setMaximumDate(QDate.currentDate())
                if follow:
                    self.calendar.setDate(QDate.currentDate())
                self.load_config()
                self.refresh()
            if not self.recording:
                return
            if self.blocked or not windows.unlocked():
                self.pause_for_session()
                return
            self.session_paused = False
            app,idle = windows.current()
            self.track(app,idle)
            if self.tracker.app and self.tracker.app not in self.app_info:
                self.remember_app(self.tracker.app,windows.foreground_path())
            reason = ("记录中" if self.tracker.app else "空闲中" if idle>=self.tracker.limit
                      else "应用不在范围内" if app else "前台不可用")
            self.session.mark(reason)
            self.set_status(reason)
            if self.isVisible() and self.tabs.currentWidget()==self.activity_page and not QApplication.activeModalWidget():
                self.refresh()
        except (sqlite3.Error,OSError,ValueError) as exc:
            self.fail(exc)

    def pause_for_session(self):
        if not self.session_paused:
            self.capture_page.stop()
            self.tracker.discard()
            self.session_paused = True
        if not self.store.get("resume_session",True):
            self.recording = False
        self.session.mark("锁定或睡眠")
        if not self.recording:
            previous = self._capture_flags() if self.session.active else None
            try:
                self.session.finish("解锁后需手动开始")
            except (OSError,sqlite3.Error,ValueError):
                if previous is not None:
                    self._restore_capture_flags(previous)
                self.session.interrupted = True
                raise
        self.set_status("锁定、睡眠或会话不可用")

    def nativeEvent(self,event_type,message):
        if getattr(self,"ready",False):
            msg = windows.w.MSG.from_address(int(message))
            session_lost = msg.message==0x2b1 and msg.wParam in (2,4,6,7)
            sleeping = msg.message==0x218 and msg.wParam==4
            awake = msg.message==0x218 and msg.wParam in (7,18)
            if sleeping or awake:
                self.blocked = sleeping
            if session_lost or sleeping:
                fault = None
                try:
                    if self.recording:
                        self.pause_for_session()
                except (OSError,sqlite3.Error,ValueError) as exc:
                    fault = exc
                finally:
                    self.lock_tools()
                try:
                    self.store.flush()
                except (OSError,sqlite3.Error,ValueError) as exc:
                    fault = fault or exc
                if fault is not None:
                    self.session.interrupted = True
                    self.fail(fault)
            elif awake or (msg.message==0x2b1 and msg.wParam==8):
                self.tracker.discard()
        return False,0

    def tray_click(self,reason):
        if reason in (QSystemTrayIcon.Trigger,QSystemTrayIcon.DoubleClick):
            self.reveal()

    def reveal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.refresh()

    def to_tray(self):
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
        else:
            self.showMinimized()

    def quit_app(self):
        self.exit_requested = True
        self.close()
        self.exit_requested = False

    def closeEvent(self,event):
        if (not self.exit_requested and self.store.get("close_to_tray",False)
                and QSystemTrayIcon.isSystemTrayAvailable()):
            event.ignore()
            self.to_tray()
            return
        self.mcp_access.stop()
        self.capture_page.stop()
        self.memory_page.stop()
        if self.memory_page.busy() or self.capture_page.busy() or self.assistant_page.busy() or self.archive_page.busy() or self.hub.busy():
            event.ignore()
            self.reveal()
            self.status.setText("任务结束后请再退出")
            return
        if self.library.worker.isRunning():
            event.ignore()
            self.library.info.setText("请等待本次识别完成后退出。")
            return
        if not self.library.discard():
            event.ignore()
            return
        paused = self.stop()
        try:
            if paused is not False:
                self.store.flush()
        except (sqlite3.Error,ValueError,OSError) as exc:
            self.fail(exc)
            paused = False
        if paused is False and not self.confirm("未能保存","暂停或写入失败，强制退出可能丢失最近修改。仍要退出？"):
            event.ignore()
            return
        self.ready = False
        self.timer.stop()
        self.maintenance.stop()
        self.lock_tools()
        self.library.delay.stop()
        self.hub.delay.stop()
        self.home.timer.stop()
        self.theme.close()
        if self.registered:
            windows.unregister(int(self.winId()))
        self.tray.hide()
        self.store.db.close()
        event.accept()
        QApplication.quit()


def recover_local_vault(root, failure):
    from vault import preview_recovery, recover

    try:
        plan = preview_recovery(root, failure)
    except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
        QMessageBox.critical(None, "无法打开本地数据", f"{failure}\n\n"
                             "没有可核验的本账户升级备份及保留期限记录。请保留原文件，"
                             "核对 Windows 账户或使用已创建的便携归档。")
        return None
    answer = QMessageBox.question(None, "从升级备份恢复本地数据", f"{failure}\n\n"
                                  f"使用 {plan.backup_date.isoformat()} 的升级前备份恢复？"
                                  "快照日期后的更改缺失，曾手动删除的记录可能重新出现。"
                                  "恢复会按记录过的保留期限清理过期记录，保留原文件副本，"
                                  "暂停采集并要求重新配对设备。",
                                  QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
    if answer != QMessageBox.Yes:
        return None
    try:
        preserved = recover(root, plan)
    except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
        QMessageBox.critical(None, "恢复失败", "恢复未写入本地数据库。请检查磁盘空间、文件权限和升级备份后重试。")
        return None
    reopened = Vault(root)
    QMessageBox.information(None, "已恢复升级备份", "本地数据已从升级前备份恢复。\n"
                            f"原文件副本保留为 {preserved.name}。")
    return reopened


def main(*, trial=False):
    from vault import VaultUnreadable, VaultWriteError

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    if "--self-test" in sys.argv:
        # Isolated smoke test. No collection or user database.
        import tempfile
        from archive_page import backup
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            window = Window(Vault(root))
            window.timer.stop()
            assert window.tabs.currentWidget()==window.home
            assert window.navigation.active.key == "home" and not window.recording
            window.home.mode.setChecked(True)
            window.home.reload()
            window.home.mode.setChecked(False)
            period = window.memory_page
            window.navigation.go("event-drafts")
            event = period.event_memory
            assert window.tabs.currentWidget() is period and period.tabs.currentWidget() is event
            assert not event.draft
            event.demo.setChecked(True)
            assert event.events.count() > 1 and not event.save.isEnabled()
            window.lock_tools()
            assert not event.draft and not event.demo.isChecked()
            review = period.cross_review
            review.demo.setChecked(True)
            assert len(review.matches)==4 and not review.save.isEnabled()
            review.apply_selection(2)
            assert len(review.selected())==2 and "00:13:30" in review.analysis.text()
            review.lock()
            assert not review.timeline.lanes and not review.preview.toPlainText()
            desk = period.knowledge
            desk.demo.setChecked(True)
            assert desk.refs.count()==3 and not desk.ask.isEnabled()
            desk.refs.setCurrentRow(0)
            assert "#星桥" in desk.original.toPlainText()
            desk.lock()
            assert not desk.hits and not desk.original.toPlainText()
            period.generate_period(True)
            assert period.history.count()==5 and not period.store_period.isEnabled()
            period.history.setCurrentRow(0)
            assert "课程讨论" in period.evidence.toPlainText()
            period.reset_period()
            window.scope.setCurrentIndex(window.scope.findData(SELECTED))
            window.add_app("code.exe")
            window.save_config()
            for i in range(window.tabs.count()):
                window.tabs.setCurrentIndex(i)
            sync = window.sync_page
            sync.start("127.0.0.1", 0, None)
            assert sync.listener
            sync.issue()
            assert sync.core.code and not sync.image.pixmap().isNull()
            sync.audio.setChecked(True)
            assert sync.core.media.enabled
            assert "允许接收" in sync.diagnostic_report()
            sync.stop()
            assert not sync.core.media.enabled
            memory.note(window.store.db,"synthetic","test-only")
            import hub
            import hub_audio, wave
            from recording_review import Review
            review = Review(window, hub.demo(date.today())[6], sync.core.media, "a"*64)
            review.related()
            review.reject()
            from openpyxl import Workbook
            book=Workbook()
            book.active.append(["交易时间","交易对方","收/支","金额","交易单号"])
            book.active.append(["2026-01-01 09:00:00","demo","支出","3.10","ABC"])
            book.save(root/"bill.xlsx")
            assert hub.load_file(root/"bill.xlsx")[0]["data"]["amount_fen"]==310
            (root/"export.xml").write_text('<HealthData><Record type="HKQuantityTypeIdentifierStepCount" startDate="2026-01-01 08:00:00 +0800" endDate="2026-01-01 09:00:00 +0800" unit="count" value="100"/></HealthData>',encoding="utf-8")
            assert list(hub.load_file(root/"export.xml"))[0]["data"]["value"]==100
            with wave.open(str(root/"test.wav"),"wb") as f:
                f.setparams((1,2,8000,0,"NONE",""))
                f.writeframes(bytes(16000))
            assert hub_audio.recording(root/"test.wav",datetime.now().astimezone().replace(microsecond=0),"mock")["data"]["duration_ms"]==1000
            day=date.today()
            window.hub.mode.setChecked(True)
            passed_demo=len(window.hub.filtered)==12
            window.hub.mode.setChecked(False)
            hub.commit(window.store.db,hub.stage(hub.demo(day),day.isoformat(),day.isoformat())[0])
            key=os.urandom(16).hex()
            count,_=backup(window.store,root,key)
            passed = window.tracker.allowed == {"code.exe"} and not window.recording
            window.close()
            vault=Vault(root)
            restored=Store(":memory:")
            n,_=backup(restored,root,key,restore=True)
            passed=passed and passed_demo and count==n==12 and vault.db.execute("SELECT body FROM notes").fetchone()[0]=="test-only"
            restored.db.close()
            vault.db.close()
            return 0 if passed else 2
    root = Path(os.environ["LOCALAPPDATA"])/(TRIAL_PROFILE if trial else "LifeTrace")
    store = None
    recovered = False
    try:
        root.mkdir(exist_ok=True)
        lock = QLockFile(str(root/"app.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            QMessageBox.information(None,"LifeTrace","已在运行或目录不可写，请检查系统托盘。")
            return 1
        try:
            store = Vault(root)
        except VaultUnreadable as exc:
            store = recover_local_vault(root, exc)
            if store is None:
                return 1
            recovered = True
        window = Window(store,startup_name=TRIAL_PROFILE if trial else "LifeTrace")
        if trial:
            window.setWindowTitle(window.windowTitle()+" · 独立试用")
        if store.migrated:
            QMessageBox.information(window,"旧版数据已迁移","已生成账户加密数据库。原 activity.sqlite3 仍为明文，确认迁移和备份后请妥善处理。")
    except VaultWriteError as exc:
        reason = "请释放磁盘空间后重试。" if exc.full else "请检查备份完整性、磁盘和目录写入权限后重试。"
        QMessageBox.critical(None, "本地数据升级未完成", f"{exc.stage}失败。原数据库已保留。{reason}")
        return 1
    except (OSError,sqlite3.Error,ValueError):
        if store is not None:
            store.db.close()
        QMessageBox.critical(None,"LifeTrace","无法打开本地数据，请核对 Windows 账户、磁盘空间和文件权限。请勿覆盖原加密文件。")
        return 1

    def handle_error(kind,exc,tb):
        window.fail(exc)
        if not isinstance(exc,(sqlite3.Error,OSError,ValueError)):
            sys.__excepthook__(kind,exc,tb)

    sys.excepthook = handle_error
    window.show()
    if (not recovered and not store.upgraded and not window.session.interrupted
            and store.get("auto_start",False) and store.get("started_once",False)):
        QTimer.singleShot(0,lambda:window.start_recording(automatic=True) if window.ready else None)
    return app.exec()


if __name__=="__main__":
    sys.exit(main())
