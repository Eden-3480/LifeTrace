"""Review candidate labels and explore locally confirmed links."""
from datetime import date, timedelta
import sqlite3

from PySide6.QtCore import Qt, QRectF, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget)

import entities as ent
import knowledge as kb
from chart_theme import color as ink


def row(*items):
    box=QHBoxLayout()
    for item in items:
        box.addWidget(item)
    return box


def button(text,fn,primary=False):
    b=QPushButton(text)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(lambda:fn())
    return b


def hint(text):
    label=QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setObjectName("hint")
    label.setWordWrap(True)
    return label


class Graph(QWidget):
    selected=Signal(object)

    def __init__(self):
        super().__init__()
        self.center=None
        self.connections=[]
        self.targets=[]
        self.setMinimumSize(320,164)
        self.setAccessibleName("同条记录关联图。也可从上方下拉框选择关联。")

    def draw(self,center,rows):
        self.center=center
        self.connections=ent.neighbors(rows,center).most_common(6)
        self.targets=[]
        self.update()

    def paintEvent(self,event):
        self.targets=[]
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(),ink(self,"surface"))
            p.setPen(ink(self,"muted"))
            if not self.center or not self.connections:
                p.drawText(self.rect(),Qt.AlignCenter,"同一记录确认两项后即可查看关系图。")
                return
            width,height=self.width(),self.height()
            box_width=min(155,width*.29)
            box_height=min(54,height*.26)
            def box(x,y):
                return QRectF(width*x-box_width/2,height*y-box_height/2,box_width,box_height)
            origin=box(.5,.5)
            colors={"人物":"person","项目":"project","地点":"location","待办":"task"}
            n=len(self.connections)
            p.setPen(QPen(ink(self,"grid"),1.6))
            for i,(key,count) in enumerate(self.connections):
                side=i%2
                height_count=(n+1-side)//2
                area=box(.175 if not side else .825,(i//2+.5)/height_count)
                self.targets.append((area,key,count))
                p.drawLine(origin.center(),area.center())
            for area,key,count in [*self.targets,(origin,self.center,0)]:
                kind,name=key
                p.setPen(Qt.NoPen)
                p.setBrush(ink(self,colors[kind]) if count else QColor("#11695e"))
                p.drawRoundedRect(area,9,9)
                title=p.fontMetrics().elidedText(name,Qt.ElideRight,int(area.width()-8))
                p.setPen(ink(self,"text") if count else QColor("white"))
                text=kind+(f" · {count} 条" if count else "")+"\n"+title
                p.drawText(area,Qt.AlignCenter,text)

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.LeftButton:
            for area,key,_ in self.targets:
                if area.contains(event.position()):
                    self.selected.emit(key)
                    break


class EntitiesPage(QWidget):
    changed=Signal()

    def __init__(self,window):
        super().__init__()
        self.host=window
        self.sample=self.modal=None
        self.scoped=None
        self.version=-1
        self.rows=[]
        self.filtered=[]
        self.current=None
        self.totals={}
        self.loaded=False
        layout=QVBoxLayout(self)
        self.days=QComboBox()
        for n in (30,7,90,365,3650):
            self.days.addItem(f"近 {n} 天",n)
        self.scope=QComboBox()
        self.scope.addItem("笔记与电脑",("notes","local","archive"))
        for k,label in kb.SOURCES.items():
            self.scope.addItem(label,(k,))
        self.query=QLineEdit()
        self.query.setPlaceholderText("关键词、姓名或项目")
        self.query.setMaxLength(64)
        self.query.setClearButtonEnabled(True)
        self.demo=QCheckBox("示例")
        layout.addLayout(row(self.days,self.scope,self.query,self.demo,button("查找记录",self.scan,True)))

        self.subject=QComboBox()
        self.subject.setMinimumContentsLength(14)
        self.subject.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.rename=button("改名或合并",self.merge)
        self.switch=button("关系图",self.toggle)
        layout.addLayout(row(self.subject,self.rename,self.switch,button("关系核对与趋势",self.open_scoped)))
        self.status=hint("")
        layout.addWidget(self.status)
        content=QHBoxLayout()
        self.timeline=QListWidget()
        self.timeline.setMinimumWidth(186)
        self.timeline.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.timeline.setAccessibleName("按日期倒序的记录。选中后可核对原文。")
        content.addWidget(self.timeline,2)
        self.pages=QStackedWidget()
        detail=QWidget()
        panel=QVBoxLayout(detail)
        panel.setContentsMargins(0,0,0,0)
        self.body=QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setPlaceholderText("先查找记录或打开示例。选中左侧记录，核对候选再确认。")
        panel.addWidget(self.body,1)
        self.options=QComboBox()
        self.options.setMinimumContentsLength(14)
        self.options.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.unlink=button("撤销关联",self.remove)
        panel.addLayout(row(self.options,self.unlink))
        self.kind=QComboBox()
        self.kind.addItems(ent.KINDS)
        self.alias,self.name=QLineEdit(),QLineEdit()
        for edit in (self.alias,self.name):
            edit.setMaxLength(50)
        self.alias.setPlaceholderText("原称或标签")
        self.name.setPlaceholderText("统一名，可选")
        self.name.setToolTip("同名人物可填不同的统一名，例如 小林·设计 和 小林·研发")
        self.save_button=button("确认关联",self.accept,True)
        panel.addLayout(row(self.kind,self.alias,self.name,self.save_button))
        self.pages.addWidget(detail)
        self.graph=Graph()
        self.pages.addWidget(self.graph)
        content.addWidget(self.pages,4)
        layout.addLayout(content,1)
        self.demo.toggled.connect(self.sample_mode)
        self.query.returnPressed.connect(self.scan)
        self.query.textChanged.connect(self.clear)
        self.days.currentIndexChanged.connect(self.clear)
        self.scope.currentIndexChanged.connect(self.clear)
        self.subject.currentIndexChanged.connect(self.select_subject)
        self.graph.selected.connect(self.select_neighbor)
        self.timeline.currentRowChanged.connect(self.select_record)
        self.timeline.itemClicked.connect(lambda _:self.detail())
        self.options.currentIndexChanged.connect(self.pick)
        self.clear()

    def open_scoped(self):
        if self.scoped is None:
            self.scoped=ScopedRelations(self)
        self.scoped.open()

    def store(self):
        return self.sample or self.host.store

    def message(self,text):
        self.status.setText(("合成示例  ·  " if self.sample else "")+text)

    def clear(self,*args):
        self.loaded=False
        self.version=-1
        self.rows=[]
        self.filtered=[]
        self.totals={}
        self.current=None
        with QSignalBlocker(self.subject):
            self.subject.clear()
            self.subject.addItem("全部记录  /  筛选已确认标签")
        self.rename.setEnabled(False)
        self.switch.setEnabled(False)
        self.graph.draw(None,[])
        with QSignalBlocker(self.timeline):
            self.timeline.clear()
        self.select_record(-1)
        self.detail()
        self.message("仅查本机记录。确认后才保存标签，区分同名人物请填写不同的统一名。")

    def lock(self):
        if self.scoped:
            self.scoped.reject()
        if self.modal:
            self.modal.reject()
        self.demo.setChecked(False)
        self.query.clear()
        self.clear()

    def sample_mode(self,enabled):
        if self.scoped:
            self.scoped.reject()
        self.query.clear()
        if self.sample:
            self.sample.db.close()
            self.sample=None
        self.clear()
        if enabled:
            self.days.setCurrentIndex(0)
            self.scope.setCurrentIndex(0)
            self.sample=ent.example(date.today())
            self.scan(("项目","星桥"))
            self.toggle()

    def reload(self):
        if self.scoped and self.scoped.scope and self.scoped.version!=self.store().db.total_changes:
            self.scoped.clear()
        if self.loaded and self.version!=self.store().db.total_changes:
            self.clear()
            self.message("资料已变化。请重新查找，核对最新记录。")

    def showEvent(self,event):
        super().showEvent(event)
        self.reload()

    def scan(self,focus=None,item=None):
        self.clear()
        today=date.today()
        first=today-timedelta(days=self.days.currentData()-1)
        db=self.store().db
        try:
            scope=trend.Scope(first,today,frozenset(self.scope.currentData()),max_days=3650)
            self.rows=ent.scan_records(db,(trend.read(db,scope,ref) for ref in trend.refs(db,scope) if trend._full(ref,scope)),self.query.text())
        except ValueError as e:
            self.message(str(e))
            return
        self.loaded=True
        self.version=db.total_changes
        self.totals=ent.groups(self.rows)
        selected=0
        with QSignalBlocker(self.subject):
            self.subject.setItemText(0,f"全部记录  ·  {len(self.rows)} 条  /  选择标签")
            for key,refs in sorted(self.totals.items(),key=lambda x:(-len(x[1]),x[0])):
                self.subject.addItem(f"{key[0]}    {key[1]}   ·   {len(refs)} 条",key)
                if key==focus:
                    selected=self.subject.count()-1
            self.subject.setCurrentIndex(selected)
        self.select_subject(selected,item)

    def select_neighbor(self,key):
        for i in range(self.subject.count()):
            if self.subject.itemData(i)==key:
                self.subject.setCurrentIndex(i)
                self.toggle()
                break

    def select_subject(self,index,item=None):
        key=self.subject.currentData()
        self.filtered=self.totals.get(key,self.rows)
        self.rename.setEnabled(bool(key))
        self.switch.setEnabled(bool(key))
        self.graph.draw(key,self.filtered)
        selected=0
        if item:
            selected=next((i for i,r in enumerate(self.filtered)
                           if (r.source,r.uid)==(item.kind,item.uid)),0)
        # Bound the number of Qt rows even for a very active desktop.
        offset=max(0,selected-499)
        with QSignalBlocker(self.timeline):
            self.timeline.clear()
            for i,ref in enumerate(self.filtered[offset:offset+500],offset):
                title=" ".join(ref.title.split())
                entry=QListWidgetItem(f"{ref.day}  ·  {kb.SOURCES[ref.source]}\n{title[:24]}")
                entry.setData(Qt.UserRole,i)
                self.timeline.addItem(entry)
        self.select_record(-1)
        if self.filtered:
            self.timeline.setCurrentRow(selected-offset)
        self.detail()

    def toggle(self):
        if not self.subject.currentData() or self.pages.currentIndex():
            self.detail()
            return
        self.pages.setCurrentIndex(1)
        self.switch.setText("回查原文")
        self.message("仅按同一记录的已确认标签计数。展示前六项，点击周边节点可换中心。")

    def detail(self):
        self.pages.setCurrentIndex(0)
        self.switch.setText("关系图")
        if self.loaded:
            self.message(("时间线仅列最近 500 条，请缩小范围。" if len(self.filtered)>500 else
                          "核对或修正候选。统一名留空时使用原称。" if self.filtered else "没有匹配记录。"))

    def select_record(self,index):
        self.body.clear()
        self.options.clear()
        self.alias.clear()
        self.name.clear()
        self.current=None
        self.unlink.setEnabled(False)
        self.save_button.setEnabled(False)
        if index<0:
            return
        ref=self.filtered[self.timeline.item(index).data(Qt.UserRole)]
        db=self.store().db
        try:
            self.current=ref.read(db)
        except ValueError as e:
            self.clear()
            self.message(str(e))
            return
        self.body.setPlainText(self.current.original())
        known=ent.links(ent.index(db),self.current)
        self.save_button.setEnabled(True)
        for kind,alias in ent.suggest(self.current):
            if (kind,alias) not in known:
                self.options.addItem(f"候选   ·   {kind}   {alias}",(kind,alias,""))
        for (kind,alias),name in known.items():
            suffix=" → "+name if name!=alias else ""
            self.options.addItem(f"已确认   ·   {kind}   {alias}{suffix}",(kind,alias,name))
        self.options.addItem("手动输入标签")
        self.pick(self.options.currentIndex())
        self.detail()

    def pick(self,index):
        value=self.options.currentData()
        kind,alias,name=value or ("人物","","")
        self.kind.setCurrentText(kind)
        self.alias.setText(alias)
        self.name.setText(name)
        self.unlink.setEnabled(bool(name))
        self.alias.setReadOnly(bool(name))
        self.kind.setEnabled(not name)

    def commit(self,action,focus,item=None):
        try:
            action()
            self.store().flush()
        except (ValueError,OSError,sqlite3.Error) as exc:
            self.message(str(exc) if isinstance(exc,ValueError) else "保存未完成，请检查磁盘空间和当前库并重新查找。")
            return
        if not self.sample:
            self.changed.emit()
        self.scan(focus,item)
        self.message("已更新本机关联。原记录保持不变。" if not self.sample else "已更新临时关联，退出示例即清空。")

    def accept(self):
        if not self.current:
            return
        record=self.current
        kind,alias,name=self.kind.currentText(),self.alias.text(),self.name.text().strip()
        self.commit(lambda:ent.save(self.store().db,record,kind,alias,name or alias),self.subject.currentData(),record)

    def remove(self):
        if self.current and self.unlink.isEnabled():
            kind,alias,_=self.options.currentData()
            record=self.current
            self.commit(lambda:ent.remove(self.store().db,record,kind,alias),None,record)

    def merge(self):
        key=self.subject.currentData()
        if not key:
            return
        kind,old=key
        version=self.version
        db=self.store().db
        refs=tuple(self.filtered)
        count=len(refs)
        dialog=self.modal=QInputDialog(self)
        dialog.setWindowTitle("统一名称")
        dialog.setLabelText(f"将当前授权日期和来源内 {count} 条「{kind}」关联统一改名。\n填入已有名称会合并，保留各条原称。")
        dialog.setComboBoxItems([old]+[name for k,name in self.totals if k==kind and name!=old])
        dialog.setComboBoxEditable(True)
        ok=dialog.exec()
        name=dialog.textValue().strip()
        self.modal=None
        dialog.deleteLater()
        if ok and self.loaded and db is self.store().db and version==db.total_changes:
            self.commit(lambda:ent.merge_scoped(db,kind,old,name,refs),(kind,name))
        elif ok:
            self.reload()
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QDialog, QDateEdit, QListWidget, QGridLayout, QScrollArea
import entity_trends as trend

class ScopedRelations(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.owner=parent
        self.project_dialog=None
        self.scope=None; self.records=[]; self.links=[]; self.candidates=[]; self.page=0; self.version=-1
        self.setWindowTitle('关系核对与长期趋势')
        self.resize(770,550)
        outer=QVBoxLayout(self);outer.setContentsMargins(6,6,6,6)
        self.scroll=QScrollArea();self.scroll.setWidgetResizable(True)
        outer.addWidget(self.scroll)
        content=QWidget();self.scroll.setWidget(content)
        box=QVBoxLayout(content)
        grid=QGridLayout(); box.addLayout(grid)
        self.first=QDateEdit(QDate.currentDate().addDays(-29)); self.last=QDateEdit(QDate.currentDate())
        for field in (self.first,self.last):field.setCalendarPopup(True); field.dateChanged.connect(self.clear)
        grid.addWidget(QLabel('起止日期'),0,0);grid.addWidget(self.first,0,1);grid.addWidget(self.last,0,2)
        self.sources={}
        for i,(k,name) in enumerate(kb.SOURCES.items()):
            check=QCheckBox(name); check.setChecked(k in ('notes','local','archive'))
            check.toggled.connect(self.clear);self.sources[k]=check;grid.addWidget(check,1+i//4,i%4)
        box.addLayout(row(button('查询获授权记录',self.scan,True),button('上一页',lambda:self.turn(-1)),button('下一页',lambda:self.turn(1))))
        self.status=hint('选择日期和允许读取的来源；录音、手机、健康、账单默认关闭。');box.addWidget(self.status)
        self.timeline=QListWidget();self.timeline.setAccessibleName('获授权来源记录，方向键浏览，回车核对')
        self.timeline.setMaximumHeight(120);box.addWidget(self.timeline)
        self.body=QPlainTextEdit();self.body.setReadOnly(True);self.body.setMaximumHeight(110);box.addWidget(self.body)
        self.choice=QComboBox();self.choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon);self.choice.setMinimumContentsLength(14)
        self.choice.currentIndexChanged.connect(self.pick);box.addWidget(self.choice)
        self.kind=QComboBox();self.kind.addItems(ent.KINDS);self.kind.currentIndexChanged.connect(self.nodes)
        self.alias=QLineEdit();self.alias.setPlaceholderText('原称（手工填写）');self.alias.setMaxLength(50)
        self.name=QLineEdit();self.name.setPlaceholderText('显示名');self.name.setMaxLength(50)
        self.target=QComboBox();self.target.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon);self.target.setMinimumContentsLength(10)
        self.target.currentIndexChanged.connect(self.select_target)
        box.addLayout(row(self.kind,self.alias,self.name,self.target))
        box.addLayout(row(button('确认/纠错选中关联',self.confirm,True),button('拒绝候选/撤回关联',self.reject_item)))
        self.project=QComboBox();self.project.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon);self.project.setMinimumContentsLength(12)
        self.project.currentIndexChanged.connect(self.project_changed)
        self.project_only=QCheckBox('只列当前项目证据');self.project_only.toggled.connect(self.project_changed)
        self.project_review_button=button('项目回顾…',self.open_project,True)
        box.addLayout(row(QLabel('已确认项目'),self.project,self.project_only,button('图/趋势',self.toggle_graph)))
        box.addLayout(row(self.project_review_button))
        self.summary=QPlainTextEdit();self.summary.setReadOnly(True)
        self.vis=QStackedWidget();self.vis.addWidget(self.summary);self.graph=Graph();self.vis.addWidget(self.graph);box.addWidget(self.vis,1);self.graph.selected.connect(self.graph_source)
        self.timeline.currentRowChanged.connect(self.open_row);self.timeline.itemActivated.connect(lambda _:self.open_row(self.timeline.currentRow()))
        self.clear()

    def toggle_graph(self):
        self.vis.setCurrentIndex(1-self.vis.currentIndex())

    def open_project(self):
        try:
            self.valid()
            node=self.project.currentData()
            if not node:
                return
            scope=self.scope
            from project_review_page import ProjectReviewDialog
            dialog=self.project_dialog=ProjectReviewDialog(self,scope,node,
                lambda:self.scope==scope and self.project.currentData()==node)
            try:
                dialog.exec()
            finally:
                self.project_dialog=None
                dialog.deleteLater()
        except ValueError as exc:
            self.status.setText(str(exc))

    def project_changed(self,*_):
        self.project_review_button.setEnabled(self.scope is not None and self.project.currentData() is not None)
        if self.scope:
            self.page=0;self.populate();self.render_trends()

    def shown_records(self):
        if not self.project_only.isChecked() or not self.project.currentData():return self.records
        keys={e.ref for e in self.links if e.entity_id==self.project.currentData() and e.kind=="项目"}
        return [r for r in self.records if r in keys]

    def graph_source(self,key):
        try:
            self.valid()
            found=next((e.ref for e in self.links if (e.kind,f"{e.name} [{e.entity_id[:6]}]")==key and e.ref in self.shown_records()),None)
            if found:
                self.page=self.shown_records().index(found)//trend.PAGE;self.populate()
                self.timeline.setCurrentRow(self.shown_records().index(found)%trend.PAGE)
                self.timeline.setFocus()
        except ValueError as e:self.status.setText(str(e))

    def db(self):return self.owner.store().db
    def clear(self,*_):
        if self.project_dialog:
            self.project_dialog.reject()
        self.project_review_button.setEnabled(False)
        self.scope=None;self.records=[];self.links=[];self.candidates=[];self.page=0;self.version=-1
        for widget in (self.timeline,self.choice,self.target,self.project):
            with QSignalBlocker(widget):widget.clear()
        for widget in (self.body,self.alias,self.name,self.summary):widget.clear()
        self.graph.draw(None,[])
        self.status.setText('当前授权范围已清空，请重新查询。')

    def valid(self):
        if not self.scope or self.version!=self.db().total_changes:
            self.clear(); raise ValueError('资料或授权已变化，请重新查询。')

    def scan(self):
        self.clear()
        try:
            self.scope=trend.Scope(self.first.date().toPython(),self.last.date().toPython(),frozenset(k for k,c in self.sources.items() if c.isChecked()))
            self.records=trend.refs(self.db(),self.scope);self.links=trend.edges(self.db(),self.scope,self.records)
            self.version=self.db().total_changes
            self.populate();self.nodes();self.projects()
        except (ValueError,sqlite3.Error) as e:self.clear();self.status.setText(str(e))

    def populate(self):
        if not self.scope:return
        with QSignalBlocker(self.timeline):
            self.timeline.clear()
            for ref in self.shown_records()[self.page*trend.PAGE:(self.page+1)*trend.PAGE]:
                item=QListWidgetItem(f'{ref.day} · {kb.SOURCES[ref.kind]} · {ref.title}');item.setData(Qt.UserRole,ref);self.timeline.addItem(item)
        self.status.setText(f'{len(self.records)} 条授权来源 · 第 {self.page+1} 页 · {len(self.links)} 条已确认关系')
        self.open_row(-1)
        if self.timeline.count():self.timeline.setCurrentRow(0)

    def turn(self,delta):
        try:self.valid()
        except ValueError:return
        self.page=max(0,min(max(0,(len(self.shown_records())-1)//trend.PAGE),self.page+delta));self.populate()

    def open_row(self,index):
        self.body.clear();self.choice.clear();self.alias.clear();self.name.clear()
        if index<0:return
        try:
            self.valid();ref=self.timeline.item(index).data(Qt.UserRole)
            self.body.setPlainText(trend.read(self.db(),self.scope,ref).original())
            self.candidates=trend.candidates(self.db(),self.scope,ref)
            for candidate in self.candidates:self.choice.addItem(f'候选 · {candidate.kind} · {candidate.alias} · {candidate.quote[:35]}',candidate)
            for edge in self.links:
                if edge.ref==ref:self.choice.addItem(f'已确认 · {edge.kind} · {edge.name} [{edge.entity_id[:6]}]',edge)
            self.choice.addItem('手工关联');self.pick(0)
        except ValueError as e:self.status.setText(str(e))

    def pick(self,*_):
        c=self.choice.currentData()
        self.alias.setText(c.alias if c else '');self.name.setText(c.name if isinstance(c,trend.Edge) else c.alias if c else '')
        if c:self.kind.setCurrentText(c.kind)
        self.nodes()

    def nodes(self,*_):
        with QSignalBlocker(self.target):
            self.target.clear();self.target.addItem('新独立实体',None)
            for key,name in sorted({(e.entity_id,e.name) for e in self.links if e.kind==self.kind.currentText()}):self.target.addItem(f'{name} [{key[:6]}]',(key,name))

    def select_target(self,*_):
        if self.target.currentData():self.name.setText(self.target.currentData()[1])

    def projects(self):
        with QSignalBlocker(self.project):
            self.project.clear()
            from project_review import projects
            ordinary={(e.entity_id,e.name) for e in self.links if e.kind=='项目'}
            known={k:n for k,n in ordinary}
            if (self.scope.last-self.scope.first).days<90:known.update(projects(self.db(),self.scope))
            for key,name in sorted(known.items()):self.project.addItem(f'{name} [{key[:6]}]',key)
        self.project_changed()

    def render_trends(self,*_):
        self.summary.clear()
        if not self.project.currentData() or not self.scope:return
        try:
            self.valid();node=self.project.currentData(); lines=['只计已确认项目的电脑/手机前台并集；时间接近不是因果。']
            for day,n,c,p,o,total in trend.trends(self.db(),self.scope,node,self.links):
                lines.append(f'{day} · '+(f'{n}条 · 电脑 {c/60:g}分 手机 {p/60:g}分 重叠 {o/60:g}分 合计 {total/60:g}分' if n else '无记录'))
            from types import SimpleNamespace
            group={}
            for e in self.links:group.setdefault(e.ref,[]).append((e.kind,f"{e.name} [{e.entity_id[:6]}]"))
            center=next((('项目',f"{e.name} [{node[:6]}]") for e in self.links if e.entity_id==node),None)
            self.graph.draw(center,[SimpleNamespace(entities=set(v)) for v in group.values()])
            lines.extend(trend.project_history(self.db(),self.scope,node,self.links))
            self.summary.setPlainText('\n'.join(lines))
        except ValueError as e:self.status.setText(str(e))

    def confirm(self):
        try:
            self.valid();c=self.choice.currentData();target=self.target.currentData();node=target[0] if target else None
            if isinstance(c,trend.Edge):trend.correct(self.owner.store(),self.scope,c,self.name.text(),node)
            else:
                if c is None:
                    item=self.timeline.currentItem()
                    if not item:return
                    c=trend.manual(self.db(),self.scope,item.data(Qt.UserRole),self.kind.currentText(),self.alias.text())
                trend.decide(self.owner.store(),self.scope,c,self.name.text(),node)
            if not self.owner.sample:self.owner.changed.emit()
            self.scan()
        except (ValueError,OSError,sqlite3.Error) as e:self.status.setText(str(e))

    def reject_item(self):
        try:
            self.valid();c=self.choice.currentData()
            if isinstance(c,trend.Edge):trend.correct(self.owner.store(),self.scope,c)
            elif isinstance(c,trend.Candidate):trend.decide(self.owner.store(),self.scope,c)
            else:return
            self.scan()
        except (ValueError,OSError,sqlite3.Error) as e:self.status.setText(str(e))

    def reject(self):
        self.clear();super().reject()
