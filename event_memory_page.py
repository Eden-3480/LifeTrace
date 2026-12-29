"""User-driven review of locally generated event drafts."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
import sqlite3

from PySide6.QtCore import QDate, QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

import event_memory as engine
import event_sources
import windows
from event_library import EventLibrary


def text(message):
    label = QLabel(message)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


def reader(name):
    widget = QPlainTextEdit()
    widget.setAccessibleName(name)
    widget.setReadOnly(True)
    return widget


@dataclass
class ReviewedGroup:
    event: engine.Event
    title: str = ""
    note: str = ""
    ignored: bool = False


class EventMemoryPage(QWidget):
    def __init__(self, host, persist):
        super().__init__()
        self.host, self.persist = host, persist
        self.draft = None
        self.groups = []
        self.example = None
        self.version = None
        self.generation = 0
        self.edited = False
        self.saved = None

        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        self.end = QDateEdit(QDate.currentDate())
        self.end.setCalendarPopup(True)
        self.end.setDisplayFormat("yyyy-MM-dd")
        self.end.setMaximumDate(QDate.currentDate())
        self.end.setAccessibleName("事件草稿截止日期")
        self.range = QComboBox()
        self.range.setAccessibleName("事件草稿日期范围")
        self.range.addItem("当日", 1)
        self.range.addItem("近七日（含截止日）", 7)
        self.demo = QCheckBox("示例")
        self.generate_button = QPushButton("生成／刷新事件建议")
        self.auto = QCheckBox("范围变化时自动建议")
        self.auto.setToolTip("本次会话可关闭，只进行本地读取，不自动保存。")
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.setInterval(250)
        self.generate_button.setObjectName("primary")
        self.library_button = QPushButton("已存事件")
        toolbar.addWidget(text("截至"))
        toolbar.addWidget(self.end)
        toolbar.addWidget(self.range)
        toolbar.addStretch()
        toolbar.addWidget(self.demo)
        toolbar.addWidget(self.generate_button)
        toolbar.addWidget(self.library_button)
        layout.addLayout(toolbar)
        filters = QHBoxLayout()
        self.sources = {}
        for key, label in engine.SOURCES.items():
            box = QCheckBox(label)
            box.setChecked(key in engine.DEFAULT)
            box.toggled.connect(self.scope_changed)
            self.sources[key] = box
            filters.addWidget(box)
        filters.addWidget(self.auto)
        filters.addStretch()
        layout.addLayout(filters)

        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(text("事件分组"))
        self.events = QListWidget()
        self.events.setAccessibleName("事件分组；第一行是日或周总览")
        column.addWidget(self.events, 2)
        column.addWidget(text("本组来源 · 选择查看原文或拆分"))
        self.evidence = QListWidget()
        self.evidence.setAccessibleName("所选事件的来源")
        column.addWidget(self.evidence, 2)
        self.segment_button = QPushButton("核对录音片段")
        self.segment_button.setAccessibleName("当前来源的录音片段")
        self.segment_button.clicked.connect(self.open_segments)
        column.addWidget(self.segment_button)
        split.addWidget(left)

        self.tabs = QTabWidget()
        preview = QWidget()
        review = QVBoxLayout(preview)
        self.report = reader("事件草稿预览")
        review.addWidget(self.report, 4)
        self.title = QLineEdit()
        self.title.setMaxLength(96)
        self.title.setPlaceholderText("可填写核对后的标题")
        self.title.setAccessibleName("用户确认的事件标题")
        review.addWidget(self.title)
        self.note = QPlainTextEdit()
        self.note.setAccessibleName("用户补充说明")
        self.note.setPlaceholderText("用户补充说明（不更改上方的来源事实）")
        self.note.setMaximumHeight(84)
        review.addWidget(self.note)
        self.tabs.addTab(preview, "草稿")
        self.original = reader("来源原文")
        self.tabs.addTab(self.original, "来源原文")
        split.addWidget(self.tabs)
        split.setSizes([300, 650])
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)

        actions = QHBoxLayout()
        self.merge_button = QPushButton("与上一组合并")
        self.split_button = QPushButton("从所选依据拆分")
        self.ignore_button = QPushButton("忽略本组")
        self.exclude_button = QPushButton("排除所选依据")
        self.save = QPushButton("确认并保存笔记")
        for button in (self.merge_button, self.split_button, self.ignore_button, self.exclude_button):
            actions.addWidget(button)
        actions.addStretch()
        actions.addWidget(self.save)
        layout.addLayout(actions)
        self.notice = text("")
        self.notice.setObjectName("hint")
        layout.addWidget(self.notice)
        self.end.dateChanged.connect(self.scope_changed)
        self.range.currentIndexChanged.connect(self.scope_changed)
        self.demo.toggled.connect(self.toggle_demo)
        self.generate_button.clicked.connect(self.generate)
        self.events.currentRowChanged.connect(self.show_group)
        self.evidence.currentRowChanged.connect(self.show_source)
        self.title.textEdited.connect(self.edit_group)
        self.note.textChanged.connect(self.edit_group)
        self.merge_button.clicked.connect(self.merge_group)
        self.split_button.clicked.connect(self.split_group)
        self.ignore_button.clicked.connect(self.ignore_group)
        self.exclude_button.clicked.connect(self.exclude_source)
        self.auto.toggled.connect(self.on_auto)
        self.refresh_timer.timeout.connect(self.auto_generate)
        self.save.clicked.connect(self.keep)
        self.library = EventLibrary(lambda: self.host.store.db, lambda: not self.demo.isChecked() and self.session_allowed(), self,
                                    source_allowed=lambda kind: self.sources[kind].isChecked(), host=self.host)
        self.library_button.clicked.connect(self.open_library)
        self.reset()

    def showEvent(self, event):
        super().showEvent(event)
        self.end.setMaximumDate(QDate.currentDate())
        self.reload()

    def hideEvent(self, event):
        from segment_page import close_scoped
        close_scoped(self.host)
        self.refresh_timer.stop()
        super().hideEvent(event)

    def on_auto(self, enabled):
        self.refresh_timer.stop()
        if enabled:
            self.refresh_timer.start()

    def auto_generate(self):
        if self.auto.isChecked() and self.isVisible():
            self.generate()

    def scope_changed(self, *_):
        # Clear old sensitive views before any new selection is read.
        self.reset()
        if self.auto.isChecked():
            self.refresh_timer.start()

    def session_allowed(self):
        # Isolated demo contains no personal data; every real lookup checks Windows.
        if self.demo.isChecked():
            return True
        try:
            return windows.unlocked() and not getattr(self.host, "blocked", False)
        except OSError:
            return False

    def require_session(self):
        if self.session_allowed():
            return True
        self.lock()
        return False

    def db(self):
        return (self.example or self.host.store).db

    def _chosen(self):
        index = self.events.currentRow() - 1
        return self.groups[index] if 0 <= index < len(self.groups) else None

    def _refs(self, groups):
        return [p.ref for g in groups for p in g.event.pieces]

    def _active(self):
        return [g for g in self.groups if not g.ignored]

    def open_library(self):
        if self.demo.isChecked() or not self.require_session():
            return
        self.library.clear()
        self.library.open()

    def reset(self, *_, preserve_library=False):
        from segment_page import close_scoped
        close_scoped(self.host)
        self.refresh_timer.stop()
        if not preserve_library:
            self.library.lock()
        self.library_button.setEnabled(not self.demo.isChecked())
        self.generation += 1
        self.draft = None
        self.groups.clear()
        self.edited = False
        self.saved = None
        self.version = None
        if self.example:
            self.example.db.close()
            self.example = None
        with QSignalBlocker(self.events):
            self.events.clear()
        self.show_group()
        self.notice.setText("点击生成或明确开启自动建议后读取所选来源；不联网，不接入模型。"
                            "录音和笔记需单独勾选，健康与账单不纳入。")

    def lock(self):
        self.auto.setChecked(False)
        self.reset()
        with QSignalBlocker(self.demo):
            self.demo.setChecked(False)
        self.library_button.setEnabled(True)
        for key, box in self.sources.items():
            with QSignalBlocker(box):
                box.setChecked(key in engine.DEFAULT)

    def toggle_demo(self, enabled):
        self.auto.setChecked(False)
        self.reset()
        for key, box in self.sources.items():
            with QSignalBlocker(box):
                box.setChecked(key in engine.DEFAULT or enabled and key != "archive")
        if enabled:
            self.generate()

    def generate(self):
        if not self.require_session():
            return
        picked = {k for k, box in self.sources.items() if box.isChecked()}
        if not picked:
            self.notice.setText("请至少选择一种来源。")
            return
        self.refresh_timer.stop()
        generation = self.generation
        last = self.end.date().toPython()
        first = last - timedelta(days=self.range.currentData() - 1)
        try:
            if self.demo.isChecked() and self.example is None:
                self.example = demo(last)
            fresh = engine.generate(self.db(), first, last, picked)
            if fresh == self.draft:
                self.version = self.db().total_changes
                self.notice.setText("已刷新，无来源变化；保留人工调整。")
                return
            if self.edited and not self.host.confirm("重新生成事件草稿", "来源已变化，重新整理将替换人工调整和说明。继续吗？"):
                if generation == self.generation:
                    engine.revalidate(self.db(), self._refs(self.groups))
                return
            if generation != self.generation or not self.require_session():
                return
            engine.revalidate(self.db(), [p.ref for e in fresh.events for p in e.pieces])
            self.draft = fresh
            self.edited = False
            self.saved = None
            self.generation += 1
        except engine.GenerationLimit as exc:
            self.reset()
            self.notice.setText(str(exc))
            return
        except (sqlite3.Error, ValueError, OverflowError, KeyError, OSError):
            self.reset()
            self.notice.setText("无法生成：日期无效或来源无法读取。请检查日期与来源后重试。")
            return
        self.groups = [ReviewedGroup(e) for e in self.draft.events]
        self.version = self.db().total_changes
        self.populate(0)
        self.notice.setText(("隔离示例 · 不保存。 " if self.example else "") +
                            (f"生成 {len(self.groups)} 个候选组，共 {self.draft.source_count} 个不同来源记录。"
                             if self.groups else "没有符合条件的来源。"))

    def populate(self, row):
        with QSignalBlocker(self.events):
            self.events.clear()
            if self.draft:
                period = "每日草稿总览" if self.draft.first == self.draft.last else "七日草稿总览"
                self.events.addItem(f"{period} · {len(self._active())} 组")
                for group in self.groups:
                    prefix = "（已忽略）" if group.ignored else ""
                    event = group.event
                    self.events.addItem(prefix + event.start.astimezone().strftime("%m-%d %H:%M") +
                                        " · " + (group.title or event.title))
                self.events.setCurrentRow(row)
        self.show_group()

    def _body(self, group):
        if not self.draft:
            return ""
        if group:
            base = engine.render_event(group.event)
            if group.title:
                base = f"用户确认的标题：{group.title}\n\n" + base
            if group.note:
                base += "\n\n用户补充说明\n" + group.note
            return base
        groups = self._active()
        if not groups:
            return ""
        body = engine.render_period([g.event for g in groups], self.draft.first, self.draft.last,
                                    names=[g.title for g in groups])
        edits = [(i, g.note) for i, g in enumerate(groups, 1) if g.note]
        if edits:
            body += "\n\n用户补充说明\n" + "\n".join(f"［第 {i} 组］{value}" for i, value in edits)
        return body

    def show_group(self, *_):
        group = self._chosen()
        with QSignalBlocker(self.evidence):
            self.evidence.clear()
            if group:
                for i, p in enumerate(group.event.pieces, 1):
                    self.evidence.addItem(f"[{i}] {p.ref.label()} · {p.ref.title}")
        with QSignalBlocker(self.title), QSignalBlocker(self.note):
            self.title.setText(group.title if group else "")
            self.note.setPlainText(group.note if group else "")
        self.original.clear()
        self.tabs.setCurrentIndex(0)
        self.report.setPlainText(self._body(group))
        self.refresh_controls()

    def refresh_controls(self):
        group = self._chosen()
        enabled = bool(group and not group.ignored)
        self.title.setEnabled(enabled)
        self.note.setEnabled(enabled)
        self.ignore_button.setEnabled(bool(group))
        self.ignore_button.setText("恢复本组" if group and group.ignored else "忽略本组")
        index = self.events.currentRow() - 1
        prev = self.groups[index - 1] if index > 0 else None
        self.merge_button.setEnabled(bool(enabled and prev and not prev.ignored and
                                          prev.event.day == group.event.day))
        self.split_button.setEnabled(bool(enabled and self.evidence.currentRow() > 0))
        self.exclude_button.setEnabled(bool(enabled and self.evidence.currentRow() >= 0))
        pos = self.evidence.currentRow()
        self.segment_button.setEnabled(bool(enabled and not self.demo.isChecked() and
            0 <= pos < len(group.event.pieces) and group.event.pieces[pos].ref.kind == "audio" and
            self.sources["audio"].isChecked()))
        self.save.setEnabled(bool(self.draft and not self.example and (enabled if group else self._active())))

    def edit_group(self, *_):
        group = self._chosen()
        if group and not group.ignored:
            group.title = " ".join(self.title.text().split())
            group.note = self.note.toPlainText().strip()
            self.edited = True
            item = self.events.currentItem()
            item.setText(group.event.start.astimezone().strftime("%m-%d %H:%M") +
                         " · " + (group.title or group.event.title))
            self.report.setPlainText(self._body(group))

    def show_source(self, index):
        if not self.require_session():
            return
        group = self._chosen()
        self.refresh_controls()
        if not group or not 0 <= index < len(group.event.pieces):
            return
        ref = group.event.pieces[index].ref
        if not self.sources[ref.kind].isChecked():
            self.stale()
            return
        try:
            bounds = (engine._boundary(self.draft.first, None), engine._boundary(self.draft.last + engine.DAY, None))
            body = engine.original(self.db(), ref, bounds=bounds)
        except (sqlite3.Error, ValueError, OverflowError, KeyError, OSError):
            self.stale()
            return
        if self.require_session():
            self.original.setPlainText(body)
            self.tabs.setCurrentIndex(1)

    def open_segments(self):
        if not self.segment_button.isEnabled() or not self.require_session() or self.demo.isChecked():
            return
        group = self._chosen()
        position = self.evidence.currentRow()
        ref = group.event.pieces[position].ref
        draft, generation = self.draft, self.generation
        db = self.db()
        bounds = (engine._boundary(draft.first, None), engine._boundary(draft.last + engine.DAY, None))
        def allowed():
            try:
                if (not self.session_allowed() or self.demo.isChecked() or not self.sources["audio"].isChecked()
                        or self.generation != generation or self.draft is not draft or self.db() is not db
                        or self._chosen() is not group or group.ignored or self.evidence.currentRow() != position
                        or group.event.pieces[position].ref != ref):
                    return False
                engine.revalidate(db, (ref,))
                return True
            except (sqlite3.Error, ValueError, OSError, KeyError, IndexError, RuntimeError):
                return False
        if allowed():
            from segment_page import open_scoped
            open_scoped(self, self.host, ref.key, *bounds, allowed)

    def changed(self, row):
        self.generation += 1
        self.edited = True
        self.populate(row)

    def merge_group(self):
        index = self.events.currentRow() - 1
        if index <= 0 or not self.merge_button.isEnabled():
            return
        previous, current = self.groups[index - 1:index + 1]
        if len(previous.event.pieces) + len(current.event.pieces) > 128:
            self.notice.setText("合并后超过 128 条依据，请保留为两组。")
            return
        note = "\n".join(filter(None, (previous.note, current.note)))
        title = " / ".join(dict.fromkeys(filter(None, (previous.title, current.title))))[:96]
        merged = ReviewedGroup(previous.event.merge(current.event), title, note)
        self.groups[index - 1:index + 1] = [merged]
        self.changed(index)

    def split_group(self):
        index = self.events.currentRow() - 1
        if not self.split_button.isEnabled():
            return
        if len(self.groups) >= engine.MAX_EVENTS:
            self.notice.setText("已达本次事件组上限，请缩小范围后重试。")
            return
        group = self.groups[index]
        a, b = group.event.split(self.evidence.currentRow())
        self.groups[index:index + 1] = [ReviewedGroup(a, group.title, group.note), ReviewedGroup(b)]
        self.changed(index + 1)
        self.notice.setText("已拆分；原来的用户标题和说明保留在前一组。")

    def ignore_group(self):
        group = self._chosen()
        if group:
            group.ignored = not group.ignored
            self.changed(self.events.currentRow())

    def exclude_source(self):
        group = self._chosen()
        index = self.evidence.currentRow()
        if not group or group.ignored or not 0 <= index < len(group.event.pieces):
            return
        pieces = tuple(p for i, p in enumerate(group.event.pieces) if i != index)
        row = self.events.currentRow()
        if not pieces:
            self.groups.pop(row - 1)
            self.changed(max(0, row - 1))
        else:
            group.event = engine.Event(group.event.day, pieces)
            self.changed(row)

    def stale(self):
        self.reset(preserve_library=True)
        self.notice.setText("有来源记录已变更、删除或无法读取。草稿已清除，请重新生成。")

    def reload(self):
        # Reload is validation, never generation. Ignore harmless tracker extensions.
        if self.library.isVisible():
            self.library.validate()
        if not self.draft or not self.require_session():
            return
        try:
            version = self.db().total_changes
            if version != self.version:
                engine.revalidate(self.db(), self._refs(self.groups))
                self.version = version
        except (sqlite3.Error, ValueError, OverflowError, KeyError, OSError):
            self.stale()

    def keep(self):
        if not self.require_session():
            return
        group = self._chosen()
        if not self.draft or self.example or group and group.ignored:
            return
        groups = [group] if group else self._active()
        if not groups:
            return
        body = self._body(group)
        if not 1 <= len(body) <= 100000 or "\0" in body:
            self.notice.setText("草稿超过 100000 字或含无效字符。请缩短说明或仅保存单组。")
            return
        stamp = datetime.combine(group.event.day if group else self.draft.last, time.min)
        subject = (group.title or group.event.title) if group else (
            "日览" if self.draft.first == self.draft.last else "七日总览")
        title = engine.SAVED + stamp.date().isoformat() + " · " + subject[:96]
        key = (title, body, stamp, tuple(g.event for g in groups))
        if self.saved == key:
            self.notice.setText("当前内容已保存。")
            return
        generation = self.generation
        if not self.host.confirm("保存事件草稿", "将预览、用户说明和原始记录引用保存为本机独立笔记？只保存快照和本机索引，不复制录音原件。"):
            return
        if generation != self.generation or not self.require_session() or self._chosen() is not group or self._body(group) != body:
            return
        if any(not self.sources[r.kind].isChecked() for r in self._refs(groups)):
            self.stale()
            return
        try:
            engine.revalidate(self.db(), self._refs(groups))
        except (sqlite3.Error, ValueError, OverflowError, KeyError, OSError):
            self.stale()
            return
        try:
            event_sources.save(self.host.store, title, body, stamp, [g.event for g in groups])
        except (ValueError, sqlite3.Error, OSError, OverflowError, KeyError):
            self.notice.setText("未能保存事件及来源索引；请检查笔记保留期和磁盘后重试。")
            return
        self.saved = key
        desk = getattr(self.host, "assistant_page", None)
        if desk is not None:
            desk.invalidate()
        self.notice.setText("已保存。可在「已存事件」核对来源；笔记沿用本机保留期。")


def demo(day):
    from activity import Store
    import hub
    import memory

    store = Store(":memory:")
    a = datetime.combine(day, time(10)).astimezone()
    start = int(a.timestamp())
    offset = int(a.utcoffset().total_seconds() // 60)
    store.save("example-event-a", "code.exe", start, start + 600, offset)
    store.save("example-event-b", "code.exe", start + 780, start + 1320, offset)
    store.save("example-event-c", "notepad.exe", start + 2400, start + 2800, offset)
    with store.db:
        store.db.execute("INSERT INTO tags VALUES (?,?,?)", ("example-event-a", "开发", "星桥"))
        store.db.execute("INSERT INTO tags VALUES (?,?,?)", ("example-event-b", "开发", "星桥"))
    memory.note(store.db, "#星桥 评审笔记", "待办：核对一次断网重试。", a + timedelta(minutes=14))
    rows = []
    for index in (6, 7):
        ev = hub.demo(day)[index]
        ev.update(start=(a + timedelta(minutes=2)).isoformat(), end=(a + timedelta(minutes=8)).isoformat())
        if ev["kind"] == "audio":
            ev["data"].update(title="#星桥 评审", transcript="计划补充重连测试。", duration_ms=360000)
        rows.append(hub.validate(ev))
    hub.commit(store.db, rows)
    return store
