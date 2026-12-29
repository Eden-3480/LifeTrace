"""An explicit local report workflow; remote enhancement is optional and bounded."""
from datetime import date,timedelta
import queue
import sqlite3
import threading
import time

from PySide6.QtCore import QDate,QTimer
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QCheckBox,QComboBox,
    QDateEdit,QPushButton,QLineEdit,QPlainTextEdit,QSpinBox,QListWidget,QScrollArea)
import assistant_page as ai
import evidence_report as er
import evidence_report_sources as es
import memory_tasks
import review_sources
import windows


def _request(out,url,body,key,report):
    try:
        result=er.validate_response(report,url,ai.request_model(url,body,key,timeout=45))
        out.put(result)
    except Exception:
        out.put(None)


class EvidenceReportPage(QWidget):
    def __init__(self,host):
        super().__init__()
        self.host=host
        self.report=self.pending=self.job=None
        self.generation=0
        self.enhanced=None
        self.watch_revision=None
        self.saved_refs=()
        self.saved_uid=None
        outer=QVBoxLayout(self)
        scroll=QScrollArea()
        scroll.setWidgetResizable(True)
        panel=QWidget()
        scroll.setWidget(panel)
        outer.addWidget(scroll)
        layout=QVBoxLayout(panel)
        def row(*widgets):
            line=QHBoxLayout()
            for w in widgets: line.addWidget(w)
            layout.addLayout(line)
        today=QDate.currentDate()
        self.first=QDateEdit(today)
        self.last=QDateEdit(today)
        for field in (self.first,self.last):
            field.setCalendarPopup(True)
            field.setDisplayFormat("yyyy-MM-dd")
            field.setMinimumDate(QDate(1971,1,1))
            field.setMaximumDate(today)
            field.dateChanged.connect(self.clear)
        self.day=QPushButton("日报（截止当天）")
        self.week=QPushButton("周报（截至所选日近七天）")
        self.day.clicked.connect(lambda:self.first.setDate(self.last.date()))
        self.week.clicked.connect(lambda:self.first.setDate(self.last.date().addDays(-6)))
        row(self.first,self.last,self.day,self.week)
        self.sources={k:QCheckBox(label) for k,label in er.SOURCES.items()}
        self.sources["local"].setChecked(True)
        for field in self.sources.values(): field.toggled.connect(self.clear)
        row(*(v for k,v in self.sources.items() if k not in er.SENSITIVE))
        self.consent={k:QCheckBox("本次允许 "+er.SOURCES[k]) for k in sorted(er.SENSITIVE)}
        for field in self.consent.values(): field.toggled.connect(self.clear)
        row(*(self.sources[k] for k in sorted(er.SENSITIVE)))
        row(*self.consent.values())
        self.generate_button=QPushButton("本地生成")
        self.generate_button.clicked.connect(self.generate)
        self.mode=QComboBox()
        self.mode.addItems([name for name in ai.MODES if name.endswith("问答")])
        self.model=QLineEdit()
        self.key=QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("API Key（仅本次）")
        self.preview_button=QPushButton("模型预览")
        self.send_button=QPushButton("确认发送")
        self.cancel_button=QPushButton("取消 / 撤销本次授权")
        self.preview_button.clicked.connect(self.preview)
        self.send_button.clicked.connect(self.submit)
        self.cancel_button.clicked.connect(self.revoke)
        row(self.generate_button,self.mode,self.model,self.key)
        row(self.preview_button,self.send_button,self.cancel_button)
        self.status=QLabel("仅离线生成；模型须另行确认。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output,3)
        self.citations=QListWidget()
        self.citations.setMaximumHeight(100)
        self.citations.itemClicked.connect(self.pick_reference)
        layout.addWidget(self.citations)
        self.saved=QComboBox()
        self.reload_saved=QPushButton("刷新已存报告")
        self.reload_saved.clicked.connect(self.list_saved)
        self.open_saved=QPushButton("核对已存报告")
        self.open_saved.clicked.connect(self.load_saved)
        row(self.saved,self.reload_saved,self.open_saved)
        self.number=QSpinBox()
        self.number.setRange(1,1)
        self.read_button=QPushButton("回查编号")
        self.read_button.clicked.connect(self.read)
        self.save_button=QPushButton("确认保存报告")
        self.save_button.clicked.connect(self.save)
        self.action=QComboBox()
        self.action.setMinimumWidth(140)
        self.create_button=QPushButton("核对并新建所选待办")
        self.create_button.clicked.connect(self.create)
        row(self.number,self.read_button,self.save_button)
        self.segment_button=QPushButton("核对所选录音片段")
        self.segment_button.clicked.connect(self.open_segments)
        self.number.valueChanged.connect(self.refresh_segment)
        row(self.segment_button)
        row(self.action,self.create_button)
        self.original=QPlainTextEdit()
        self.original.setReadOnly(True)
        layout.addWidget(self.original,2)
        self.mode.currentTextChanged.connect(self.change)
        for field in (self.model,self.key): field.textChanged.connect(self.invalidate_preview)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.watch=QTimer(self)
        self.watch.setInterval(750)
        self.watch.timeout.connect(self.check_visible)
        self.watch.start()
        self.change()
        self.refresh()

    def scope(self):
        return er.Scope(self.first.date().toPython(),self.last.date().toPython(),
                        frozenset(k for k,v in self.sources.items() if v.isChecked()),
                        frozenset(k for k,v in self.consent.items() if v.isChecked()))

    def busy(self):
        return self.job is not None

    def change(self,*_):
        url,model=ai.MODES[self.mode.currentText()]
        self.key.clear()
        self.key.setEnabled(url.startswith("https:"))
        self.model.setText(model)
        self.invalidate_preview()

    def invalidate_preview(self,*_):
        self.pending=None
        self.generation+=1
        if self.report:
            self.output.setPlainText(self.report.text(self.enhanced))
        self.refresh()

    def refresh(self):
        ready=self.report is not None and bool(self.report.records)
        self.send_button.setEnabled(bool(self.pending) and not self.busy())
        self.preview_button.setEnabled(ready and not self.busy())
        self.save_button.setEnabled(ready and not self.pending)
        self.create_button.setEnabled(ready and self.action.count()>0 and not self.pending)
        self.read_button.setEnabled(ready or bool(self.saved_refs))
        self.refresh_segment()

    def selected_reference(self):
        index=self.number.value()-1
        refs=self.saved_refs if self.saved_refs else tuple(x.ref for x in self.report.records) if self.report else ()
        return refs[index] if 0<=index<len(refs) else None

    def refresh_segment(self,*_):
        ref=self.selected_reference()
        self.segment_button.setEnabled(bool(ref and ref.kind=="audio" and not ref.blocked
            and self.sources["audio"].isChecked() and self.consent["audio"].isChecked()))

    def clear(self,*_):
        from segment_page import close_scoped
        close_scoped(self.host)
        self.generation+=1
        self.pending=self.report=self.enhanced=None
        self.watch_revision=None
        self.saved_refs=()
        self.saved_uid=None
        self.citations.clear()
        self.saved.clear()
        self.output.clear()
        self.original.clear()
        self.action.clear()
        self.refresh()

    def revoke(self):
        self.lock()
        self.status.setText("已撤销本次授权；已发送请求无法撤回，结果不再采用。")

    def lock(self):
        for k,v in self.consent.items():
            v.setChecked(False)
            self.sources[k].setChecked(False)
        self.key.clear()
        self.clear()

    def showEvent(self,event):
        super().showEvent(event)
        self.watch_revision=None
        self.check_visible()

    def hideEvent(self,event):
        from segment_page import close_scoped
        close_scoped(self.host)
        super().hideEvent(event)

    def check_visible(self):
        # Foreground capture and other pages may update the same database while
        # a report is open. Do not leave old evidence visible until the next click.
        if not self.isVisible():return
        if (self.report or self.saved_refs) and not windows.unlocked():
            self.lock()
            return
        if self.watch_revision==self.host.store.db.total_changes:return
        self.watch_revision=self.host.store.db.total_changes
        if self.report:
            self.valid()
        elif self.saved_refs:
            if not windows.unlocked():
                self.lock()
                return
            try:
                if es.refs(self.host.store.db,self.saved_uid,self.scope())!=self.saved_refs:
                    self.clear()
                    return
                if any(er.read_reference(self.host.store.db,ref,self.scope()) is None for ref in self.saved_refs):
                    self.original.clear()
                    self.status.setText("部分原始来源已失效；请重新核对。")
            except (ValueError,sqlite3.Error,OSError):
                self.clear()

    def valid(self):
        if not windows.unlocked():
            self.lock()
            return False
        try:
            if self.report and self.report.valid(self.host.store.db,self.scope()):
                return True
        except (ValueError,OSError,sqlite3.Error):
            pass
        self.clear()
        self.status.setText("来源已修改、删除或授权已变化，请重新生成。")
        return False

    def generate(self):
        self.clear()
        if not windows.unlocked():
            return self.lock()
        try:
            self.report=er.build(self.host.store.db,self.scope())
        except (ValueError,OSError,sqlite3.Error) as ex:
            self.status.setText(str(ex) if isinstance(ex,ValueError) else "读取失败，请重试。")
            return
        self.output.setPlainText(self.report.text())
        self.number.setRange(1,max(1,len(self.report.records)))
        for n,r in enumerate(self.report.records[:120],1):
            self.citations.addItem(f"[{n}] {r.when} {er.SOURCES[r.ref.kind]} {r.title}")
        for n,kind,quote in self.report.candidates:
            if kind=="待办候选":
                self.action.addItem(f"[{n}] {quote}",(n,quote))
        self.status.setText("本地已生成 · 无模型请求。")
        self.refresh()

    def preview(self):
        if self.busy() or not self.valid(): return
        url,_=ai.MODES[self.mode.currentText()]
        if url.startswith("https:") and not self.key.text().strip():
            self.status.setText("请提供本次云端密钥。")
            return
        try:
            raw=er.proposal(self.report,url,self.model.text())
        except ValueError as e:
            self.status.setText(str(e))
            return
        self.pending=(url,raw)
        self.output.setPlainText(raw.decode("utf-8"))
        self.status.setText("目标："+url+"；仅发送已授权的预览内容，云端可能计费。")
        self.refresh()

    def submit(self):
        if self.busy() or not self.pending or not self.valid(): return
        url,raw=self.pending
        generation=self.generation
        if not self.host.confirm("确认模型请求",f"向 {url} 发送预览的 {len(raw)} 字节？") or generation!=self.generation or not self.valid():
            self.invalidate_preview()
            return
        key=self.key.text().strip() if url.startswith("https:") else ""
        self.key.clear()
        generation=self.generation
        self.pending=None
        out=queue.Queue()
        worker=threading.Thread(target=_request,args=(out,url,raw,key,self.report),daemon=True)
        self.job=(out,generation,time.monotonic()+60,worker)
        worker.start()
        self.status.setText("正在请求，不自动切换供应商。")
        self.timer.start(100)
        self.refresh()

    def poll(self):
        if not self.job:return
        out,generation,deadline,worker=self.job
        try:
            result=out.get_nowait()
        except queue.Empty:
            if worker.is_alive():
                if time.monotonic()>=deadline and generation==self.generation:
                    self.generation+=1
                    self.status.setText("模型等待超时，已停止采用结果。")
                return
            result=None
        self.job=None
        self.timer.stop()
        if generation==self.generation and self.valid():
            if result is not None:
                self.enhanced=result
                self.output.setPlainText(self.report.text(result))
                self.status.setText("模型排序及逐字证据通过核验；事实仍由本地生成。")
            else:
                self.output.setPlainText(self.report.text(self.enhanced))
                self.status.setText("模型超时、失败或证据核验未通过；本地报告可继续使用。")
        self.refresh()

    def pick_reference(self,item):
        self.number.setValue(self.citations.row(item)+1)
        self.read()

    def list_saved(self):
        self.saved.clear()
        if not windows.unlocked(): return self.lock()
        scope=self.scope()
        try: scope.check()
        except ValueError: return
        for uid,title in self.host.store.db.execute("SELECT id,title FROM notes WHERE title LIKE ? AND day=? ORDER BY stamp DESC LIMIT 100",(es.PREFIX+"%",scope.last.isoformat())):
            if es.refs(self.host.store.db,uid,scope): self.saved.addItem(title,uid)

    def load_saved(self):
        uid=self.saved.currentData()
        if not uid or not windows.unlocked():return
        scope=self.scope()
        try: refs=es.refs(self.host.store.db,uid,scope)
        except (ValueError,sqlite3.Error): refs=()
        self.clear()
        if not refs:
            self.status.setText("引用索引或授权不匹配。")
            return
        self.saved_refs=refs
        self.saved_uid=uid
        self.number.setRange(1,len(refs))
        for n,r in enumerate(refs,1): self.citations.addItem(f"[{n}] {er.SOURCES[r.kind]}")
        self.output.setPlainText("已存报告：请点击编号核对当前授权下的原始证据；保存正文可在笔记中查看。")
        self.refresh()

    def read(self):
        if self.saved_refs:
            if not windows.unlocked():return self.lock()
            try:
                if es.refs(self.host.store.db,self.saved_uid,self.scope())!=self.saved_refs:return self.clear()
            except (ValueError,sqlite3.Error):return self.clear()
            ref=self.saved_refs[self.number.value()-1]
            if ref.kind not in self.scope().kinds:return self.clear()
            content=er.read_reference(self.host.store.db,ref,self.scope())
            self.original.setPlainText(content if content is not None else "来源已失效。")
            return
        if self.valid():
            content=self.report.read(self.host.store.db,self.number.value(),self.scope())
            self.original.setPlainText(content if content is not None else "来源已失效。")

    def open_segments(self):
        if not self.segment_button.isEnabled() or not windows.unlocked():
            return
        ref=self.selected_reference()
        report, saved_refs, saved_uid, generation=self.report,self.saved_refs,self.saved_uid,self.generation
        scope=self.scope()
        db=self.host.store.db
        bounds=(er.boundary(scope.first,scope.zone), er.boundary(scope.last+timedelta(days=1),scope.zone))
        def allowed():
            try:
                if (not windows.unlocked() or getattr(self.host,"blocked",False) or self.scope()!=scope
                        or "audio" not in scope.kinds or "audio" not in scope.sensitive or ref.blocked
                        or self.generation!=generation or self.host.store.db is not db
                        or self.selected_reference()!=ref or self.report is not report):
                    return False
                if saved_refs and (self.saved_uid!=saved_uid or self.saved_refs!=saved_refs or
                        es.refs(db,saved_uid,scope)!=saved_refs):
                    return False
                return er.read_reference(db,ref,scope) is not None
            except (ValueError,OSError,sqlite3.Error,RuntimeError):
                return False
        if allowed():
            from segment_page import open_scoped
            open_scoped(self,self.host,ref.key,*bounds,allowed)

    def save(self):
        if self.pending or not self.valid():return
        generation=self.generation
        body=self.report.text(self.enhanced)
        if not self.host.confirm("保存报告","将当前已核对的报告保存为本地笔记快照？") or generation!=self.generation or not self.valid(): return
        try:
            es.save(self.host.store,self.report,self.scope(),body)
            self.status.setText("报告及引用已保存为本地快照。")
        except (ValueError,OSError,sqlite3.Error) as e:
            self.status.setText(str(e) if isinstance(e,ValueError) else "不能确认保存，请检查磁盘。")

    def create(self):
        if self.pending or not self.valid():return
        selected=self.action.currentData()
        if not selected:return
        n,quote=selected
        ref=self.report.records[n-1].ref
        db=self.host.store.db
        generation=self.generation
        try:
            existing=memory_tasks.report_task(db,ref,quote)
            if existing:
                self.existing_task(existing)
                return
            original=self.report.read(db,n,self.scope())
            if original is None:
                self.valid()
                return
            self.number.setValue(n)
            self.original.setPlainText(original)
            if not self.host.confirm("核对待办建议",quote+"\n请核对页面下方显示的原件。"):return
            if generation!=self.generation or not self.valid():return
            if not self.host.confirm("确认新建待办",quote) or generation!=self.generation or not self.valid():return
            result,created=memory_tasks.create_report_task(self.host.store,ref,quote)
            if created:
                self.status.setText("待办已保存，未自动确认决定。")
            else:
                self.existing_task(result)
        except (ValueError,OSError,sqlite3.Error) as e:
            self.status.setText(str(e) if isinstance(e,ValueError) else "无法确认待办保存。")

    def existing_task(self, view):
        state=memory_tasks.STATES["task"][view.task.state] if view.task else "仅快照"
        self.status.setText(f"此建议已有待办（{view.day} · {state}），未重复新建。"
                            "请到「数字记忆 → 待办与决策」按记录日期回查。")
