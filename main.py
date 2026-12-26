import json
import os
import sqlite3
import sys
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import Qt, QDate, QTimer, QLockFile, QSaveFile, QIODevice
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDateEdit, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QSystemTrayIcon, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget, QAbstractItemView
)
import windows
import workspace
import memory
from hub_page import HubPage
from sync_page import SyncPage
from storage_page import StoragePage
from home_page import HomePage
from memory_page import MemoryPage
from vault import Vault
from archive_page import ArchivePage
from assistant_page import AssistantPage
from capture_page import CapturePage
from activity import Store, Tracker, local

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
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.tracker = Tracker(store)
        self.recording = self.blocked = self.ready = False
        self.day = date.today()
        self.setWindowTitle("LifeTrace   /   个人数据中心   1.7")
        self.resize(1140,800)
        self.setMinimumSize(900,640)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26,22,26,20)
        outer.setSpacing(14)
        self.status = label("")
        self.toggle = button("", self.switch, "primary")
        self.icon_off, self.icon_on, self.icon_error = [icon(c) for c in ("#59718c","#0a987b","#bd3746")]
        outer.addLayout(row(label("LifeTrace","brand"),label("个人数据中心   /   1.7"),None,self.status,self.toggle))
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs,1)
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
        self.home = HomePage(self)
        self.storage_page = StoragePage(self)
        self.tabs.addTab(self.storage_page,"存储管理")
        self.tabs.insertTab(0,self.home,"首页")
        self.tabs.insertTab(1,self.memory_page,"AI 记忆")
        self.tabs.currentChanged.connect(self.change_page)
        self.disk_status=label("本机加密   ·   Windows 当前账户" if isinstance(store,Vault) else "演示环境   ·   无持久化")
        outer.addLayout(row(self.disk_status,None,
                            button("示例周报",self.demo),
                            button("最小化到托盘",self.to_tray),button("退出",self.close)))
        self.tray = QSystemTrayIcon(self)
        self.menu = QMenu(self)
        self.menu.addAction("打开 LifeTrace",self.reveal)
        self.action = self.menu.addAction("开始记录",self.switch)
        self.menu.addAction("退出",self.close)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.tray_click)
        self.set_status("已暂停")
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

    def maintain(self):
        try:
            self.store.flush()
            if time.monotonic()>=self.next_archive:
                self.next_archive=time.monotonic()+30
                self.archive_page.tick()
            if isinstance(self.store,Vault):
                self.disk_status.setText("本机加密   ·   Windows 当前账户")
        except (OSError,sqlite3.Error,ValueError) as exc:
            self.disk_status.setText("写入失败   ·   请检查磁盘空间")
            self.fail(exc)

    def lock_tools(self):
        self.memory_page.lock()
        if self.hub.review is not None:
            self.hub.review.reject()
        self.sync_page.stop()
        self.capture_page.lock()
        self.assistant_page.lock()
        self.archive_page.lock()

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

    def change_page(self,*args):
        if self.tabs.currentWidget() in (self.home,self.memory_page):
            self.tabs.currentWidget().reload()
        if self.tabs.currentWidget()==self.sync_page and not self.sync_page.listener:
            self.sync_page.scan_hosts()
        if self.tabs.currentWidget()==self.hub:
            self.hub.reload()
        if self.tabs.currentWidget()==self.activity_page:
            self.refresh()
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
        layout = QVBoxLayout(page)
        layout.setSpacing(12)
        layout.addWidget(label("选择要记录的应用，保存后点击「开始记录」。每次启动均为暂停状态。",""))
        layout.addWidget(label("只按程序文件名区分。浏览器隐私窗口也会计时，不想记录时请暂停。"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        scroll.setWidget(inner)
        self.grid = QGridLayout(inner)
        self.grid.setAlignment(Qt.AlignTop)
        self.checks = {}
        chosen = self.store.get("allowed",[])
        for name in sorted(set(APPS+chosen)):
            self.add_check(name,name in chosen)
        layout.addWidget(scroll,1)
        layout.addLayout(row(button("选择其他 .exe",self.choose),None,button("保存设置",self.save_config,"primary")))
        self.idle = QSpinBox()
        self.idle.setRange(1,120)
        self.idle.setValue(self.store.get("idle",5))
        self.days = QSpinBox()
        self.days.setRange(1,3650)
        self.days.setValue(self.store.get("days",30))
        layout.addLayout(row(label("无输入多久后停止计时"),self.idle,label("分钟"),None,
                             label("本机保留"),self.days,label("天（含今天）")))
        layout.addWidget(label("本机数据由 Windows 当前账户保护，明文导出文件需自行保管。"))
        path = label(str(getattr(self.store,"path","临时数据库")))
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        path.setWordWrap(True)
        layout.addWidget(path)
        self.remove_day = button("",lambda:self.remove(False),"danger")
        layout.addLayout(row(self.remove_day,button("清空活动、数据中心与笔记",lambda:self.remove(True),"danger"),None))

    def add_check(self,name,checked):
        if name not in self.checks:
            box = QCheckBox(name.replace("&","&&"))
            i = len(self.checks)
            self.grid.addWidget(box,i//3,i%3)
            self.checks[name] = box
        self.checks[name].setChecked(checked)

    def choose(self):
        path,_ = QFileDialog.getOpenFileName(self,"选择程序（不会运行）","","程序 (*.exe)")
        if path:
            self.add_check(Path(path).name.lower(),True)

    def load_config(self):
        self.tracker.allowed = set(self.store.get("allowed",[]))
        self.tracker.limit = self.store.get("idle",5)*60
        self.store.prune(date.today(),self.store.get("days",30))
        if self.library.key and not self.store.db.execute("SELECT 1 FROM notes WHERE id=?",(self.library.key,)).fetchone():
            self.library.populate(None,"","")
        self.library.list_notes()

    def confirm(self,title,msg):
        return QMessageBox.question(self,title,msg,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes

    def save_config(self):
        if self.days.value()<self.store.get("days",30) and not self.confirm("缩短保留期","将立即删除超期记录，确定继续？"):
            return
        self.stop()
        if self.days.value()<self.store.get("days",30):
            self.memory_page.lock()
        self.store.set(allowed=[k for k,v in self.checks.items() if v.isChecked()],
                       idle=self.idle.value(),days=self.days.value())
        self.load_config()
        self.refresh()
        self.set_status("已保存 · 已暂停")

    def remove(self,all_days):
        when = None if all_days else self.selected()
        if self.confirm("删除记录",f"将暂停采集并永久删除{when or '全部日期'}的本机活动、标注、导入记录、笔记和数据中心记录（包括账单、健康和录音转写）。不删除外部原件。确定？"):
            self.stop()
            self.memory_page.lock()
            self.store.delete(when)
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
            self.stop()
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
            lines.append((r["app"],*times,duration(n),memory.category(r),r["project"] or "—"))
        total = sum(totals.values())
        for metric,value in zip(self.metrics,[duration(total),str(len(totals)),duration(longest)]):
            metric.setText(value)
        fill(self.lines,lines)
        fill(self.ranking,[(a,duration(n),f"{n/total:.1%}") for a,n in totals.most_common()])
        self.notice.setText((f"共 {len(rows)} 段   ·   最新在前   ·   无输入 {self.tracker.limit//60} 分钟后停止计时，阅读和视频可能低估"
                             if rows else "暂无记录。保存允许列表并开始后，切换到所选应用至少 4 秒。"))

    def set_status(self,text,error=False):
        self.status.setText(text)
        image = self.icon_error if error else self.icon_on if self.recording else self.icon_off
        self.tray.setIcon(image)
        self.setWindowIcon(image)
        self.tray.setToolTip("LifeTrace · "+text)
        action = "暂停记录" if self.recording else "开始记录"
        self.action.setText(action)
        self.toggle.setText(action)

    def switch(self):
        if self.recording:
            self.stop()
        elif not self.tracker.allowed:
            self.reveal()
            self.tabs.setCurrentWidget(self.settings_page)
            self.set_status("请先勾选应用并保存")
        else:
            self.recording = True
            self.poll()

    def stop(self):
        self.capture_page.stop()
        if self.recording:
            self.recording = False
            self.track(None,0)
        self.tracker.discard()
        self.set_status("已暂停")
        self.refresh()

    def track(self,app,idle):
        dt = datetime.now().astimezone()
        self.tracker.sample(int(dt.timestamp()),time.monotonic(),int(dt.utcoffset().total_seconds()/60),app,idle)

    def fail(self,exc):
        self.capture_page.stop()
        self.tracker.discard()
        self.recording = False
        msg = str(exc) if isinstance(exc,ValueError) else "本地存储异常，请检查磁盘后重启"
        self.set_status("已停止 · "+msg,True)
        if not self.isVisible():
            self.tray.showMessage("LifeTrace",self.status.text())

    def poll(self):
        try:
            today = date.today()
            if today!=self.day:
                follow = self.selected()==self.day.isoformat()
                self.day = today
                self.calendar.setMaximumDate(QDate.currentDate())
                self.memory_page.until.setMaximumDate(QDate.currentDate())
                if follow:
                    self.calendar.setDate(QDate.currentDate())
                self.load_config()
                self.refresh()
            if not self.recording:
                return
            if self.blocked or not windows.unlocked():
                self.capture_page.stop()
                self.tracker.discard()
                self.set_status("锁定或会话不可用")
                return
            app,idle = windows.current()
            self.track(app,idle)
            self.set_status("记录中" if self.tracker.app else "空闲中" if idle>=self.tracker.limit else "等待允许的应用")
            if self.isVisible() and self.tabs.currentWidget()==self.activity_page and not QApplication.activeModalWidget():
                self.refresh()
        except (sqlite3.Error,OSError,ValueError) as exc:
            self.fail(exc)

    def nativeEvent(self,event_type,message):
        if getattr(self,"ready",False):
            msg = windows.w.MSG.from_address(int(message))
            if msg.message==0x2b1 or (msg.message==0x218 and msg.wParam in (4,7,18)):
                if msg.message==0x2b1 and msg.wParam in (2,4,6,7) or msg.message==0x218 and msg.wParam==4:
                    self.lock_tools()
                    self.store.flush()
                if msg.message==0x218 and msg.wParam in (4,7,18):
                    self.blocked = msg.wParam==4
                if self.recording:
                    try:
                        self.track(None,0)
                    except (sqlite3.Error,ValueError) as exc:
                        self.fail(exc)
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

    def closeEvent(self,event):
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
        try:
            self.stop()
            self.store.flush()
        except (sqlite3.Error,ValueError,OSError) as exc:
            self.fail(exc)
            if not self.confirm("未能保存","写入失败，强制退出可能丢失最近的修改。仍要退出？"):
                event.ignore()
                return
        self.ready = False
        self.timer.stop()
        self.maintenance.stop()
        self.lock_tools()
        self.library.delay.stop()
        self.hub.delay.stop()
        self.home.timer.stop()
        if self.registered:
            windows.unregister(int(self.winId()))
        self.tray.hide()
        self.store.db.close()
        event.accept()
        QApplication.quit()


def main():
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
            window.home.mode.setChecked(True)
            window.home.reload()
            window.home.mode.setChecked(False)
            period = window.memory_page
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
            window.checks["code.exe"].setChecked(True)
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
    root = Path(os.environ["LOCALAPPDATA"])/"LifeTrace"
    try:
        root.mkdir(exist_ok=True)
        lock = QLockFile(str(root/"app.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            QMessageBox.information(None,"LifeTrace","已在运行或目录不可写，请检查系统托盘。")
            return 1
        store=Vault(root)
        window = Window(store)
        if store.migrated:
            QMessageBox.information(window,"旧版数据已迁移","已生成账户加密数据库。原 activity.sqlite3 仍为明文，确认迁移和备份后请妥善处理。")
    except (OSError,sqlite3.Error,ValueError):
        QMessageBox.critical(None,"LifeTrace","无法打开本地数据，请核对 Windows 账户、磁盘空间和文件权限。请勿覆盖原加密文件。")
        return 1

    def handle_error(kind,exc,tb):
        window.fail(exc)
        if not isinstance(exc,(sqlite3.Error,OSError,ValueError)):
            sys.__excepthook__(kind,exc,tb)

    sys.excepthook = handle_error
    window.show()
    return app.exec()


if __name__=="__main__":
    sys.exit(main())
