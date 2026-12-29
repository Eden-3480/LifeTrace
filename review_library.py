"""Read-only local browser for saved review notes and their evidence."""

import sqlite3

from PySide6.QtCore import QDate, QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (
    QDateEdit, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

import cross_review
import review_sources


class ReviewLibrary(QWidget):
    def __init__(self, db, allowed):
        super().__init__()
        self.db = db
        self.allowed = allowed
        self.result = None
        self.version = None
        self.page = 0

        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        self.first = self._date(QDate.currentDate().addDays(-29))
        self.last = self._date(QDate.currentDate())
        self.query = QLineEdit()
        self.query.setMaxLength(100)
        self.query.setClearButtonEnabled(True)
        self.query.setPlaceholderText("回顾标题或正文")
        self.search_button = QPushButton("查找已存回顾")
        for widget in (self.first, self.last, self.query, self.search_button):
            filters.addWidget(widget)
        layout.addLayout(filters)
        pages = QHBoxLayout()
        self.prev = QPushButton("已存上一页")
        self.next = QPushButton("已存下一页")
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.PlainText)
        pages.addWidget(self.prev)
        pages.addWidget(self.next)
        pages.addWidget(self.notice, 1)
        layout.addLayout(pages)

        split = QSplitter()
        lists = QSplitter(Qt.Vertical)
        self.notes = QListWidget()
        self.notes.setAccessibleName("已存回顾")
        self.notes.setMinimumHeight(54)
        self.references = QListWidget()
        self.references.setAccessibleName("已存回顾中的参照与依据")
        self.references.setMinimumHeight(54)
        lists.addWidget(self.notes)
        lists.addWidget(self.references)
        split.addWidget(lists)
        self.readers = QTabWidget()
        self.note = QPlainTextEdit()
        self.original = QPlainTextEdit()
        self.note.setReadOnly(True)
        self.original.setReadOnly(True)
        self.readers.addTab(self.note, "笔记正文")
        self.readers.addTab(self.original, "来源原文")
        split.addWidget(self.readers)
        split.setSizes([190, 230])
        layout.addWidget(split, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.validate)
        self.search_button.clicked.connect(lambda: self.search())
        self.query.returnPressed.connect(self.search)
        self.query.textChanged.connect(self.clear)
        self.first.dateChanged.connect(self.clear)
        self.last.dateChanged.connect(self.clear)
        self.prev.clicked.connect(lambda: self.search(self.page - 1))
        self.next.clicked.connect(lambda: self.search(self.page + 1))
        self.notes.currentRowChanged.connect(self.show_note)
        self.references.currentRowChanged.connect(self.show_source)
        self.lock()

    @staticmethod
    def _date(day):
        control = QDateEdit(day)
        control.setCalendarPopup(True)
        control.setDisplayFormat("yyyy-MM-dd")
        control.setMaximumDate(QDate.currentDate())
        return control

    def clear(self, *_):
        with QSignalBlocker(self.notes), QSignalBlocker(self.references):
            self.notes.clear()
            self.references.clear()
        self.note.clear()
        self.original.clear()
        self.result = self.version = None
        self.page = 0
        self.prev.setEnabled(False)
        self.next.setEnabled(False)
        self.notice.setText("选择日期范围后查找。原始记录失效不会删除已经保存的笔记。")

    def lock(self):
        self.timer.stop()
        self.query.clear()
        self.clear()

    def showEvent(self, event):
        super().showEvent(event)
        today = QDate.currentDate()
        self.first.setMaximumDate(today)
        self.last.setMaximumDate(today)
        if self.allowed():
            self.validate()
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def search(self, page=0):
        self.clear()
        if not self.allowed():
            self.notice.setText("示例中不显示个人回顾。")
            return
        try:
            entries = review_sources.search(
                self.db(), self.first.date().toPython().isoformat(),
                self.last.date().toPython().isoformat(), self.query.text(), page=page
            )
        except (ValueError, sqlite3.Error) as err:
            self.notice.setText(str(err) if isinstance(err, ValueError) else "无法查找已存回顾。")
            return
        if self.isVisible():
            self.timer.start()
        self.page = page
        self.prev.setEnabled(page > 0)
        self.next.setEnabled(len(entries) > review_sources.PAGE_SIZE)
        self.notice.setText(f"第 {page + 1} 页 · 选择一份回顾核对来源。" if entries else "没有匹配的已存回顾。")
        for entry in entries[: review_sources.PAGE_SIZE]:
            item = QListWidgetItem(f"{entry.day} {entry.stamp[:5]}  {entry.title}")
            item.setData(Qt.UserRole, entry.uid)
            self.notes.addItem(item)
        if entries:
            self.notes.setCurrentRow(0)

    def show_note(self, _row):
        self.result = None
        self._read_note()

    def _read_note(self):
        item = self.notes.currentItem()
        with QSignalBlocker(self.references):
            self.references.clear()
        self.note.clear()
        self.original.clear()
        if item is None or not self.allowed():
            return
        self.readers.setCurrentIndex(0)
        try:
            db = self.db()
            self.result = review_sources.load(db, item.data(Qt.UserRole))
            self.version = db.total_changes
        except (ValueError, sqlite3.Error):
            self.notice.setText("无法读取已存回顾。")
            return
        if self.result is None:
            self.notice.setText("这份回顾已删除。")
            return
        self.note.setPlainText(self.result.body)
        if self.result.reference_status:
            self.notice.setText(self.result.reference_status)
        else:
            self.notice.setText("选择一条引用，按保存时的来源与版本核对。")
        for i, ref in enumerate(self.result.references):
            label = "参照" if not i else f"依据 {i}"
            self.references.addItem(f"{label} · {cross_review.LABELS[ref.kind]}")

    def show_source(self, row, *, activate=True):
        if not self.allowed() or self.result is None or not 0 <= row < len(self.result.references):
            self.original.clear()
            return
        resolved = review_sources.resolve(self.db(), self.result.references[row])
        item = resolved.item
        value = resolved.status
        if item is not None:
            value += f" · {item.title}\n\n{item.when(item.start.tzinfo)}\n\n{resolved.body}"
        if value != self.original.toPlainText():
            self.original.setPlainText(value)
        if activate:
            self.readers.setCurrentIndex(1)

    def validate(self):
        if not self.allowed():
            self.lock()
            return
        if self.result is None or self.version == self.db().total_changes:
            return
        try:
            db = self.db()
            row = self.references.currentRow()
            current = review_sources.load(db, self.result.note.uid)
            if current != self.result:
                self.result = None
                self._read_note()
                return
            self.version = db.total_changes
            self.show_source(row, activate=False)
        except (ValueError, sqlite3.Error):
            self.clear()
            self.notice.setText("原记录无法重新核对。")
