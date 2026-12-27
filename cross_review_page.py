"""On-demand, local cross-device review. No model requests or background collection."""

from datetime import datetime
import sqlite3

from PySide6.QtCore import QDate, Qt, QTimer, QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QLineEdit,
    QScrollArea,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import cross_review as review
import review_stats
from audio_evidence import PlaybackBar
from review_timeline import Timeline


def line(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(9)
    for w in widgets:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def text(value):
    label = QLabel(value)
    label.setTextFormat(Qt.PlainText)
    return label


def reader():
    box = QPlainTextEdit()
    box.setReadOnly(True)
    return box


class CrossReview(QWidget):
    def __init__(self, host, persist):
        super().__init__()
        self.host, self.persist = host, persist
        self.sandbox = None
        self.choices = []
        self.anchor = None
        self.matches = []
        self.version = None
        self.setStyleSheet(
            """
            QTableWidget {border:1px solid #dce7ef; background:white; border-radius:8px;
                selection-background-color:#def3ef; selection-color:#125b52}
            QHeaderView::section {background:#e9f0f6; color:#405e78; border:0; padding:7px}
            QCheckBox {spacing:4px}
            QLabel#info {color:#136358; background:#e1f3ee; border-radius:6px; padding:7px}
        """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 9, 4, 3)
        self.day = QDateEdit(QDate.currentDate())
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("yyyy-MM-dd")
        self.day.setMaximumDate(QDate.currentDate())
        self.kind = QComboBox()
        self.kind.addItem("从录音查找", "audio")
        self.kind.addItem("从笔记查找", "notes")
        self.minutes = QComboBox()
        for n in (0, 5, 15, 30, 60):
            self.minutes.addItem(f"前后 {n} 分钟" if n else "仅重叠", n)
        self.minutes.setCurrentIndex(2)
        self.demo = QCheckBox("示例")
        self.find = QPushButton("查找记录")
        self.find.setObjectName("primary")
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setMaxLength(100)
        self.query.setPlaceholderText("参照标题或正文关键词")
        self.query.returnPressed.connect(self.search)
        self.query.textChanged.connect(self.reset)
        layout.addLayout(line(self.day, self.kind, self.minutes, self.query, self.find, self.demo))
        self.filters = {kind: QCheckBox(label) for kind, label in review.LABELS.items()}
        for key, box in self.filters.items():
            box.setChecked(key not in ("bill", "health"))
            box.toggled.connect(self.reset)
        self.bulk = QComboBox()
        self.bulk.setAccessibleName("批量勾选依据")
        self.bulk.addItems(["批量勾选", "全选", "仅同时段", "清空勾选"])
        self.bulk.activated.connect(self.apply_selection)
        layout.addLayout(line(text("对照来源"), *self.filters.values(), None, self.bulk))
        self.choice = QComboBox()
        self.choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.choice.setMinimumContentsLength(12)
        self.choice.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.choice.setAccessibleName("作为时间参照的原始记录")
        self.summary = text("")
        self.summary.setObjectName("info")
        self.prev = QPushButton("上一页")
        self.next = QPushButton("下一页")
        self.prev.clicked.connect(lambda: self.search(page=self.page - 1))
        self.next.clicked.connect(lambda: self.search(page=self.page + 1))
        layout.addLayout(line(self.choice, self.prev, self.next, self.summary))
        split = QSplitter(Qt.Horizontal)
        self.table = QTableWidget(0, 3)
        self.table.setAccessibleName("附近记录，勾选加入回顾，选择查看原文")
        self.table.setHorizontalHeaderLabels(["时间关系", "来源", "开始时间 · 记录"])
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(56)
        header.resizeSection(0, 158)
        header.resizeSection(1, 80)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        split.addWidget(self.table)
        self.tabs = QTabWidget()
        self.original = reader()
        self.preview = reader()
        self.playback = PlaybackBar(host)
        self.playback.track_selection(self.original)
        details = QWidget()
        view = QVBoxLayout(details)
        view.setContentsMargins(0, 0, 0, 0)
        view.addWidget(self.original, 1)
        view.addWidget(self.playback)
        self.tabs.addTab(details, "记录原文")
        self.tabs.addTab(self.preview, "回顾预览")
        panel = QWidget()
        graph = QVBoxLayout(panel)
        graph.setContentsMargins(4, 4, 4, 4)
        self.timeline = Timeline()
        self.timeline.picked.connect(self.pick)
        self.analysis = text("")
        self.analysis.setWordWrap(True)
        self.analysis.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.analysis.setStyleSheet(
            "background:white; border:1px solid #dce7ef; padding:10px; border-radius:8px;"
        )
        graph.addWidget(self.timeline)
        graph.addWidget(self.analysis)
        hint = text("点色条回看原文。仅按已选记录统计，空白处不推算。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#526b80; padding:3px")
        graph.addWidget(hint)
        graph.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        self.tabs.addTab(scroll, "时段对照")
        split.addWidget(self.tabs)
        split.setChildrenCollapsible(False)
        split.setSizes([470, 365])
        layout.addWidget(split, 1)
        self.notice = text("")
        self.notice.setWordWrap(True)
        self.save = QPushButton("保存为独立笔记")
        bottom = line(self.notice, self.save)
        bottom.setStretch(0, 1)
        layout.addLayout(bottom)
        self.day.dateChanged.connect(self.reset)
        self.kind.currentIndexChanged.connect(self.reset)
        self.minutes.currentIndexChanged.connect(self.reset)
        self.find.clicked.connect(self.search)
        self.choice.currentIndexChanged.connect(self.choose)
        self.demo.toggled.connect(self.toggle_demo)
        self.table.currentCellChanged.connect(self.read)
        self.table.itemChanged.connect(self.update_draft)
        self.tabs.currentChanged.connect(self.validate)
        self.save.clicked.connect(self.keep)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.validate)
        self.reset()

    def db(self):
        return (self.sandbox or self.host.store).db

    def reset(self, *_):
        self.timer.stop()
        self.anchor = self.version = None
        self.playback.clear()
        self.timeline.set_records(None, [], 0)
        self.analysis.clear()
        self.page = 0
        self.prev.hide()
        self.next.hide()
        self.bulk.setEnabled(False)
        self.choices = []
        self.matches = []
        with QSignalBlocker(self.choice):
            self.choice.clear()
        self.table.setRowCount(0)
        self.choice.setEnabled(False)
        self.save.setEnabled(False)
        self.original.clear()
        self.preview.clear()
        self.summary.setText("示例 · 仅在内存中" if self.demo.isChecked() else "仅本机处理")
        self.notice.setText("按原记录日期选择录音或笔记。笔记按本机时区解释，时间接近不代表因果。")
        self.original.setPlaceholderText("选择一条记录查看详情。\n\n勾选「示例」可体验一次项目评审。")

    def toggle_demo(self, on):
        self.filters["bill"].setChecked(False)
        self.filters["health"].setChecked(False)
        self.query.clear()
        self.reset()
        if self.sandbox:
            self.sandbox.db.close()
            self.sandbox = None
        if on:
            self.day.setDate(QDate.currentDate())
            self.search()

    def lock(self):
        with QSignalBlocker(self.demo):
            self.demo.setChecked(False)
        self.toggle_demo(False)

    def invalid(self):
        self.reset()
        self.notice.setText("记录已更改、删除或无法读取。请重新查找后核对。")
        return False

    def validate(self, *_):
        if self.anchor is None:
            return False
        db = self.db()
        if self.version != db.total_changes:
            try:
                review.check_choices(db, self.choices)
                for item in [self.anchor, *(m.item for m in self.matches)]:
                    review.original(db, item)
                if self.playback.source is not None and not self.playback.current():
                    self.playback.clear()
                self.version = db.total_changes
            except (sqlite3.Error, ValueError, KeyError, OverflowError, OSError):
                return self.invalid()
        return True

    def showEvent(self, event):
        super().showEvent(event)
        self.day.setMaximumDate(QDate.currentDate())
        if self.validate():
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def focus_record(self, kind, uid):
        """Jump by primary key even if this record is not on the first page."""
        self.lock()
        try:
            item = review.referenced(self.db(), kind, uid)
            if item is None:
                return self.invalid()
            self.day.setMaximumDate(QDate.currentDate())
            self.day.setDate(item.start.date())
            self.kind.setCurrentIndex(self.kind.findData(kind))
            if self.day.date().toPython() != item.start.date():
                return self.invalid()
            self.populate([item], 0)
            return self.anchor is not None
        except (sqlite3.Error, ValueError, KeyError, OSError, OverflowError):
            return self.invalid()

    def search(self, *_, page=0):
        self.reset()
        if self.demo.isChecked():
            if self.sandbox:
                self.sandbox.db.close()
            self.sandbox = review.example(self.day.date().toPython())
        try:
            records = review.anchors(
                self.db(),
                self.day.date().toPython().isoformat(),
                self.kind.currentData(),
                self.query.text(),
                page,
            )
        except (sqlite3.Error, ValueError, KeyError, OSError, OverflowError):
            return self.invalid()
        if not records:
            self.notice.setText("没有匹配记录，请调整关键词或日期后重新查找。")
            return
        self.populate(records, page)

    def populate(self, records, page):
        self.page = page
        self.choices = records[: review.MAX_ANCHORS]
        self.truncated = len(records) > len(self.choices)
        self.prev.setVisible(page > 0)
        self.next.setVisible(self.truncated)
        with QSignalBlocker(self.choice):
            for item in self.choices:
                self.choice.addItem(item.start.strftime("%H:%M:%S   ") + item.title)
        self.choice.setEnabled(True)
        self.choose(0)

    def choose(self, index):
        if index < 0 or (self.anchor is not None and not self.validate()):
            return
        self.anchor = self.choices[index]
        sources = {k for k, w in self.filters.items() if w.isChecked()}
        try:
            self.matches, count = review.nearby(
                self.db(), self.anchor, sources, self.minutes.currentData()
            )
        except (sqlite3.Error, ValueError, KeyError, OSError, OverflowError):
            return self.invalid()
        self.version = self.db().total_changes
        self.count = count
        self.bulk.setEnabled(bool(self.matches))
        with QSignalBlocker(self.table):
            self.table.setRowCount(0)
            self.table.setRowCount(len(self.matches) + 1)
            for i, item in enumerate([self.anchor, *(m.item for m in self.matches)]):
                relation = self.matches[i - 1].label() if i else "参照记录"
                start = item.start.astimezone(self.anchor.start.tzinfo)
                stamp = start.strftime(
                    "%H:%M" if start.date() == self.anchor.start.date() else "%m-%d %H:%M"
                )
                for col, value in enumerate(
                    (relation, review.LABELS[item.kind], stamp + "  " + item.title)
                ):
                    cell = QTableWidgetItem(value)
                    if col == 0:
                        if i:
                            cell.setFlags(cell.flags() | Qt.ItemIsUserCheckable)
                            cell.setCheckState(Qt.Checked)
                        cell.setForeground(
                            QColor(
                                "#11695e"
                                if not i or relation.startswith(("同时", "重叠"))
                                else "#657990"
                            )
                        )
                    self.table.setItem(i, col, cell)
            self.table.setCurrentCell(0, 0)
        info = (
            "点击行看原文，取消勾选可从预览移除。" if count else "没有符合条件的附近记录，可扩大范围。"
        )
        if self.page or self.truncated:
            info += f" 参照第 {self.page+1} 页。"
        if count > len(self.matches):
            info += " 优先列出重叠、较近记录。"
        self.notice.setText(("示例不能保存。 " if self.sandbox else "") + info)
        self.read(0)
        self.update_draft()
        if self.isVisible():
            self.timer.start()

    def pick(self, row):
        if self.validate():
            self.table.setCurrentCell(row, 0)
            self.tabs.setCurrentIndex(0)

    def apply_selection(self, index):
        self.bulk.setCurrentIndex(0)
        if not index or not self.validate():
            return
        with QSignalBlocker(self.table):
            for i, m in enumerate(self.matches, 1):
                checked = index == 1 or (index == 2 and m.relation in ("重叠", "同时"))
                self.table.item(i, 0).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.update_draft()

    def read(self, row, *_):
        if row < 0 or not self.validate():
            return
        item = self.matches[row - 1].item if row else self.anchor
        self.playback.clear()
        try:
            body = review.original(self.db(), item)
            if not self.sandbox and item.kind in ("audio", "notes"):
                hit = review.playback_hit(self.db(), item)
                if hit:
                    self.playback.bind(hit)
        except (sqlite3.Error, ValueError, KeyError, OSError, OverflowError):
            return self.invalid()
        self.original.setPlainText(
            f"{review.LABELS[item.kind]}   ·   {item.title}\n\n"
            f"原始时间   {item.start.isoformat(' ')}\n"
            + (f"结束时间   {item.end.isoformat(' ')}\n" if item.start != item.end else "")
            + ("笔记时间按本机时区解释。\n" if item.kind == "notes" else "")
            + ("录音元数据不验证录制设备或原件是否可用。\n" if item.kind == "audio" else "")
            + "\n"
            + body
        )
        if not row and self.query.text().strip():
            self.original.find(self.query.text().strip())
            self.original.centerCursor()
        self.tabs.setCurrentIndex(0)

    def selected(self):
        return [
            m for i, m in enumerate(self.matches, 1) if self.table.item(i, 0).checkState() == Qt.Checked
        ]

    def update_draft(self, *_):
        if not self.validate():
            return
        selected = self.selected()
        limited = self.count > len(self.matches)
        self.preview.setPlainText(review.draft(self.anchor, selected, limited=limited))
        rows = [
            (i, m.item)
            for i, m in enumerate(self.matches, 1)
            if self.table.item(i, 0).checkState() == Qt.Checked
        ]
        self.timeline.set_records(self.anchor, rows, self.minutes.currentData())
        stats = review_stats.summary(self.anchor, selected) if selected else "勾选左侧记录查看时段统计。"
        self.analysis.setText(("仅统计已列出的勾选项。\n" if limited else "") + stats)
        self.summary.setText(
            ("示例  ·  " if self.sandbox else "") + f"附近 {self.count} 条    已选 {len(selected)} 条"
        )
        self.save.setEnabled(bool(selected) and not self.sandbox)

    def keep(self):
        if self.sandbox or not self.validate() or not self.selected():
            return
        self.tabs.setCurrentIndex(1)
        item = self.anchor
        body = self.preview.toPlainText()
        if not self.host.confirm(
            "保存跨设备回顾",
            "将预览中的内容及已选摘录保存到参照日期。删除原记录不会删除此独立笔记。继续吗？",
        ):
            return
        if not self.validate() or self.anchor != item or self.preview.toPlainText() != body:
            return
        title = review.TITLE + item.title[:70]
        error = self.persist(title, body, item.start.replace(tzinfo=None))
        self.notice.setText(error or "已保存至「屏幕记忆」。独立笔记按笔记保留期清理。")
