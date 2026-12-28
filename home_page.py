"""Daily dashboard. The hub owns the shared, isolated example database."""
from collections import Counter
from datetime import datetime, timedelta
from html import escape
import json

from PySide6.QtCore import QDate, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from chart_theme import color as ink, accent, night
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QFrame, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

import hub
import memory
import quality
import capture_health


LANES = {
    "windows": "#138876", "phone": "#537cdc", "health": "#9364c4",
    "audio": "#c65b80", "bill": "#da8335",
}

STYLE = """
QFrame#panel {background:white; border:1px solid #e0e8f0; border-radius:13px}
QFrame#panel QLabel {background:transparent}
QLabel#heading {font-size:16px; font-weight:700}
QLabel#welcomeTitle {font-size:22px; font-weight:700; color:#175954}
QFrame#welcome {background:#e5f4ef; border:1px solid #c2ded6; border-radius:12px}
QLabel#note {font-size:13px; color:#536c82}
QLabel#amount {font-size:20px; font-weight:700}
QFrame#device {background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
              stop:0 #184759, stop:1 #106e65); border-radius:13px}
QFrame#device QLabel {background:transparent; color:white}
QFrame#device QLabel#note {color:#c7e6e5}
QFrame#device QPushButton#link:disabled {background:#356c72; color:#d5e5e6}
QPushButton, QDateEdit {padding:5px 10px}
QPushButton#link {padding:3px 8px; background:#e7f5f2; color:#126e62; border:none}
QPushButton#link:hover {background:#d1ede6}
QPushButton#link:disabled {color:#6d8390; background:#edf2f6}
QComboBox {padding:3px 5px; font-size:13px}
QComboBox QAbstractItemView {background:white; selection-background-color:#d4efeb;
                             selection-color:#125b52}
"""


def label(text="", name="note"):
    item = QLabel(text)
    item.setTextFormat(Qt.PlainText)
    item.setObjectName(name)
    return item


def action(text, callback, name="link"):
    item = QPushButton(text)
    item.setObjectName(name)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(lambda: callback())
    return item


def line(*items):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return layout


def panel(parent, weight, name="panel"):
    card = QFrame()
    card.setObjectName(name)
    parent.addWidget(card, weight)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(15, 10, 15, 10)
    layout.setSpacing(5)
    return layout


def interval(row):
    """Position in local minutes on the archive day, clipping overnight sleep."""
    event = row["event"]
    start, end = hub.instant(event["start"]), hub.instant(event["end"])
    day = datetime.fromisoformat(row["day"])
    def minute(stamp):
        return min(1440, max(0, (stamp.replace(tzinfo=None) - day).total_seconds() / 60))
    return minute(start), minute(end)


class Timeline(QWidget):
    activated = Signal(str)
    hovered = Signal(str)

    def __init__(self):
        super().__init__()
        self.lanes = []
        self.active = -1
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("当日时间轴，上下键选择来源，回车查看当天记录")
        self.setMinimumHeight(128)
        self.setStyleSheet("background:white; font-size:13px")

    def display(self, rows):
        self.lanes.clear()
        for kind in LANES:
            group = [r for r in rows if r["kind"] == kind]
            if not group:
                value = "—"
            elif kind in ("windows", "phone"):
                value = memory.fmt(memory.span(group))
            elif kind == "audio":
                value = memory.fmt(sum(r["event"]["data"]["duration_ms"] for r in group) // 1000)
            else:
                value = f"{len(group):,} 条"
            self.lanes.append((kind, value, [interval(r) for r in group]))
        self.setAccessibleDescription("，".join(hub.NAMES[k] + v for k, v, _ in self.lanes))
        self.update()

    def mouseMoveEvent(self, event):
        index = int(event.position().y() // ((self.height() - 22) / len(LANES)))
        self.active = index if 0 <= index < len(LANES) else -1
        self.setCursor(Qt.PointingHandCursor if self.active >= 0 else Qt.ArrowCursor)
        hint = ""
        if self.active >= 0:
            kind, _, spans = self.lanes[self.active]
            hint = f"{hub.NAMES[kind]}  ·  {len(spans)} 条    点击查看当天记录"
            scale = (self.width() - 164) / 1440
            if scale > 0:
                x = event.position().x() - 68
                for a, b in spans:
                    if a * scale - 2 <= x <= max(b * scale, a * scale + 5):
                        start = f"{int(a // 60):02}:{int(a % 60):02}"
                        end = f"{int(b // 60):02}:{int(b % 60):02}"
                        hint = hub.NAMES[kind] + "   " + (start if start == end else start + " – " + end)
                        hint += "    点击查看同类记录"
                        break
        self.hovered.emit(hint)
        self.update()

    def leaveEvent(self, event):
        self.active = -1
        self.hovered.emit("")
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.mouseMoveEvent(event)
            if self.active >= 0:
                self.activated.emit(self.lanes[self.active][0])

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.active = (self.active + (1 if event.key() == Qt.Key_Down else -1)) % len(LANES)
            self.update()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.active >= 0:
            self.activated.emit(self.lanes[self.active][0])
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        left, right = 68, self.width() - 96
        bottom = self.height() - 22
        step = bottom / len(LANES)
        scale = (right - left) / 1440
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(), ink(self,"surface"))
            for i, (kind, value, spans) in enumerate(self.lanes):
                y = (i + .5) * step
                color = accent(self,LANES[kind])
                if i == self.active:
                    p.fillRect(QRectF(0, i * step, self.width(), step), ink(self,"selected"))
                p.setPen(Qt.NoPen)
                p.setBrush(color)
                p.drawEllipse(QRectF(5, y - 4, 8, 8))
                p.setPen(ink(self,"text"))
                p.drawText(QRectF(20, y - 10, 40, 20), Qt.AlignVCenter, hub.NAMES[kind])
                p.drawText(QRectF(right + 4, y - 10, 86, 20), Qt.AlignRight | Qt.AlignVCenter, value)
                p.setPen(Qt.NoPen)
                p.setBrush(ink(self,"track"))
                p.drawRoundedRect(QRectF(left, y - 5, right - left, 10), 5, 5)
                p.setBrush(color)
                for a, b in spans:
                    width = max(5, (b - a) * scale)
                    x = min(right - width, left + a * scale)
                    p.drawRoundedRect(QRectF(x, y - 6, width, 12), 2.5, 2.5)
            for hour in range(0, 25, 3):
                x = left + hour * 60 * scale
                p.setPen(ink(self,"muted"))
                p.drawText(QRectF(x - 25, bottom + 1, 50, 20), Qt.AlignCenter, f"{hour:02}:00")


class WeekChart(QWidget):
    activated = Signal(str)
    hovered = Signal(int)

    def __init__(self, color):
        super().__init__()
        self.color = QColor(color)
        self.points = []
        self.index = 6
        self.setMinimumHeight(65)
        self.setStyleSheet("background:white; font-size:12px")
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("七日趋势，左右键选择日期，回车查看记录")

    def choose(self, index):
        self.index = index
        self.hovered.emit(index)
        self.update()

    def mouseMoveEvent(self, event):
        self.choose(max(0, min(6, int(event.position().x() * 7 / self.width()))))
        self.setCursor(Qt.PointingHandCursor if self.points[self.index][2] else Qt.ArrowCursor)

    def leaveEvent(self, event):
        self.choose(6)

    def open(self):
        day, _, rows = self.points[self.index]
        if rows:
            self.activated.emit(day)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.mouseMoveEvent(event)
            self.open()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Left, Qt.Key_Right):
            self.choose((self.index + (1 if event.key() == Qt.Key_Right else -1)) % 7)
        elif event.key() in (Qt.Key_Enter, Qt.Key_Return):
            self.open()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        step, base = self.width() / 7, self.height() - 23
        peak = max((v or 0 for _, v, _ in self.points), default=0) or 1
        width = min(32, step * .54)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(), ink(self,"surface"))
            for i, (day, value, _) in enumerate(self.points):
                mid = step * (i + .5)
                color = accent(self,self.color)
                if i != self.index and not night(self):
                    color.setAlpha(125)
                p.setPen(Qt.NoPen)
                p.setBrush(ink(self,"track"))
                p.drawRoundedRect(QRectF(mid - width / 2, 3, width, base - 3), 4, 4)
                if value is not None:
                    h = max(3, (base - 3) * value / peak)
                    p.setBrush(color)
                    p.drawRoundedRect(QRectF(mid - width / 2, base - h, width, h), 3, 3)
                if i == self.index and night(self):
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(ink(self,"focus"),1.5))
                    p.drawRoundedRect(QRectF(mid-width/2-1,2,width+2,base-1),4,4)
                p.setPen(accent(self,self.color,"surface") if i == self.index else ink(self,"muted"))
                p.drawText(QRectF(mid - step / 2, base + 3, step, 20), Qt.AlignCenter, day[-2:] + "日")


class Trend:
    def __init__(self, layout, health, open_day):
        self.health = health
        self.selector = QComboBox()
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.selector.setMinimumContentsLength(4)
        self.selector.setAccessibleName("健康指标及来源" if health else "账单类型")
        self.selector.currentIndexChanged.connect(self.draw)
        self.amount = label("", "amount")
        self.amount.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.day = label()
        self.chart = WeekChart(LANES["health" if health else "bill"])
        self.chart.hovered.connect(self.read)
        self.chart.activated.connect(lambda day: open_day(day, self.selector.currentData()))
        layout.addLayout(line(label("健康 · 7 天" if health else "消费 · 7 天", "heading"), self.selector))
        values = line(self.amount, self.day)
        values.setStretch(0, 1)
        layout.addLayout(values)
        layout.addWidget(self.chart, 1)

    def display(self, rows, first, last):
        self.rows, self.first, self.last = rows, first, last
        current = self.selector.currentData()
        if self.health:
            options = [(k, name) for k, name in quality.series(rows) if isinstance(k, tuple)]
            options.sort(key=lambda item: list(hub.METRICS).index(item[0][-1]))
            by_device = Counter((key[-1], key[2]) for key, _ in options)
        else:
            options = list(hub.DIRECTIONS.items())
        with QSignalBlocker(self.selector):
            self.selector.clear()
            for key, name in options:
                short = name
                if self.health:
                    _, source, device, origin, metric = key
                    short = name.split(" · ", 1)[0] + " · " + device
                    if by_device[metric, device] > 1:
                        short += " · " + origin + " · " + source
                self.selector.addItem(short, key)
                self.selector.setItemData(self.selector.count() - 1, "<p>" + escape(name) + "</p>", Qt.ToolTipRole)
                if key == current:
                    self.selector.setCurrentIndex(self.selector.count() - 1)
            if not options:
                self.selector.addItem("暂无指标")
            self.selector.setEnabled(bool(options))
        self.draw()

    def draw(self):
        key = self.selector.currentData()
        self.selector.setToolTip(self.selector.currentData(Qt.ToolTipRole) or "")
        self.chart.points = quality.trend(self.rows if key else [], self.first, self.last, key)
        self.chart.choose(6)

    def read(self, index):
        day, value, _ = self.chart.points[index]
        if value is None:
            text = "暂无记录"
        elif self.health:
            text = hub.value_text(value, hub.METRICS[self.selector.currentData()[-1]][1])
        else:
            text = f"¥{value:,.2f}"
        self.amount.setText(text)
        self.amount.setToolTip(text)
        self.day.setText(day[5:].replace("-", "/"))


class HomePage(QWidget):
    def __init__(self, window, *, open_example=None):
        super().__init__()
        self.w = window
        self.setStyleSheet(STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 9, 4, 2)
        layout.setSpacing(10)
        self.date = QDateEdit(QDate.currentDate())
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setMaximumDate(QDate.currentDate())
        self.date.setAccessibleName("首页日期")
        self.date.dateChanged.connect(self.reload)
        self.mode = QCheckBox("示例模式")
        self.mode.setToolTip("与数据中心共用七天模拟记录，示例不会写入个人库")
        self.mode.toggled.connect(self.switch)
        self.w.hub.mode.toggled.connect(self.reload)
        self.context = label()
        self.memory = action("AI 记忆  →", lambda: self.w.tabs.setCurrentWidget(self.w.memory_page), "primary")
        layout.addLayout(line(self.date, action("今天", lambda: self.date.setDate(QDate.currentDate()), ""),
                              self.context, None, self.mode, action("刷新", self.reload, ""), self.memory))

        self.capture=label()
        self.capture.setWordWrap(True)
        self.capture.setStyleSheet("color:#155f55; font-size:13px")
        self.inspect=action("检查空白与趋势  →",lambda:self.w.show_health(self.date.date().toPython()))
        status_row = line(self.capture, self.inspect)
        status_row.setStretch(0, 1)
        layout.addLayout(status_row)
        top = panel(layout, 5)
        self.info = label()
        self.all = action("查看当天记录  →", self.records)
        top.addLayout(line(label("活动时间轴", "heading"), self.info, None, self.all))
        self.timeline = Timeline()
        self.timeline.hovered.connect(lambda hint: self.info.setText("   " + hint if hint else self.summary))
        self.timeline.setToolTip("点击任一行查看该类记录。按事件当地时间绘制，睡眠归入醒来日，跨日区间仅显示当天部分。")
        self.timeline.activated.connect(lambda kind: self.records(key=kind))
        top.addWidget(self.timeline, 1)
        self.empty = QWidget()
        self.empty.setObjectName("empty")
        self.empty.setStyleSheet("QWidget#empty {background:white}")
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.addStretch()
        empty_layout.addLayout(line(None, label("这一天还没有活动记录", "heading"), None))
        empty_layout.addLayout(line(None, label("可在数据中心导入本地文件，或用示例体验完整的一天。"), None))
        self.try_demo = action("查看示例", self.example, "primary")
        empty_layout.addLayout(line(None, self.try_demo, None))
        empty_layout.addStretch()
        top.addWidget(self.empty, 1)
        self.welcome = QFrame()
        self.welcome.setObjectName("welcome")
        welcome = QVBoxLayout(self.welcome)
        welcome.setContentsMargins(16, 10, 16, 10)
        welcome.setSpacing(10)
        welcome.addStretch()
        welcome.addWidget(label("欢迎使用 LifeTrace", "welcomeTitle"))
        introduction = label("从一场模拟评审开始，沿时间线核对电脑、手机和录音记录。示例在内存中运行，无需采集、连接设备或联网。")
        introduction.setWordWrap(True)
        welcome.addWidget(introduction)
        self.offline_example = None
        if open_example is not None:
            self.offline_example = action("体验离线示例", open_example, "primary")
            privacy = action("采集与隐私", lambda: self.w.navigation.go("privacy"), "")
            welcome.addLayout(line(self.offline_example, privacy, None))
        welcome.addStretch()
        top.addWidget(self.welcome, 1)
        lower = QHBoxLayout()
        lower.setSpacing(10)
        layout.addLayout(lower, 4)
        self.health = Trend(panel(lower, 4), True, self.records)
        self.bills = Trend(panel(lower, 4), False, self.records)
        device = panel(lower, 3, "device")
        self.receiver = label()
        self.paired = label("", "amount")
        self.last = label()
        self.manage = action("管理设备  →", lambda: self.w.tabs.setCurrentWidget(self.w.sync_page))
        device.addLayout(line(label("设备同步", "heading"), None, self.receiver))
        device.addStretch()
        device.addWidget(self.paired)
        device.addWidget(self.last)
        device.addStretch()
        device.addWidget(self.manage)
        self.reload()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(10000)

    def example(self):
        self.date.setDate(QDate.currentDate())
        self.mode.setChecked(True)

    def switch(self, checked):
        if not self.w.hub.busy():
            with QSignalBlocker(self.date):
                self.date.setDate(QDate.currentDate())
            self.w.hub.mode.setChecked(checked)
        else:
            self.reload()

    def tick(self):
        if not self.isVisible():
            return
        new_day = self.date.maximumDate() != QDate.currentDate()
        import_changed = self.w.hub.busy() == self.mode.isEnabled()
        changed = not self.mode.isChecked() and self.version != self.w.store.db.total_changes
        if new_day or import_changed or changed:
            self.reload()
        elif not self.mode.isChecked():
            self.devices(False)
            self.update_capture()

    def update_capture(self):
        live=not self.mode.isChecked() and hasattr(self.w,"session")
        self.capture.setVisible(live)
        self.inspect.setVisible(live)
        if not live:
            return
        day=self.date.date().toPython()
        stats=capture_health.daily(self.w.store.db,day)
        last=capture_health.clock(stats.last) if stats.last else "—"
        scope=capture_health.SCOPE[self.w.tracker.mode]
        session=self.w.session
        reason=("上次中断，请手动开始" if session.interrupted else
                session.changes[-1][1] if session.changes else "已暂停")
        self.capture.setText(f"当前  {scope} · {reason}     当日前台覆盖  {stats.coverage}    最后记录  {last}    空白  {len(stats.gaps)} 段")

    def reload(self):
        demo = self.w.hub.demo
        busy = self.w.hub.busy()
        today = QDate.currentDate()
        with QSignalBlocker(self.mode), QSignalBlocker(self.date):
            follow = self.date.date() == self.date.maximumDate()
            self.date.setMaximumDate(today)
            if follow or bool(demo) != self.mode.isChecked():
                self.date.setDate(today)
            self.mode.setChecked(bool(demo))
            self.mode.setEnabled(not busy)
        self.memory.setEnabled(not demo and getattr(self.w, "memory_page", None) is not None)
        self.try_demo.setEnabled(not busy)
        self.context.setText("模拟数据  ·  与个人库隔离" if demo else "正在导入…" if busy else "本地记录")
        db = (demo or self.w.store).db
        self.version = db.total_changes
        last = self.date.date().toPython()
        first = last - timedelta(days=6)
        day = last.isoformat()
        rows = hub.timeline(db, day, day)
        self.timeline.display(rows)
        first_run = (not rows and not demo and not busy and last == today.toPython()
                     and self.offline_example is not None and not self.w.store.get("started_once", False))
        self.welcome.setVisible(first_run)
        self.empty.setVisible(not rows and not first_run)
        self.timeline.setVisible(bool(rows))
        self.all.setText("查看当天记录  →" if rows else "进入数据中心  →")
        use = [r for r in rows if r["kind"] in ("windows", "phone")]
        total = memory.fmt(memory.span(use))
        self.summary = f"   {len(rows):,} 条记录    ·    电脑与手机去重  {total}" if rows else ""
        self.info.setText(self.summary)
        # Skip older transcripts and foreground intervals when computing the seven-day charts.
        week = [dict(day=d, kind=k, event=json.loads(payload)) for d, k, payload in db.execute(
            "SELECT day,kind,payload FROM hub_events WHERE day BETWEEN ? AND ? AND kind IN ('health','bill')",
            (first.isoformat(), day))]
        self.health.display([r for r in week if r["kind"] == "health"], first, last)
        self.bills.display([r for r in week if r["kind"] == "bill"], first, last)
        self.devices(demo)
        self.update_capture()

    def devices(self, demo):
        self.manage.setEnabled(not demo)
        if demo:
            self.receiver.setText("示例")
            self.paired.setText("2 台模拟设备")
            self.last.setText("手机  ·  手表")
            return
        page = self.w.sync_page
        devices = page.core.devices.values()
        reports = [datetime.fromisoformat(d["last"]).astimezone() for d in devices if d["last"]]
        self.receiver.setText("接收中" if page.listener else "接收关闭")
        self.paired.setText(f"已配对 {len(devices)} 台")
        self.last.setText(max(reports).strftime("最近上报  %m-%d %H:%M") if reports else
                          "等待首次上报" if devices else "可连接手机或手表")

    def records(self, day=None, key=None):
        """Set the hub date and filters first, then locate in its freshly loaded rows."""
        page = self.w.hub
        selected = QDate.fromString(day, "yyyy-MM-dd") if day else self.date.date()
        kind = "health" if isinstance(key, tuple) else "bill" if key in hub.DIRECTIONS else key
        with (QSignalBlocker(page.start_day), QSignalBlocker(page.end_day), QSignalBlocker(page.kind),
              QSignalBlocker(page.search), QSignalBlocker(page.views)):
            page.start_day.setDate(selected)
            page.end_day.setDate(selected)
            page.kind.setCurrentIndex(page.kind.findData(kind or ""))
            page.views.setCurrentIndex(0)
            page.search.clear()
        self.w.tabs.setCurrentWidget(page)
        if isinstance(key, tuple):
            matches = [r for r in page.rows if quality.source(r) == key]
            page.locate(matches, quality.title(key))
        elif key in hub.DIRECTIONS:
            matches = [r for r in page.rows if r["event"]["data"].get("direction") == key]
            page.locate(matches, hub.DIRECTIONS[key])
