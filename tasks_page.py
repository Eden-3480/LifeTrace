"""Local, explicitly confirmed task/decision UI. No model requests."""
from datetime import date
import sqlite3

from PySide6.QtCore import QDate, Qt, QSignalBlocker
from PySide6.QtWidgets import (
    QWidget, QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel,
    QLineEdit, QPlainTextEdit, QDateEdit, QListWidget, QListWidgetItem,
    QComboBox, QCheckBox, QPushButton, QSplitter, QTabWidget,
)

import knowledge as kb
import memory_tasks as tasks
import cross_review as review


def button(name, slot):
    b=QPushButton(name)
    b.clicked.connect(lambda:slot())
    return b


def line(*widgets):
    layout=QHBoxLayout()
    for w in widgets:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def label(text=""):
    w=QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(True)
    return w


def reader():
    w=QPlainTextEdit()
    w.setReadOnly(True)
    return w


def date_field(day):
    w=QDateEdit(day)
    w.setDisplayFormat("yyyy-MM-dd")
    w.setCalendarPopup(True)
    w.setMaximumDate(QDate.currentDate())
    return w


def day_value(field):
    return field.date().toPython().isoformat()


class SourcePicker(QDialog):
    def __init__(self, parent, db):
        super().__init__(parent)
        self.db=db
        self.hits=[]
        self.refs=()
        self.setWindowTitle("选择本机原始来源")
        self.resize(650,470)
        layout=QVBoxLayout(self)
        self.question=QLineEdit()
        self.question.setMaxLength(240)
        self.question.setPlaceholderText("输入日期与关键词，例如 2025年 #星桥")
        self.sources={}
        for kind in ("notes","local","archive","phone","audio"):
            w=QCheckBox(kb.SOURCES[kind])
            w.setChecked(kind=="notes")
            w.toggled.connect(self.clear_results)
            self.sources[kind]=w
        self.question.textChanged.connect(self.clear_results)
        self.question.returnPressed.connect(self.search)
        layout.addLayout(line(self.question,button("查找",self.search)))
        layout.addLayout(line(*self.sources.values(),None))
        layout.addWidget(label("仅在本机查找；录音默认不选，不自动推导任务。可选择核对后的来源作为引用。"))
        self.results=QListWidget()
        self.results.currentRowChanged.connect(self.show_source)
        self.detail=reader()
        split=QSplitter()
        split.addWidget(self.results)
        split.addWidget(self.detail)
        layout.addWidget(split,1)
        self.status=label()
        self.pick=button("加入此来源",self.select)
        self.pick.setEnabled(False)
        layout.addLayout(line(self.status,None,button("取消",self.reject),self.pick))

    def clear_results(self,*_):
        self.hits=[]
        self.results.clear()
        self.detail.clear()
        self.status.clear()
        self.pick.setEnabled(False)

    def search(self):
        self.clear_results()
        sources={k for k,w in self.sources.items() if w.isChecked()}
        try:
            result=kb.search(self.db,self.question.text(),sources)
            self.hits=result.hits
        except (ValueError,sqlite3.Error) as err:
            self.status.setText(str(err) if isinstance(err,ValueError) else "无法查找来源。")
            return
        for hit in self.hits:
            self.results.addItem(f"{hit.day} {kb.SOURCES[hit.kind]} · {hit.title}")
        self.status.setText(f"列出 {len(self.hits)} 条可核对记录。")
        if self.hits:
            self.results.setCurrentRow(0)

    def show_source(self,row):
        if not 0<=row<len(self.hits):
            self.detail.clear()
            self.pick.setEnabled(False)
            return
        text=self.hits[row].read(self.db)
        self.detail.setPlainText(text or "来源已修改或删除。")
        self.pick.setEnabled(bool(text))

    def select(self):
        n=self.results.currentRow()
        if not 0<=n<len(self.hits):
            return
        try:
            self.refs=(tasks.reference(self.db,self.hits[n]),)
        except (ValueError,sqlite3.Error):
            self.status.setText("来源已修改或删除，请重新查找。")
            self.pick.setEnabled(False)
            return
        self.accept()

    def lock(self):
        self.question.clear()
        self.clear_results()
        self.refs=()
        self.reject()


class Editor(QDialog):
    def __init__(self,parent,db,kind,task=None):
        super().__init__(parent)
        self.db=db
        self.kind=kind
        self.picker=None
        self.value=None
        self.segment_origin=task.draft.segment_origin if task else None
        self.refs=list(task.draft.refs if task else ())
        self.setWindowTitle(("修订" if task else "新建")+tasks.KINDS[kind])
        self.resize(600,440)
        root=QVBoxLayout(self)
        form=QFormLayout()
        self.day=date_field(QDate.fromString(task.day,"yyyy-MM-dd") if task else QDate.currentDate())
        self.day.setEnabled(task is None)
        self.title=QLineEdit(task.draft.title if task else "")
        self.title.setMaxLength(100)
        self.project=QLineEdit(task.draft.project if task else "")
        self.project.setMaxLength(80)
        self.people=QLineEdit("、".join(task.draft.people) if task else "")
        self.people.setMaxLength(510)
        self.people.setPlaceholderText("手工填写，使用顿号分隔")
        self.detail=QPlainTextEdit(task.draft.detail if task else "")
        form.addRow("记录日期",self.day)
        form.addRow("标题",self.title)
        form.addRow("关联项目",self.project)
        form.addRow("关联人物",self.people)
        form.addRow("用户填写内容",self.detail)
        root.addLayout(form)
        self.sources=QListWidget()
        self.sources.setMaximumHeight(90)
        root.addWidget(self.sources)
        add=button("选择来源…",self.add_source);remove=button("移除选中来源",self.remove_source)
        add.setEnabled(self.segment_origin is None);remove.setEnabled(self.segment_origin is None)
        root.addLayout(line(add,remove,None))
        self.notice=label("只有确认后才保存；允许无来源的手工记录，不由系统猜测。")
        root.addWidget(self.notice)
        root.addLayout(line(None,button("取消",self.reject),button("继续核对",self.ready)))
        self.render_sources()

    def render_sources(self):
        self.sources.clear()
        for ref in self.refs:
            if self.segment_origin is not None:
                self.sources.addItem("录音 · 已确认片段项目来源（不可改绑）")
                continue
            resolved=tasks.resolve(self.db,ref)
            self.sources.addItem(f"{review.LABELS[ref.kind]} · {resolved.item.title if resolved.item else resolved.status}")

    def add_source(self):
        if self.segment_origin is not None:return
        if len(self.refs)>=tasks.MAX_REFS:
            self.notice.setText("最多 12 项来源。")
            return
        d=self.picker=SourcePicker(self,self.db)
        accepted=d.exec()
        refs=d.refs
        self.picker=None
        d.deleteLater()
        if accepted==QDialog.Accepted:
            self.refs.extend(r for r in refs if (r.kind,r.key) not in {(s.kind,s.key) for s in self.refs})
            self.render_sources()

    def remove_source(self):
        if self.segment_origin is not None:return
        i=self.sources.currentRow()
        if 0<=i<len(self.refs):
            self.refs.pop(i)
            self.render_sources()

    def ready(self):
        try:
            people=tuple(v.strip() for v in self.people.text().replace("，","、").replace(",","、").split("、") if v.strip())
            self.value=tasks.clean(tasks.Draft(self.title.text(),self.detail.toPlainText(),
                                                self.project.text(),people,tuple(self.refs)))
        except (ValueError,TypeError,AttributeError) as err:
            self.notice.setText(str(err))
            return
        self.accept()

    def lock(self):
        if self.picker:
            self.picker.lock()
        self.value=None
        self.refs.clear()
        self.title.clear()
        self.detail.clear()
        self.project.clear()
        self.people.clear()
        self.sources.clear()
        self.reject()


class TasksPage(QWidget):
    def __init__(self,host):
        super().__init__()
        self.host=host
        self.dialog=None
        self.generation=0
        self.page=0
        self.current=None
        self.version=None
        self.history_items=()
        root=QVBoxLayout(self)
        self.first=date_field(QDate.currentDate().addDays(-29))
        self.last=date_field(QDate.currentDate())
        self.keyword=QLineEdit()
        self.keyword.setMaxLength(120)
        self.keyword.setPlaceholderText("标题、项目、人物或内容")
        self.kind=QComboBox()
        self.kind.addItem("全部类别","")
        for key,name in tasks.KINDS.items():
            self.kind.addItem(name,key)
        self.state=QComboBox()
        self.state.addItem("全部状态","")
        for values in tasks.STATES.values():
            for key,name in values.items():
                self.state.addItem(name,key)
        root.addLayout(line(self.first,label("至"),self.last,self.keyword,button("查找",self.search)))
        self.prev=button("上一页",lambda:self.search(self.page-1))
        self.next=button("下一页",lambda:self.search(self.page+1))
        root.addLayout(line(self.kind,self.state,None,self.prev,self.next))
        self.notice=label("手工确认待办或决定；自动生成草稿不会写入此处。")
        root.addWidget(self.notice)
        self.results=QListWidget()
        self.results.setAccessibleName("用户确认待办与决定")
        self.results.currentRowChanged.connect(self.open_current)
        self.detail=reader()
        self.sources=QListWidget()
        self.sources.setAccessibleName("当前版本的来源")
        self.sources.setMaximumHeight(90)
        self.sources.currentRowChanged.connect(self.show_source)
        self.original=reader()
        self.original.setAccessibleName("当前版本来源原文")
        self.versions=QComboBox()
        self.versions.setAccessibleName("已确认的历史版本")
        self.versions.currentIndexChanged.connect(self.show_version)
        self.history_detail=reader()
        self.history_detail.setMinimumHeight(64)
        self.history_detail.setAccessibleName("选中版本的状态与正文")
        self.history_sources=QComboBox()
        self.history_sources.setAccessibleName("选中历史版本的来源")
        self.history_sources.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.history_sources.setMinimumContentsLength(12)
        self.history_sources.currentIndexChanged.connect(self.show_history_source)
        self.history_original=reader()
        self.history_original.setMinimumHeight(64)
        self.history_original.setAccessibleName("选中历史版本的来源原文")
        right=QTabWidget()
        right.addTab(self.detail,"当前状态")
        evidence=QWidget()
        el=QVBoxLayout(evidence)
        el.addWidget(self.sources)
        el.addWidget(self.original,1)
        right.addTab(evidence,"来源核对")
        old=QWidget()
        ol=QVBoxLayout(old)
        ol.addWidget(self.versions)
        history=QSplitter(Qt.Vertical)
        history.addWidget(self.history_detail)
        history_evidence=QWidget()
        hl=QVBoxLayout(history_evidence)
        hl.setContentsMargins(0,0,0,0)
        hl.addWidget(self.history_sources)
        hl.addWidget(self.history_original)
        history.addWidget(history_evidence)
        history.setChildrenCollapsible(False)
        history.setSizes([150,115])
        ol.addWidget(history,1)
        right.addTab(old,"变更历史")
        self.tabs=right
        split=QSplitter()
        split.addWidget(self.results)
        split.addWidget(right)
        split.setSizes([280,520])
        root.addWidget(split,1)
        self.edit=button("修订",self.revise)
        self.state_change=button("改变状态",self.transition)
        root.addLayout(line(button("新建待办",lambda:self.create("task")),
                            button("新建决定",lambda:self.create("decision")),None,self.edit,self.state_change))
        self.keyword.returnPressed.connect(self.search)
        self.keyword.textChanged.connect(self.reset)
        self.first.dateChanged.connect(self.reset)
        self.last.dateChanged.connect(self.reset)
        self.kind.currentIndexChanged.connect(self.reset)
        self.state.currentIndexChanged.connect(self.reset)
        self.reset()

    def db(self):
        return self.host.store.db

    def reset(self,*_):
        self.generation+=1
        with QSignalBlocker(self.results):
            self.results.clear()
        self.page=0
        self.prev.setEnabled(False)
        self.next.setEnabled(False)
        self._clear_current()

    def _clear_current(self):
        self.current=None
        self.version=None
        self.detail.clear()
        self.original.clear()
        with QSignalBlocker(self.sources),QSignalBlocker(self.versions):
            self.sources.clear()
            self.versions.clear()
        self.history_items=()
        self.show_version(-1)
        self.edit.setEnabled(False)
        self.state_change.setEnabled(False)

    def lock(self):
        if self.dialog:
            self.dialog.lock()
        self.keyword.clear()
        self.reset()
        self.notice.setText("已清除查询、原件、历史与草稿。")

    def search(self,page=0,select=None):
        self.reset()
        try:
            views=tasks.search(self.db(),day_value(self.first),day_value(self.last),self.keyword.text(),
                               kind=self.kind.currentData(),state=self.state.currentData(),page=page)
        except (ValueError,sqlite3.Error) as err:
            self.notice.setText(str(err) if isinstance(err,ValueError) else "无法查找记录。")
            return
        self.page=page
        self.prev.setEnabled(page>0)
        self.next.setEnabled(len(views)>tasks.PAGE_SIZE)
        self.notice.setText(f"第 {page+1} 页 · 确认状态与原件分开；源记录失效不自动改变状态。")
        chosen=0
        for i,v in enumerate(views[:tasks.PAGE_SIZE]):
            caption=tasks.STATES[v.task.kind][v.task.state] if v.task else "仅快照"
            item=QListWidgetItem(f"{v.day} · {caption}\n{v.title.removeprefix(tasks.PREFIX)}")
            item.setData(Qt.UserRole,v.uid)
            self.results.addItem(item)
            if v.uid==select:
                chosen=i
        if views:
            self.results.setCurrentRow(chosen)

    def open_current(self,row):
        self._clear_current()
        item=self.results.item(row)
        if item is None:
            return
        view=tasks.load(self.db(),item.data(Qt.UserRole))
        if view is None:
            self.notice.setText("记录已删除，请重新查找。")
            return
        self.current=view
        self.version=self.db().total_changes
        self.detail.setPlainText(view.body)
        if not view.task:
            self.notice.setText(view.status)
            return
        task=view.task
        self.edit.setEnabled(True)
        self.state_change.setEnabled(True)
        target=("done" if task.state=="open" else "open" if task.state=="done" else
                "superseded" if task.state=="active" else "active")
        self.state_change.setText({"done":"完成待办","open":"重新打开","superseded":"标记决定被取代","active":"恢复现行决定"}[target])
        for ref in task.draft.refs:
            self.sources.addItem(self.source_label(ref,task.draft))
        try:
            self.history_items=tasks.history(self.db(),task.uid)
        except ValueError as err:
            self.edit.setEnabled(False)
            self.state_change.setEnabled(False)
            self.notice.setText(str(err))
            return
        for h in self.history_items:
            self.versions.addItem(f"v{h.sequence} · {h.action} · {h.stamp[:19].replace('T',' ')}")

    def source_label(self,ref,draft=None):
        if draft is not None and draft.segment_origin is not None:
            from project_relations import current_origin
            valid=not draft.segment_blocked and not ref.blocked and current_origin(self.db(),draft.segment_origin) is not None and tasks.resolve(self.db(),ref).item is not None
            return "录音 · 已确认片段项目来源" if valid else "录音 · 片段项目来源已失效"
        value=tasks.resolve(self.db(),ref)
        title=value.item.title if value.item else value.status
        return f"{review.LABELS[ref.kind]} · {title}"

    def read_source(self,ref,draft=None):
        if draft is not None and draft.segment_origin is not None:
            from project_relations import read_origin
            clip=None if ref.blocked or draft.segment_blocked or tasks.resolve(self.db(),ref).item is None else read_origin(self.db(),draft.segment_origin)
            return "片段项目来源已失效；本机任务快照仍保留。" if clip is None else f"已核对片段\n{clip.start.isoformat()} — {clip.end.isoformat()}\n\n{clip.text or ''}"
        value=tasks.resolve(self.db(),ref)
        if not value.item:
            return value.status
        item=value.item
        return f"{value.status}\n{item.title}\n{item.when(item.start.tzinfo)}\n\n{value.body}"

    def show_source(self,i):
        if self.current and self.current.task and 0<=i<len(self.current.task.draft.refs):
            current=tasks.load(self.db(),self.current.uid)
            if current!=self.current:
                self.open_current(self.results.currentRow())
                return
            self.original.setPlainText(self.read_source(current.task.draft.refs[i],current.task.draft))
        else:
            self.original.clear()

    def show_version(self,i):
        if self.current and self.version!=self.db().total_changes:
            self.reload()
            return
        self.history_detail.clear()
        self.history_original.clear()
        refs=()
        if 0<=i<len(self.history_items) and self.current and self.current.task:
            h=self.history_items[i]
            task=self.current.task
            self.history_detail.setPlainText(tasks.render(tasks.Task(task.uid,task.day,task.kind,h.state,h.sequence,h.draft)))
            refs=h.draft.refs
        with QSignalBlocker(self.history_sources):
            self.history_sources.clear()
            self.history_sources.addItem("选择此版本的来源" if refs else "此版本没有来源")
            for ref in refs:
                self.history_sources.addItem(self.source_label(ref,h.draft))
        self.history_sources.setEnabled(bool(refs))

    def show_history_source(self,index):
        self.history_original.clear()
        version=self.versions.currentIndex()
        if not 0<=version<len(self.history_items) or index<=0:
            return
        if self.version!=self.db().total_changes:
            self.reload()
            return
        ref=self.history_items[version].draft.refs[index-1]
        self.history_original.setPlainText(self.read_source(ref,self.history_items[version].draft))

    def reload(self):
        if self.current and self.version!=self.db().total_changes:
            current=tasks.load(self.db(),self.current.uid)
            if current!=self.current:
                self.open_current(self.results.currentRow())
            else:
                self.version=self.db().total_changes
                if current.task:
                    try:
                        history=tasks.history(self.db(),current.uid)
                    except ValueError as err:
                        self.history_items=()
                        with QSignalBlocker(self.versions):
                            self.versions.clear()
                        self.show_version(-1)
                        self.edit.setEnabled(False)
                        self.state_change.setEnabled(False)
                        self.notice.setText(str(err))
                    else:
                        if history!=self.history_items:
                            self.open_current(self.results.currentRow())
                            return
                self.show_source(self.sources.currentRow())
                if current.task:
                    for i,ref in enumerate(current.task.draft.refs):
                        item=self.sources.item(i)
                        if item:
                            item.setText(self.source_label(ref,current.task.draft))
                    source=self.history_sources.currentIndex()
                    self.show_version(self.versions.currentIndex())
                    if source>0:
                        self.history_sources.setCurrentIndex(source)

    def create(self,kind):
        self._edit(kind,None)

    def revise(self):
        if self.current and self.current.task:
            self._edit(self.current.task.kind,self.current.task)

    def _edit(self,kind,old):
        token=self.generation
        d=self.dialog=Editor(self,self.db(),kind,old)
        accepted=d.exec()
        draft,day=d.value,day_value(d.day)
        self.dialog=None
        d.deleteLater()
        if accepted!=QDialog.Accepted or draft is None or token!=self.generation:
            return
        summary=f"{draft.title}\n原始来源 {len(draft.refs)} 项。\n以用户手工确认的内容写入本机。"
        if not self.host.confirm("确认保存"+tasks.KINDS[kind],summary) or token!=self.generation:
            return
        try:
            task=(tasks.revise(self.host.store,old.uid,old.revision,draft) if old else
                  tasks.create(self.host.store,kind,draft,day))
        except (ValueError,sqlite3.Error,OSError) as err:
            self.notice.setText(str(err) if isinstance(err,ValueError) else "无法确认保存，请检查本机磁盘。")
            return
        self.search(select=task.uid)
        self.notice.setText("已保存用户确认内容；不自动发给任何模型。")

    def transition(self):
        if not self.current or not self.current.task:
            return
        old=self.current.task
        target=("done" if old.state=="open" else "open" if old.state=="done" else
                "superseded" if old.state=="active" else "active")
        token=self.generation
        if not self.host.confirm("确认状态变更",f"{old.draft.title}\n{tasks.STATES[old.kind][old.state]} → {tasks.STATES[old.kind][target]}") or token!=self.generation:
            return
        try:
            task=tasks.transition(self.host.store,old.uid,old.revision,target)
        except (ValueError,sqlite3.Error,OSError) as err:
            self.notice.setText(str(err) if isinstance(err,ValueError) else "状态未确认保存。")
            return
        self.search(select=task.uid)
        self.notice.setText("已记录本次用户确认的状态变更。")
