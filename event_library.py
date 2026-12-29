"""Explicit local retrieval of saved event notes and their evidence."""
import sqlite3
from PySide6.QtCore import QDate, Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import (
    QDateEdit, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QVBoxLayout,
)
import event_memory
import event_sources as sources


class EventLibrary(QDialog):
    def __init__(self, db, allowed, parent=None, *, source_allowed=lambda kind: True, host=None):
        super().__init__(parent)
        self.db, self.allowed = db, allowed
        self.source_allowed = source_allowed
        self.host = host
        self.setWindowTitle("已存事件 · 核验本机来源")
        self.resize(840, 560)
        self.result = self.version = self.entries = None
        self.page = self.source_page = 0
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        self.first = self._date(QDate.currentDate().addDays(-29))
        self.last = self._date(QDate.currentDate())
        self.query = QLineEdit()
        self.query.setMaxLength(100)
        self.query.setPlaceholderText("按标题或正文搜索")
        self.search_button = QPushButton("查找已存事件")
        self.search_button.setObjectName("primary")
        for w in (self.first, self.last, self.query, self.search_button):
            filters.addWidget(w)
        layout.addLayout(filters)
        pager = QHBoxLayout()
        self.prev = QPushButton("事件上一页")
        self.next = QPushButton("事件下一页")
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.PlainText)
        pager.addWidget(self.prev)
        pager.addWidget(self.next)
        pager.addWidget(self.notice, 1)
        layout.addLayout(pager)
        split = QSplitter()
        lists = QSplitter(Qt.Vertical)
        self.notes = QListWidget()
        self.notes.setAccessibleName("已存事件或日周总览")
        self.refs = QListWidget()
        self.refs.setAccessibleName("对应原件；按草稿分组和依据编号排列")
        lists.addWidget(self.notes)
        lists.addWidget(self.refs)
        split.addWidget(lists)
        self.readers = QTabWidget()
        self.note = QPlainTextEdit()
        self.note.setReadOnly(True)
        self.original = QPlainTextEdit()
        self.original.setReadOnly(True)
        self.readers.addTab(self.note, "快照笔记")
        self.readers.addTab(self.original, "来源原文")
        split.addWidget(self.readers)
        split.setSizes([300, 530])
        layout.addWidget(split, 1)
        ref_pages = QHBoxLayout()
        self.ref_prev = QPushButton("引用上一页")
        self.ref_next = QPushButton("引用下一页")
        self.ref_notice = QLabel()
        ref_pages.addWidget(self.ref_prev)
        ref_pages.addWidget(self.ref_next)
        ref_pages.addWidget(self.ref_notice, 1)
        self.segment_button = QPushButton("核对录音片段")
        self.segment_button.clicked.connect(self.open_segments)
        ref_pages.addWidget(self.segment_button)
        close = QPushButton("关闭")
        ref_pages.addWidget(close)
        layout.addLayout(ref_pages)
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
        self.ref_prev.clicked.connect(lambda: self.show_refs(self.source_page - 1))
        self.ref_next.clicked.connect(lambda: self.show_refs(self.source_page + 1))
        self.notes.currentRowChanged.connect(self.read_note)
        self.refs.currentRowChanged.connect(self.read_ref)
        close.clicked.connect(self.reject)
        self.finished.connect(self.closed)
        self.clear()

    @staticmethod
    def _date(day):
        control = QDateEdit(day)
        control.setCalendarPopup(True)
        control.setDisplayFormat("yyyy-MM-dd")
        control.setMaximumDate(QDate.currentDate())
        return control

    def clear(self, *_):
        if self.host is not None:
            from segment_page import close_scoped
            close_scoped(self.host)
        self.segment_button.setEnabled(False)
        self.result = self.version = self.entries = None
        self.page = self.source_page = 0
        with QSignalBlocker(self.notes), QSignalBlocker(self.refs):
            self.notes.clear()
            self.refs.clear()
        self.note.clear()
        self.original.clear()
        for w in (self.prev, self.next, self.ref_prev, self.ref_next):
            w.setEnabled(False)
        self.ref_notice.clear()
        self.notice.setText("手动选择日期并查找。归档恢复的快照可不含本机引用。")

    def closed(self, *_):
        self.timer.stop()
        self.query.clear()
        self.clear()

    def lock(self):
        self.closed()
        self.reject()

    def showEvent(self, event):
        super().showEvent(event)
        today = QDate.currentDate()
        self.first.setMaximumDate(today)
        self.last.setMaximumDate(today)
        if self.allowed():
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def allowed_sources(self):
        return {kind for kind in event_memory.SOURCES if self.source_allowed(kind)}

    def listing(self, page):
        return sources.search(self.db(), self.first.date().toPython().isoformat(),
                              self.last.date().toPython().isoformat(), self.query.text(), page,
                              allowed_sources=self.allowed_sources())

    def search(self, page=0, *, preserve=None):
        self.clear()
        if not self.allowed():
            self.notice.setText("示例不读取本机保存的事件。")
            return
        try:
            self.entries = self.listing(page)
            self.version = (id(self.db()), self.db().total_changes)
        except (ValueError, sqlite3.Error):
            self.notice.setText("无法查找；请核对日期范围（最多366天）。")
            return
        if not self.allowed():
            self.lock()
            return
        self.page = page
        self.prev.setEnabled(page > 0)
        self.next.setEnabled(len(self.entries) > sources.PAGE_SIZE)
        self.notice.setText(f"第 {page+1} 页 · 选择一份笔记。" if self.entries else "没有匹配的事件。")
        target = -1
        with QSignalBlocker(self.notes):
            for i, note in enumerate(self.entries[:sources.PAGE_SIZE]):
                title = note.title if sources.permitted(self.db(), note.uid, self.allowed_sources()) else "来源未授权的快照"
                row = QListWidgetItem(f"{note.day} · {title}")
                row.setData(Qt.UserRole, note.uid)
                self.notes.addItem(row)
                if note.uid == preserve:
                    target = i
        if target >= 0 or self.entries and preserve is None:
            self.notes.setCurrentRow(max(0, target))

    def read_note(self, _):
        self.result = None
        self.note.clear()
        self.original.clear()
        self.readers.setCurrentIndex(0)
        self.show_refs(0)
        item = self.notes.currentItem()
        if item is None or not self.allowed():
            return
        try:
            if not sources.permitted(self.db(), item.data(Qt.UserRole), self.allowed_sources()):
                self.notice.setText("所需来源未授权；隐藏本事件快照和引用。")
                return
            self.result = sources.load(self.db(), item.data(Qt.UserRole))
            self.version = (id(self.db()), self.db().total_changes)
        except (ValueError, sqlite3.Error):
            self.notice.setText("无法读取已存事件。")
            return
        if not self.allowed():
            self.lock()
            return
        if not self.result:
            self.notice.setText("这份事件已删除。")
            return
        self.notice.setText(self.result.status or "选择一条引用，核验保存时的来源。")
        if all(self.source_allowed(r.kind) for r in self.result.refs):
            self.note.setPlainText(self.result.body)
        else:
            self.notice.setText("所需来源未授权；隐藏本事件快照。")
        self.show_refs(0)

    def show_refs(self, page):
        self.segment_button.setEnabled(False)
        with QSignalBlocker(self.refs):
            self.refs.clear()
        self.original.clear()
        self.source_page = page
        refs = self.result.refs if self.result and self.allowed() else ()
        offset = page * sources.SOURCE_PAGE
        self.ref_prev.setEnabled(page > 0)
        self.ref_next.setEnabled(len(refs) > offset + sources.SOURCE_PAGE)
        self.ref_notice.setText(f"引用 {len(refs)} 条 · 第 {page+1} 页" if refs else "")
        for ref in refs[offset:offset+sources.SOURCE_PAGE]:
            self.refs.addItem(f"第 {ref.group} 组 · 依据 {ref.number} · {event_memory.SOURCES[ref.kind]}")

    def read_ref(self, row, *, activate=True):
        self.segment_button.setEnabled(False)
        offset = self.source_page * sources.SOURCE_PAGE
        if row < 0 or not self.result or not self.allowed() or offset+row >= len(self.result.refs):
            self.original.clear()
            return
        ref = self.result.refs[offset+row]
        if not self.source_allowed(ref.kind):
            self.original.setPlainText("该来源当前未授权。")
            return
        a = event_memory._boundary(self.first.date().toPython(), None)
        b = event_memory._boundary(self.last.date().toPython() + event_memory.DAY, None)
        # The saved note date can differ from its source dates. Refuse any
        # reference whose saved slice is outside the currently selected dates.
        if not (a <= ref.first.astimezone(event_memory.UTC) < b and ref.last.astimezone(event_memory.UTC) <= b):
            self.original.setPlainText("引用超出当前查询日期；请重新选择日期范围。")
            return
        resolved = sources.resolve(self.db(), ref, bounds=(a, b))
        if self.host is not None and ref.kind == "audio" and not ref.blocked:
            try:
                current, _ = event_memory.current_source(self.db(), ref.kind, ref.key)
                self.segment_button.setEnabled(bool(current and current.revision == ref.revision and
                    current.start == ref.start and current.end == ref.end and self.allowed()))
            except (sqlite3.Error, ValueError, OverflowError, OSError):
                pass
        if not self.allowed():
            self.lock()
            return
        self.original.setPlainText(resolved.status + ("\n\n" + resolved.original if resolved.original else ""))
        if activate:
            self.readers.setCurrentIndex(1)

    def open_segments(self):
        if not self.segment_button.isEnabled() or not self.allowed() or self.host is None:
            return
        saved = self.result
        row = self.refs.currentRow()
        page = self.source_page
        ref = saved.refs[page * sources.SOURCE_PAGE + row]
        db = self.db()
        first, last = self.first.date().toPython(), self.last.date().toPython()
        bounds = (event_memory._boundary(first, None), event_memory._boundary(last + event_memory.DAY, None))
        def allowed():
            try:
                if (not self.allowed() or not self.source_allowed("audio") or ref.blocked
                        or self.result is not saved or self.db() is not db or self.source_page != page
                        or self.refs.currentRow() != row or self.first.date().toPython() != first
                        or self.last.date().toPython() != last or sources.load(db, saved.note.uid) != saved
                        or not bounds[0] <= ref.first.astimezone(event_memory.UTC) < bounds[1]
                        or ref.last.astimezone(event_memory.UTC) > bounds[1]):
                    return False
                current, _ = event_memory.current_source(db, ref.kind, ref.key)
                return bool(current and current.revision == ref.revision and
                            current.start == ref.start and current.end == ref.end)
            except (sqlite3.Error, ValueError, OSError, OverflowError, RuntimeError):
                return False
        if allowed():
            from segment_page import open_scoped
            open_scoped(self, self.host, ref.key, *bounds, allowed)

    def validate(self):
        if not self.allowed():
            self.lock()
            return
        if self.entries is None or self.version == (id(self.db()), self.db().total_changes):
            return
        selected = self.notes.currentItem()
        uid = selected.data(Qt.UserRole) if selected else None
        try:
            if self.listing(self.page) != self.entries:
                self.search(self.page, preserve=uid or "")
                return
            if self.result is not None:
                current = sources.load(self.db(), self.result.note.uid)
                if current != self.result:
                    self.read_note(self.notes.currentRow())
                    return
                self.read_ref(self.refs.currentRow(), activate=False)
            self.version = (id(self.db()), self.db().total_changes)
        except (ValueError, sqlite3.Error):
            self.clear()
            self.notice.setText("本机资料无法重新核对。")
