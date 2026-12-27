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
        self.scope.addItem("笔记、录音与电脑",("notes","audio","local","archive"))
        for k,label in kb.SOURCES.items():
            self.scope.addItem(label,(k,))
        self.scope.addItem("全部来源",tuple(kb.SOURCES))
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
        layout.addLayout(row(self.subject,self.rename,self.switch))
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
        if self.modal:
            self.modal.reject()
        self.demo.setChecked(False)
        self.query.clear()
        self.clear()

    def sample_mode(self,enabled):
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
            self.rows=ent.scan(db,(first.isoformat(),today.isoformat()),self.scope.currentData(),self.query.text())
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
        count=db.execute("SELECT count(*) FROM entity_links WHERE kind=? AND name=?",key).fetchone()[0]
        dialog=self.modal=QInputDialog(self)
        dialog.setWindowTitle("统一名称")
        dialog.setLabelText(f"将全部日期和来源内 {count} 条「{kind}」关联统一改名。\n填入已有名称会合并，保留各条原称。")
        dialog.setComboBoxItems([old]+[name for k,name in self.totals if k==kind and name!=old])
        dialog.setComboBoxEditable(True)
        ok=dialog.exec()
        name=dialog.textValue().strip()
        self.modal=None
        dialog.deleteLater()
        if ok and self.loaded and db is self.store().db and version==db.total_changes:
            self.commit(lambda:ent.merge(db,kind,old,name),(kind,name))
        elif ok:
            self.reload()
