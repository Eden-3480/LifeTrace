"""Session-only local recording queue and an editable daily memory."""
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import queue
import sqlite3
import threading
import time

from PySide6.QtCore import QDate, QProcess, QTimer, Qt
from PySide6.QtWidgets import (QWidget, QDialog, QTabWidget, QDateEdit, QLineEdit,
    QComboBox, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QListWidget, QListWidgetItem,
    QPlainTextEdit)

import assistant_page as ai
import hub
import memory
from memory_digest import DAILY, PERIOD, digest
import recap
from knowledge_page import KnowledgePage
from entities_page import EntitiesPage
from evidence_report_page import EvidenceReportPage
from cross_review_page import CrossReview
from event_memory_page import EventMemoryPage
from tasks_page import TasksPage
import recording_review
import audio_segments
from audio_evidence import dispose_process
import segment_page
import windows


def button(title, slot, primary=False):
    widget = QPushButton(title)
    widget.clicked.connect(lambda: slot())
    if primary:
        widget.setObjectName("primary")
    return widget


def row(*widgets):
    line = QHBoxLayout()
    for widget in widgets:
        if widget is None:
            line.addStretch()
        else:
            line.addWidget(widget)
    return line


def hint(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setObjectName("hint")
    label.setWordWrap(True)
    return label


class SummaryDialog(QDialog):
    """Preview only the current edited digest. No automatic requests on selection."""
    def __init__(self, parent, body):
        super().__init__(parent)
        self.setWindowTitle("AI 摘要  /  核对内容与服务地址")
        self.resize(680, 450)
        self.docs = [body]
        self.pending = self.job = None
        layout = QVBoxLayout(self)
        self.mode = QComboBox()
        self.mode.addItems([k for k in ai.MODES if k.endswith("问答")])
        self.model, self.key = QLineEdit(), QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("API Key · 仅本次")
        layout.addLayout(row(self.mode, self.model, self.key))
        self.status = hint()
        layout.addWidget(self.status)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output)
        self.preview = button("预览请求", self.prepare)
        self.send = button("确认发送", self.submit, True)
        self.use = button("采用摘要", self.accept)
        self.use.setEnabled(False)
        layout.addLayout(row(self.preview, self.send, None, self.use, button("关闭", self.reject)))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.mode.currentTextChanged.connect(self.change)
        self.model.textChanged.connect(self.invalidate)
        self.key.textChanged.connect(self.invalidate)
        self.change()

    def change(self):
        self.url, model = ai.MODES[self.mode.currentText()]
        self.model.setText(model)
        self.key.clear()
        self.key.setEnabled(self.url.startswith("https:"))
        self.invalidate()

    def invalidate(self):
        self.pending = None
        self.send.setEnabled(False)
        self.use.setEnabled(False)
        self.output.clear()
        warning = ("云端将收到预览内容和认证密钥，可能计费。请检查健康、账单等敏感数据。"
                   if self.url.startswith("https:") else "请确认本机服务可信，云模型可能转发数据。")
        self.status.setText(warning+"\n"+self.url)

    def prepare(self):
        self.invalidate()
        if not self.model.text().strip() or (self.key.isEnabled() and not self.key.text().strip()):
            self.status.setText("请填写模型名及云端服务所需的密钥。")
            return
        query = "根据所选时段的记录写一份简短复盘，分为要点、关键词、待办。保留日期与数据覆盖情况，区分本期和前期，不要杜撰或推断因果。"
        data = ai.payload(self.url, self.model.text().strip(), query, self.docs)
        raw = json.dumps(data, ensure_ascii=False, indent=2)
        self.pending = raw.encode()
        self.output.setPlainText(raw)
        self.send.setEnabled(True)

    def submit(self):
        if not self.pending or self.job or not windows.unlocked():
            return
        body, key = self.pending, self.key.text().strip()
        self.key.clear()
        self.invalidate()
        for widget in (self.mode, self.model, self.key, self.preview):
            widget.setEnabled(False)
        self.status.setText("正在请求。关闭可放弃结果，已发送的内容无法撤回。")
        self.job = queue.Queue()
        self.deadline = time.monotonic()+60
        threading.Thread(target=ai.run_request, args=(self.job,self.url,body,key,self.docs), daemon=True).start()
        self.timer.start(150)

    def poll(self):
        try:
            result = self.job.get_nowait()
        except queue.Empty:
            if time.monotonic() < self.deadline:
                return
            result = "等待超时，已放弃结果。"
        self.cancel_request()
        for widget in (self.mode, self.model, self.preview):
            widget.setEnabled(True)
        self.key.setEnabled(self.url.startswith("https:"))
        suffix = "\n\n参考片段\n"+ai.numbered(self.docs)
        self.use.setEnabled(result.endswith(suffix))
        self.output.setPlainText(result.removesuffix(suffix))
        self.status.setText("请核实模型内容。采用后将替换复盘草稿，可继续编辑。" if self.use.isEnabled() else "未生成摘要，请检查设置后重试。")

    def cancel_request(self):
        self.job = None
        self.timer.stop()


@dataclass
class Clip:
    uid: str
    digest: str
    start: str
    title: str
    duration: int
    draft: str = ""
    state: str = "待转写"
    reason: str = ""
    segments: tuple = ()
    source_revision: str = ""


class MemoryPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.host = window
        self.media = window.sync_page.core.media
        self.clips = {}
        self.scanned = -1
        self.current = self.active = self.process = self.tools = self.dialog = None
        self.generation = 0
        self.segment_dialog = None
        self.review_board = self.cue_search_board = None
        self.scan = QTimer(self)
        self.scan.timeout.connect(self.tick)
        self.setStyleSheet("""
            QListWidget,QPlainTextEdit,QLineEdit {background:white; border:1px solid #d9e4ee;
                padding:8px; border-radius:8px; selection-background-color:#cbeee7; selection-color:#19324a}
            QListWidget::item {padding:8px;border-radius:6px}
            QListWidget::item:selected {background:#def3ef;color:#11695e}
        """)
        tabs = self.tabs = QTabWidget()
        self.daily, self.audio = daily, audio = QWidget(), QWidget()
        tabs.addTab(daily, "每日总结")
        self.evidence_report = EvidenceReportPage(window)
        tabs.addTab(self.evidence_report, "证据日报与周报")
        self.knowledge = KnowledgePage(window)
        tabs.addTab(self.knowledge, "记忆问答")
        self.entities = EntitiesPage(window)
        self.entities.changed.connect(self.knowledge.clear)
        tabs.addTab(self.entities, "人物与项目")
        self.period = QWidget()
        tabs.addTab(self.period, "长期回顾")
        self.build_period()
        tabs.addTab(audio, "录音转写")
        self.cross_review=CrossReview(window,self.persist)
        tabs.addTab(self.cross_review, "跨设备回顾")
        self.event_memory = EventMemoryPage(window, self.persist)
        tabs.addTab(self.event_memory, "事件草稿")
        self.tasks = TasksPage(window)
        tabs.addTab(self.tasks, "待办与决策")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.addWidget(tabs)
        tabs.currentChanged.connect(self.reload)

        layout = QVBoxLayout(daily)
        self.day = QDateEdit(QDate.currentDate())
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("yyyy-MM-dd")
        self.day.dateChanged.connect(self.reset_daily)
        self.ask = button("AI 摘要…", self.summarize)
        self.keep = button("保存为笔记", self.save_daily)
        layout.addLayout(row(self.day, button("生成本地总结", self.generate, True), None, self.ask, self.keep))
        self.notice = hint()
        layout.addWidget(self.notice)
        self.report = QPlainTextEdit()
        self.report.setPlaceholderText("选择日期，生成一份可编辑的每日总结。\n\n电脑与手机活动、健康、账单、笔记和录音将按当天已有记录汇总。")
        layout.addWidget(self.report)
        self.reset_daily()

        layout = QVBoxLayout(audio)
        self.toggle = button("开启本次自动转写", self.toggle_queue, True)
        self.progress = hint()
        self.review_button = button("待校对列表…",self.open_review_board)
        self.cue_search_button = button("搜索已校对片段…",self.open_cue_search)
        # Keep the dynamic status on its own wrapping row: a large queue count
        # or wide system font must not push the actual commands off screen.
        layout.addLayout(row(self.toggle, button("刷新", self.reload), self.review_button, self.cue_search_button, None))
        layout.addWidget(self.progress)
        layout.addWidget(hint("仅处理已接收的加密原件，单段最长 30 分钟。草稿只在内存中保留，锁屏、睡眠或退出会清空。"))
        self.files = QListWidget()
        self.files.setMinimumWidth(220)
        self.files.currentItemChanged.connect(self.select)
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("选中录音后校对草稿，或手动粘贴文字。")
        self.editor.textChanged.connect(self.edit)
        panels = QHBoxLayout()
        panels.addWidget(self.files, 2)
        panels.addWidget(self.editor, 3)
        layout.addLayout(panels, 1)
        self.message = hint()
        layout.addWidget(self.message)
        self.cancel = button("取消选中", self.cancel_clip)
        self.retry = button("重试选中", self.retry_clip)
        self.save = button("保存转写笔记", self.save_clip, True)
        self.segment_button = button("分段校对与原声定位…", self.open_segments)
        layout.addLayout(row(self.cancel, self.retry, None, self.segment_button, self.save))
        self.draw()

    def open_review(self,kind,uid):
        self.host.tabs.setCurrentWidget(self)
        self.tabs.setCurrentWidget(self.cross_review)
        return self.cross_review.focus_record(kind,uid)

    def build_period(self):
        layout = QVBoxLayout(self.period)
        self.example_data = None
        self.until = QDateEdit(QDate.currentDate())
        self.until.setDisplayFormat("yyyy-MM-dd")
        self.until.setMinimumDate(QDate(1971,1,1))
        self.until.setMaximumDate(QDate.currentDate())
        self.until.setCalendarPopup(True)
        self.length = QComboBox()
        for days in recap.WINDOWS:
            self.length.addItem(f"{days} 天", days)
        self.topic = QLineEdit()
        self.topic.setMaxLength(64)
        self.topic.setPlaceholderText("可选关键词，如项目、商户或转写片段")
        self.topic.setClearButtonEnabled(True)
        self.topic.returnPressed.connect(self.generate_period)
        layout.addLayout(row(hint("截至"),self.until,self.length,self.topic,
                             button("查看示例",lambda:self.generate_period(True)),
                             button("生成回顾",self.generate_period,True)))
        self.period_info = hint()
        layout.addWidget(self.period_info)
        panels = QHBoxLayout()
        self.history = QListWidget()
        self.history.setMinimumWidth(180)
        self.history.currentItemChanged.connect(self.show_day)
        self.history.itemClicked.connect(lambda _:self.pages.setCurrentIndex(1))
        self.draft = QPlainTextEdit()
        self.draft.setPlaceholderText("回顾一段时间里的活动、账单、健康、笔记和录音。\n选择左侧日期回查当天的匹配记录。")
        self.evidence = QPlainTextEdit()
        self.evidence.setReadOnly(True)
        self.pages = QTabWidget()
        self.pages.addTab(self.draft, "回顾草稿")
        self.pages.addTab(self.evidence, "当日依据")
        panels.addWidget(self.history,2)
        panels.addWidget(self.pages,5)
        layout.addLayout(panels,1)
        self.polish = button("AI 摘要…", lambda:self.summarize(True))
        self.store_period = button("保存回顾笔记",self.save_period)
        layout.addLayout(row(hint("模型仅接收确认后的草稿，不附加当日依据。"),self.polish,self.store_period))
        self.length.currentIndexChanged.connect(self.reset_period)
        self.until.dateChanged.connect(self.reset_period)
        self.topic.textChanged.connect(self.reset_period)
        self.reset_period()

    def reset_period(self,*_):
        if self.example_data:
            self.example_data.db.close()
            self.example_data = None
        self.history.clear()
        self.evidence.clear()
        self.draft.clear()
        self.pages.setCurrentIndex(0)
        self.pages.setTabText(1,"当日依据")
        self.draft.setReadOnly(True)
        self.polish.setEnabled(False)
        self.store_period.setEnabled(False)
        days = self.host.store.get("days",30)
        retention = f"保留 {days} 天" if days else "永久保留"
        self.period_info.setText(f"本机{retention}  ·  仅查已有数据，改动筛选会清空草稿。左侧日期可回查。")

    def generate_period(self, example=False):
        version = self.generation
        if self.draft.document().isModified() and not self.host.confirm("重新生成","替换已编辑的回顾草稿？"):
            return
        if version != self.generation:
            return
        self.reset_period()
        try:
            end, length = self.until.date().toPython(), self.length.currentData()
            if example:
                self.example_data = recap.example(end,length)
            result = recap.review((self.example_data or self.host.store).db,end,length,self.topic.text())
        except ValueError:
            self.period_info.setText("记录过多或日期无效，请缩短回顾范围。")
            return
        if not result.body:
            self.period_info.setText("示例中无匹配记录，请清空关键词再试。" if example else
                                     "这段时间没有匹配记录，请检查关键词、日期与保留期。")
            return
        for day,counts in result.days.items():
            item = QListWidgetItem(f"{day}\n{sum(counts.values())} 条记录    ·    {len(counts)} 类")
            item.setData(Qt.UserRole,day)
            item.setToolTip("  ".join(f"{k} {v}" for k,v in counts.items()))
            self.history.addItem(item)
        self.draft.setPlainText(result.body)
        if example:
            self.period_info.setText("合成示例  ·  仅供回查，不能保存或发送。点击「生成回顾」查询个人库。")
            return
        self.draft.setReadOnly(False)
        self.polish.setEnabled(True)
        self.store_period.setEnabled(True)
        self.period_info.setText(f"共 {len(result.days)} 天有记录  ·  左侧按日回查，每类最多 50 条。更改筛选会清空草稿。")

    def show_day(self,item):
        if item:
            day = item.data(Qt.UserRole)
            self.evidence.setPlainText(recap.details((self.example_data or self.host.store).db,day,self.topic.text()))
            self.pages.setTabText(1,day+"  依据")
            self.pages.setCurrentIndex(1)

    def save_period(self):
        if self.example_data:
            return
        day = self.until.text()
        title = PERIOD + day + " · " + self.length.currentText()
        if self.topic.text().strip():
            title += " · " + self.topic.text().strip()
        error = self.persist(title,self.draft.toPlainText().strip(),datetime.fromisoformat(day))
        self.period_info.setText(error or "已按截止日保存，可在「屏幕记忆」查看和删除。")
        if not error:
            self.draft.document().setModified(False)

    def reset_daily(self):
        self.report.clear()
        self.ask.setEnabled(False)
        self.keep.setEnabled(False)
        self.report.setReadOnly(True)
        self.notice.setText("默认离线  ·  只读本机库，待办来自文字线索。调用模型前可直接删改下方内容。")

    def generate(self):
        version = self.generation
        if self.report.document().isModified() and not self.host.confirm("重新生成", "替换已编辑的每日草稿？"):
            return
        if version != self.generation:
            return
        body = digest(self.host.store.db, self.day.text())
        self.reset_daily()
        if not body:
            self.notice.setText("当天没有记录，请更换日期。")
            return
        self.report.setPlainText(body)
        self.report.setReadOnly(False)
        self.ask.setEnabled(True)
        self.keep.setEnabled(True)
        self.notice.setText("本地汇总  ·  笔记、录音各取最近 100 条的前 4000 字，待办和摘录各最多 12 条。切换日期会清空草稿。")

    def summarize(self, period=False):
        if period and self.example_data:
            return
        report = self.draft if period else self.report
        notice = self.period_info if period else self.notice
        body = report.toPlainText().strip()
        if not 1 <= len(body) <= 100000:
            notice.setText("请将草稿调整为 1 至 100000 字。")
            return
        dialog = self.dialog = SummaryDialog(self, body)
        if dialog.exec() and self.dialog is dialog:
            report.setPlainText(dialog.output.toPlainText())
            report.document().setModified(True)
            if period:
                self.pages.setCurrentIndex(0)
            notice.setText("AI 摘要  ·  请核对数字、人名和待办，再保存为笔记。")
        dialog.cancel_request()
        dialog.key.clear()
        dialog.deleteLater()
        self.dialog = None

    def persist(self, title, body, stamp):
        store = self.host.store
        if not 1 <= len(body) <= 100000 or "\0" in body:
            return "请输入 1 至 100000 字有效内容。"
        if not self.media.valid_day(stamp,"notes"):
            return "日期超出保留期。"
        try:
            if not store.db.execute("SELECT 1 FROM notes WHERE day=? AND title=? AND body=?",
                                    (stamp.date().isoformat(), title, body)).fetchone():
                memory.note(store.db, title, body, stamp)
            store.flush()
        except (OSError, ValueError, sqlite3.Error):
            return "无法确认保存，请检查磁盘并核对已有笔记。"
        self.host.assistant_page.invalidate()
        return ""

    def save_daily(self):
        day = self.day.text()
        error = self.persist(DAILY+day, self.report.toPlainText().strip(), datetime.fromisoformat(day))
        self.notice.setText(error or "已保存为当天的独立笔记，可在「屏幕记忆」中查看。")
        if not error:
            self.report.document().setModified(False)

    def reload(self):
        self.event_memory.reload()
        self.tasks.reload()
        self.cross_review.validate()
        self.entities.reload()
        self.knowledge.valid()
        db = self.host.store.db
        if self.scanned == db.total_changes:
            return
        clips = {}
        saved = {title for title, in db.execute("SELECT title FROM notes WHERE title LIKE '录音 %'")}
        previous = {clip.uid:clip for clip in self.clips.values()}
        for uid, sha, payload in db.execute("""SELECT uid,digest,payload FROM media_links
                JOIN hub_events USING(uid) WHERE kind='audio' ORDER BY start DESC, uid"""):
            # Distinct capture identities may coincidentally have identical
            # PCM bytes. Keep full keys for segment operations; legacy UI's
            # first digest key remains compatible with existing selections.
            token = sha if sha not in clips else "uid:"+uid
            version = hashlib.sha256(payload.encode()).hexdigest()
            old = previous.get(uid)
            if old and old.digest == sha and old.source_revision == version:
                clips[token] = old
                continue
            event = json.loads(payload)
            data = event["data"]
            clip = clips[token] = Clip(uid, sha, event["start"], data["title"], data["duration_ms"],
                                       data["transcript"][:100000],source_revision=version)
            src=audio_segments.source(db,(uid,))
            if src and audio_segments.get(db,src):
                clip.state = "已保存片段"
            elif self.note_title(clip) in saved:
                clip.state = "已保存"
            elif clip.draft:
                clip.state = "待校对"
            elif clip.duration > 1800000:
                clip.state = "超长"
            elif self.tools:
                clip.state = "排队中"
        if self.active and not any(clip is self.active for clip in clips.values()):
            self.abort()
        self.scanned = db.total_changes
        if list(clips.values()) != list(self.clips.values()):
            self.clips = clips
            self.draw()

    def draw(self):
        selected = self.current.uid if self.current else None
        self.files.blockSignals(True)
        self.files.clear()
        for token,clip in self.clips.items():
            item = QListWidgetItem(f"{clip.start[:16].replace('T',' ')}   {clip.state}\n{clip.title}")
            item.setData(Qt.UserRole, token)
            item.setToolTip(clip.title+"  ·  "+memory.fmt(clip.duration//1000))
            self.files.addItem(item)
            if selected == clip.uid:
                self.files.setCurrentItem(item)
        if self.files.currentRow() < 0 and self.clips:
            self.files.setCurrentRow(0)
        self.files.blockSignals(False)
        self.select(self.files.currentItem())
        self.toggle.setText("停止自动转写" if self.tools else "开启本次自动转写")
        self.update_progress()

    def update_progress(self):
        clips = self.clips.values()
        waiting = sum(c.state == "排队中" for c in clips)
        ready = sum(c.state == "待校对" for c in clips)
        status = f"识别中 {int(time.monotonic()-self.started)} 秒" if self.active else ("监听中" if self.tools else "已关闭")
        self.progress.setText(f"{status}   ·   排队 {waiting}   ·   待校对 {ready}   ·   共 {len(clips)} 段")

    def select(self, item):
        clip = self.current = self.clips.get(item.data(Qt.UserRole)) if item else None
        state = clip.state if clip else ""
        editable = state in ("待校对","待转写","失败","已取消","超长")
        self.editor.setReadOnly(not editable)
        text = clip.draft if clip else ""
        if self.editor.toPlainText() != text:
            self.editor.blockSignals(True)
            self.editor.setPlainText(text)
            self.editor.blockSignals(False)
        self.save.setEnabled(editable)
        self.segment_button.setEnabled(bool(clip and clip.duration<=audio_segments.MAX_MS
                                            and state!="识别中"))
        self.retry.setEnabled(state in ("失败","已取消"))
        self.cancel.setEnabled(state in ("排队中","识别中"))
        if clip:
            self.message.setText(clip.reason or ("已保存，可在笔记页编辑。" if state == "已保存" else "请校对人名、数字和时间。保存不会修改原件。"))
        else:
            self.message.setText("暂无已接收录音。在「设备同步」中允许并接收原件后刷新。")

    def open_cue_search(self):
        if (self.cue_search_board is not None or self.tabs.currentWidget() is not self.audio or
                not windows.unlocked() or getattr(self.host,"blocked",False)):
            return
        from audio_review_page import CueSearchBoard
        generation=self.generation
        dialog=self.cue_search_board=CueSearchBoard(
            self,self.host,lambda:self.generation==generation and self.tabs.currentWidget() is self.audio)
        try:
            dialog.exec()
        finally:
            self.cue_search_board=None
            dialog.deleteLater()

    def open_review_board(self):
        if self.review_board is not None or not windows.unlocked() or getattr(self.host,"blocked",False):
            return
        from audio_review_page import ReviewBoard
        generation=self.generation
        self.reload()
        d=self.review_board=ReviewBoard(self,self.host,lambda:{c.uid:c for c in self.clips.values()
                              if c.state=="待校对"},lambda:self.generation==generation,lambda:bool(self.tools))
        try:
            d.exec()
        finally:
            self.review_board=None
            d.deleteLater()
        if self.generation==generation:
            self.scanned=-1
            self.reload()
            for clip in self.clips.values():
                src=audio_segments.source(self.host.store.db,(clip.uid,))
                if src and audio_segments.version(self.host.store.db,src):
                    clip.state,clip.reason="已保存片段","已保存分段版本；普通转写笔记独立保留。"
            self.draw()

    def open_segments(self):
        clip=self.current
        if not clip or self.active is clip or not windows.unlocked():
            return
        src=audio_segments.source(self.host.store.db,(clip.uid,))
        if src is None or src.revision!=clip.source_revision:
            self.message.setText("缺少有效的原件、关联版本或录音超过 30 分钟。")
            return
        if not segment_page._file_available(self.media,src):
            self.message.setText("本机加密原件不可用；请重新接收后重试。")
            return
        generation=self.generation
        if not self.host.confirm("本次录音校对授权","读取已保存片段文字与原件？关闭或撤权时清空。") or (
                generation!=self.generation or self.current is not clip or not windows.unlocked()):
            return
        try:
            segment_page._original(self.media,src)
        except (OSError,ValueError):
            self.message.setText("原件校验失败，请重新接收。")
            return
        dialog=self.segment_dialog=segment_page.SegmentEditor(
            self,self.host,src,clip.segments,lambda:self.generation==generation and self.current is clip)
        try:
            dialog.exec()
        finally:
            self.segment_dialog=None
            dialog.deleteLater()
        if generation==self.generation and audio_segments.get(self.host.store.db,src):
            clip.state,clip.reason="已保存片段","已保存分段版本；普通转写笔记独立保留。"
            self.draw()

    def edit(self):
        if self.current and not self.editor.isReadOnly():
            self.current.draft = self.editor.toPlainText()

    @staticmethod
    def note_title(clip):
        return "录音 "+clip.digest[:10]+" · "+clip.title[:80]

    def save_clip(self):
        clip = self.current
        if not clip or self.editor.isReadOnly():
            return
        if not self.media.link(clip.uid):
            self.reload()
            self.message.setText("录音已删除或超出保留期。")
            return
        error = self.persist(self.note_title(clip), clip.draft.strip(), hub.instant(clip.start))
        if error:
            self.message.setText(error)
            return
        clip.state, clip.reason = "已保存", ""
        self.draw()

    def toggle_queue(self):
        if self.tools:
            self.stop()
            return
        version = self.generation
        python, model = recording_review.local_tools(self)
        if not python:
            self.message.setText("请安装 Python 3.12、openai-whisper 和 PyAV。")
            return
        if not model or version != self.generation:
            return
        if not self.host.confirm("本次自动转写", "本次将解密并逐段识别已有及新接收的待转写录音。"
                                 "请确认本机 Python、PyAV 与 Whisper 可信。\n"+python+"\n仅在本机处理，锁屏停止。继续？"):
            return
        if version != self.generation or not windows.unlocked():
            self.message.setText("会话不可用，请解锁后重试。")
            return
        self.reload()
        self.tools = python, model
        for clip in self.clips.values():
            if clip.state == "待转写" and not clip.draft.strip():
                clip.state = "排队中"
        self.scan.start(1500)
        self.draw()
        self.tick()

    def tick(self):
        if not self.tools:
            return
        if not windows.unlocked():
            self.lock()
            return
        self.reload()
        self.update_progress()
        if self.active:
            if time.monotonic()-self.started > 900:
                self.active.state, self.active.reason = "失败", "识别超过 15 分钟，请重试。"
                self.abort()
                self.draw()
            return
        clip = next((c for c in self.clips.values() if c.state == "排队中"), None)
        if not clip:
            return
        try:
            raw = self.media.read(clip.digest)
        except (OSError, ValueError):
            clip.state, clip.reason = "失败", "加密原件缺失或损坏，请重新接收后重试。"
            self.draw()
            return
        self.active, clip.state = clip, "识别中"
        self.started = time.monotonic()
        self.draw()
        process = self.process = QProcess(self)
        process.setStandardErrorFile(QProcess.nullDevice())
        process.finished.connect(lambda code, status: self.complete(process, code))
        process.errorOccurred.connect(lambda error: self.complete(process, -1)
                                     if error == QProcess.FailedToStart else None)
        python, model = self.tools
        process.start(python, ["-I", "-c", recording_review.WORKER, str(model)])
        if process is self.process:
            process.write(raw)
            process.closeWriteChannel()

    def complete(self, process, code):
        if process is not self.process:
            return
        clip = self.active
        self.process = self.active = None
        raw = bytes(process.readAllStandardOutput())
        dispose_process(process)
        draft, segments = recording_review.parse_result(raw,clip.duration)
        if not windows.unlocked():
            self.lock()
            return
        src=audio_segments.source(self.host.store.db,(clip.uid,))
        if src is None or src.revision!=clip.source_revision:
            self.reload()
            return
        if code == 0 and draft:
            clip.state, clip.draft, clip.segments, clip.reason = "待校对", draft, segments, ""
        else:
            clip.state = "失败"
            clip.reason = ("模型校验失败，请停止并重新选择官方多语言 tiny.pt。" if code == 3
                           else "未识别出文字。请检查 Python、Whisper、PyAV 和录音后重试。")
        self.draw()

    def abort(self):
        process = self.process
        self.process = self.active = None
        if process:
            dispose_process(process)

    def cancel_clip(self):
        if self.current is self.active:
            self.abort()
        self.current.state = "已取消"
        self.draw()

    def retry_clip(self):
        if self.current.draft.strip():
            self.message.setText("请先保存或清空手动输入的草稿。")
            return
        self.current.state, self.current.reason = "排队中" if self.tools else "待转写", ""
        self.draw()
        if not self.tools:
            self.toggle_queue()

    def busy(self):
        return (self.active is not None or (self.dialog is not None and self.dialog.job is not None)
                or self.evidence_report.busy())

    def stop(self):
        if self.cue_search_board is not None:
            self.cue_search_board.reject()
        if self.review_board is not None:
            self.review_board.reject()
        if self.segment_dialog is not None:
            self.segment_dialog.reject()
        segment_page.close_scoped(self.host)
        self.evidence_report.lock()
        self.event_memory.lock()
        self.tasks.lock()
        self.cross_review.lock()
        self.entities.lock()
        self.knowledge.lock()
        self.scan.stop()
        self.tools = None
        self.abort()
        for clip in self.clips.values():
            if clip.state in ("排队中", "识别中"):
                clip.state = "待转写"
        self.draw()
        if self.dialog:
            self.dialog.cancel_request()
            self.dialog.key.clear()
            self.dialog.invalidate()
            self.dialog.reject()
            self.dialog = None

    def lock(self):
        self.generation += 1
        self.scanned = -1
        self.clips.clear()
        self.stop()
        self.reset_daily()
        self.topic.clear()
        self.reset_period()
