"""Content search widget. Only an explicit search reads the selected sources."""
from datetime import date, timedelta
import sqlite3

from PySide6.QtCore import QDate, Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QCheckBox, QDateEdit,
    QLineEdit, QPushButton, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QSplitter)

import content_search as engine


def label(value):
    result = QLabel(value)
    result.setTextFormat(Qt.PlainText)
    result.setWordWrap(True)
    return result


class ContentSearch(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.setStyleSheet("""
            QLineEdit {background:white;border:1px solid #d4dfeb;border-radius:7px;padding:7px}
            QListWidget,QPlainTextEdit {background:white;border:1px solid #d4dfeb;border-radius:7px}
            QListWidget::item {padding:6px;border-bottom:1px solid #e3eaf2}
            QListWidget::item:selected {background:#d5f4ed;color:#19324a}
            QPlainTextEdit {padding:8px}
        """)
        self.origin = self._origin()
        self.example = None
        self.hits = []
        self.version = None
        layout = QVBoxLayout(self)
        query = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setAccessibleName("跨来源内容搜索关键词")
        self.query.setPlaceholderText("输入字面关键词，例如 星桥 或 code.exe")
        self.query.setMaxLength(engine.MAX_QUERY)
        self.query.setClearButtonEnabled(True)
        self.go = QPushButton("查找内容")
        self.go.setObjectName("primary")
        query.addWidget(self.query, 1)
        query.addWidget(self.go)
        layout.addLayout(query)
        dates = QHBoxLayout()
        self.first, self.last = QDateEdit(), QDateEdit()
        for name, field in (("起始日期", self.first), ("结束日期", self.last)):
            field.setAccessibleName(name)
            field.setDisplayFormat("yyyy-MM-dd")
            field.setCalendarPopup(True)
            field.setMinimumDate(QDate(1971,1,1))
            dates.addWidget(label(name))
            dates.addWidget(field)
        dates.addStretch()
        self.demo = QCheckBox("示例")
        dates.addWidget(self.demo)
        layout.addLayout(dates)
        sources = QHBoxLayout()
        self.sources = {}
        for kind, title in engine.LABELS.items():
            box = QCheckBox(title)
            box.setAccessibleName("查找" + title)
            box.setChecked(kind in engine.DEFAULT)
            self.sources[kind] = box
            box.toggled.connect(self.clear)
            sources.addWidget(box)
        sources.addStretch()
        layout.addLayout(sources)
        self.notice = label("")
        self.notice.setObjectName("hint")
        layout.addWidget(self.notice)
        split = QSplitter(Qt.Horizontal)
        self.results = QListWidget()
        self.results.setWordWrap(True)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setAccessibleName("搜索结果；选择记录核对原文")
        split.addWidget(self.results)
        self.original = QPlainTextEdit()
        self.original.setAccessibleName("已核对原始记录")
        self.original.setReadOnly(True)
        split.addWidget(self.original)
        split.setSizes([330, 440])
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        actions = QHBoxLayout()
        self.reset = QPushButton("清空")
        self.open = QPushButton("在原页面定位")
        actions.addWidget(self.reset)
        actions.addStretch()
        actions.addWidget(self.open)
        layout.addLayout(actions)
        self.query.textChanged.connect(self.clear)
        self.query.returnPressed.connect(self.search)
        self.first.dateChanged.connect(self.clear)
        self.last.dateChanged.connect(self.clear)
        self.demo.toggled.connect(self.demo_changed)
        self.go.clicked.connect(self.search)
        self.results.currentRowChanged.connect(self.read)
        self.results.itemActivated.connect(lambda *_:self.open_record())
        self.open.clicked.connect(self.open_record)
        self.reset.clicked.connect(self.lock)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.reload)
        self._reset_dates()
        self.clear()

    def _origin(self):
        return self.host.store, self.host.store.db

    def _reset_dates(self):
        today = QDate.currentDate()
        with QSignalBlocker(self.first), QSignalBlocker(self.last):
            self.first.setMaximumDate(today)
            self.last.setMaximumDate(today)
            self.first.setDate(today.addDays(-6))
            self.last.setDate(today)

    def db(self):
        return (self.example or self.host.store).db

    def showEvent(self, event):
        super().showEvent(event)
        self.reload()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def clear(self, *_):
        self.hits.clear()
        self.version = None
        with QSignalBlocker(self.results):
            self.results.clear()
        self.original.clear()
        self.open.setEnabled(False)
        self.notice.setText("仅点击查找时读取勾选的来源。默认只查本机电脑；不联网、不调用模型。")

    def _close_example(self):
        if self.example:
            self.example.db.close()
            self.example = None

    def lock(self):
        self._close_example()
        with QSignalBlocker(self.demo), QSignalBlocker(self.query):
            self.demo.setChecked(False)
            self.query.clear()
        for kind, box in self.sources.items():
            with QSignalBlocker(box):
                box.setChecked(kind in engine.DEFAULT)
        self.origin = self._origin()
        self._reset_dates()
        self.clear()

    def demo_changed(self, enabled):
        self.lock()
        if enabled:
            with QSignalBlocker(self.demo):
                self.demo.setChecked(True)
            self.example = engine.demo(date.today())
            self.notice.setText("仅示例库。查找 code.exe 或课程，勾选对应来源；不打开个人记录。")

    def reload(self):
        if self.origin != self._origin():
            self.lock()
            return
        if self.version is not None and self.version != self.db().total_changes:
            try:
                if any(hit.read(self.db()) is None for hit in self.hits):
                    self.stale()
                else:
                    self.version = self.db().total_changes
            except (sqlite3.Error, ValueError, KeyError, OSError, OverflowError):
                self.stale()

    def stale(self):
        self.clear()
        self.notice.setText("部分原记录已变化、删除或无法读取。已清空结果，请重新查找。")

    def search(self):
        if self.origin != self._origin():
            self.lock()
            return
        self.clear()
        try:
            total, hits = engine.search(self.db(), self.first.date().toPython(), self.last.date().toPython(),
                                        {k for k,b in self.sources.items() if b.isChecked()}, self.query.text())
        except ValueError as exc:
            self.notice.setText(str(exc))
            return
        except (sqlite3.Error, KeyError, OSError, OverflowError):
            self.notice.setText("记录无法读取，请核对日期和来源后重试。")
            return
        self.hits = hits
        self.version = self.db().total_changes
        with QSignalBlocker(self.results):
            for hit in hits:
                self.results.addItem(QListWidgetItem(f"{engine.LABELS[hit.kind]} · {hit.day} {hit.stamp}\n"
                                                     + hit.title + ("\n" + hit.snippet if hit.snippet else "")))
        prefix = "示例库 · " if self.example else ""
        limit = f"；仅列最新 {len(hits)} 条，请缩小范围浏览其他匹配" if total > len(hits) else ""
        self.notice.setText(f"{prefix}共 {total} 条匹配{limit}。双击或按钮定位原页面。")
        self.results.setCurrentRow(0)

    def current(self):
        self.reload()
        index = self.results.currentRow()
        if not 0 <= index < len(self.hits):
            return None
        try:
            record = self.hits[index].read(self.db())
        except (sqlite3.Error, ValueError, KeyError, OSError, OverflowError):
            record = None
        if record is None:
            self.stale()
        return record

    def read(self, *_):
        self.original.clear()
        self.open.setEnabled(False)
        record = self.current()
        if record is not None:
            self.original.setPlainText(record.detail())
            self.open.setEnabled(not self.example)

    def open_record(self):
        record = self.current()
        if record is None or self.example:
            return
        # The host locates the exact stable key; no same-title fallback.
        if not self.host.open_content_record(record):
            self.notice.setText("无法定位原页面；请保留当前编辑或重新查找。")
