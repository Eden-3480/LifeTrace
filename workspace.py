from collection import retention_start
from datetime import date, timedelta
import re

from PySide6.QtCore import Qt,QDate,QTimer,QThread,Signal,QBuffer,QIODevice,QRect,QSaveFile,QRectF
from PySide6.QtGui import QImage,QPainter,QPen,QColor
from chart_theme import color as ink, accent
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QLineEdit,
    QPlainTextEdit,QFileDialog,QMessageBox,QCheckBox,QDateEdit,QDialog,QComboBox,QFormLayout,
    QDialogButtonBox,QListWidget,QSplitter,QInputDialog)
import memory
from ocr import recognize


def btn(text,fn):
    b=QPushButton(text)
    b.clicked.connect(lambda:fn())
    return b


def bar(*items):
    box=QHBoxLayout()
    for item in items:
        if isinstance(item,str):
            item=QLabel(item)
        if item is None:
            box.addStretch()
        else:
            box.addWidget(item)
    return box


def tag(parent,row):
    d=QDialog(parent)
    d.setWindowTitle("标注这段活动 · "+row["app"])
    d.resize(410,180)
    form=QFormLayout(d)
    cat=QComboBox()
    cat.setEditable(True)
    cat.addItems(["","开发","学习","工作","浏览","文档","娱乐","沟通","其他"])
    cat.setCurrentText(row["category"] or "")
    cat.lineEdit().setPlaceholderText("留空使用应用分类规则")
    cat.lineEdit().setMaxLength(32)
    project=QLineEdit(row["project"] or "")
    project.setMaxLength(64)
    form.addRow("用途",cat)
    form.addRow("项目",project)
    controls=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
    controls.button(QDialogButtonBox.Save).setText("保存")
    controls.button(QDialogButtonBox.Cancel).setText("取消")
    controls.accepted.connect(d.accept)
    controls.rejected.connect(d.reject)
    form.addRow(controls)
    if d.exec():
        with parent.store.db as db:
            db.execute("INSERT OR REPLACE INTO tags VALUES(?,?,?)",
                       (row["id"],cat.currentText().strip(),project.text().strip()))
        parent.refresh()


class OCR(QThread):
    done=Signal(str,str)

    def run(self):
        try:
            out=recognize(self.png)
            out=re.sub(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])","",out)
            self.done.emit(out,"" if out else "未识别到文字，请换一张更清晰的图片。")
        except Exception:
            self.done.emit("","识别失败。请检查 Windows OCR 语言包及 PowerShell。")
        finally:
            self.png=b""


class Crop(QWidget):
    selected=Signal(QRect)

    def __init__(self,screen):
        super().__init__(None,Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CrossCursor)
        self.start=None
        self.rect_sel=QRect()

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor(10,30,50,65))
        p.setPen(QPen(QColor("#20dabb"),3))
        p.drawRect(self.rect_sel)
        p.setPen(Qt.white)
        p.drawText(28,38,"拖动框选需要识别的区域    ·    Esc 取消")

    def mousePressEvent(self,e):
        if e.button()==Qt.LeftButton:
            self.start=e.position().toPoint()
        else:
            self.finish(QRect())

    def mouseMoveEvent(self,e):
        if self.start is not None:
            self.rect_sel=QRect(self.start,e.position().toPoint()).normalized().intersected(self.rect())
            self.update()

    def mouseReleaseEvent(self,e):
        self.mouseMoveEvent(e)
        self.finish(self.rect_sel)

    def keyPressEvent(self,e):
        if e.key()==Qt.Key_Escape:
            self.finish(QRect())

    def closeEvent(self,e):
        self.finish(QRect())

    def finish(self,r):
        if self.isVisible():
            self.hide()
            self.selected.emit(r)


class Trends(QWidget):
    """Daily union totals and per-category sums deliberately use separate scales."""
    def __init__(self):
        super().__init__()
        self.setFixedHeight(174)
        self.series=[]
        self.groups=[]

    def show_data(self,rows,first,last):
        days={}
        groups={}
        for r in rows:
            days.setdefault(r["day"],[]).append(r)
            name=memory.category(r)
            groups[name]=groups.get(name,0)+r["end"]-r["start"]
        a,b=date.fromisoformat(first),date.fromisoformat(last)
        if (b-a).days<31:
            for i in range((b-a).days+1):
                days.setdefault((a+timedelta(days=i)).isoformat(),[])
        self.series=[(d[5:],memory.span(days[d])) for d in sorted(days)]
        self.groups=sorted(groups.items(),key=lambda it:-it[1])[:4]
        self.setVisible(bool(rows) and len(days)<=31)
        self.update()

    def paintEvent(self,event):
        if not self.groups:
            return
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w=self.width()
        split=int(w*0.60)
        def block(x,y,width,height,color,radius=4):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(x,y,width,height),radius,radius)
        def text(x,y,s,color=None,bold=False):
            font=p.font()
            font.setPixelSize(14 if bold else 12)
            font.setBold(bold)
            p.setFont(font)
            p.setPen(ink(self,"muted") if color is None else QColor(color))
            p.drawText(int(x),int(y),s)
        block(0,0,split-6,174,ink(self,"surface"),10)
        block(split+6,0,w-split-6,174,ink(self,"surface"),10)
        text(16,26,"每日活跃时间", ink(self,"text"),True)
        text(split+22,26,"用途分布", ink(self,"text"),True)
        peak=max(n for _,n in self.series)
        step=(split-38)/len(self.series)
        for i,(day,n) in enumerate(self.series):
            x=16+step*(i+0.5)
            h=n/peak*80
            width=min(step*0.65,40)
            block(x-width/2,56,width,80,ink(self,"track"))
            if n:
                block(x-width/2,136-h,width,h,accent(self,"#128373" if n==peak else "#61bfb0"))
            if step>47:
                text(x-17,128-h,memory.fmt(n)[:5])
            if i%max(1,int(45/step)+1)==0:
                text(max(5,x-16),157,day)
        for i,(name,n) in enumerate(self.groups):
            y=54+i*29
            x=split+22
            text(x,y,name if len(name)<=5 else name[:4]+"…")
            avail=w-x-153
            block(x+68,y-10,avail,9,ink(self,"track"))
            block(x+68,y-10,avail*n/self.groups[0][1],9,accent(self,["#128373","#5488cb","#e3a143","#9373bd"][i]))
            text(w-72,y,memory.fmt(n))
        p.end()


class Library:
    def __init__(self,w):
        self.w=w
        self.db=w.store.db
        self.worker=OCR(w)
        self.worker.done.connect(self.recognized)
        self.sheet=None
        self.build_report()
        self.build_notes()

    def build_report(self):
        self.report_page=QWidget()
        self.w.tabs.addTab(self.report_page,"检索与复盘")
        layout=QVBoxLayout(self.report_page)
        self.start=QDateEdit(QDate.currentDate().addDays(-6))
        self.end=QDateEdit(QDate.currentDate())
        for edit in (self.start,self.end):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("yyyy-MM-dd")
        self.archive=QCheckBox("含导入设备")
        self.archive.setChecked(True)
        layout.addLayout(bar(self.start,"至",self.end,btn("今天",lambda:self.period(1)),
                             btn("近 7 天",lambda:self.period(7)),btn("近 30 天",lambda:self.period(30)),None,self.archive))
        self.term=QLineEdit()
        self.term.setPlaceholderText("搜索应用、用途、项目、设备或笔记正文，例如 开发、Edge")
        self.term.returnPressed.connect(self.search)
        layout.addLayout(bar(self.term,btn("查询",self.search),btn("本地问答",self.ask),btn("导入 JSONL",self.import_file)))
        self.chart=Trends()
        layout.addWidget(self.chart)
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setStyleSheet("background:white;padding:10px;border:1px solid #dee6ef;border-radius:8px")
        layout.addWidget(self.output)
        layout.addLayout(bar("仅本地计算 · 报告含设备标识与笔记标题，分享前请核对",None,btn("导出复盘 .txt",self.save_report)))
        self.archive.toggled.connect(self.search)
        self.start.dateChanged.connect(self.search)
        self.end.dateChanged.connect(self.search)
        self.delay=QTimer(self.w)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.search)
        self.term.textChanged.connect(lambda:self.delay.start(250))

    def ask(self):
        q,ok=QInputDialog.getText(self.w,"本地问答 · 规则查询，无需模型",
            "例如「近7天 VS Code 用了多久」「上周哪个应用用得最多」「昨天做了什么」")
        if not ok:
            return
        try:
            first,last,term=memory.question(q,date.today())
        except ValueError as e:
            QMessageBox.information(self.w,"暂不支持这个问法",str(e))
            return
        self.start.setDate(QDate.fromString(first,"yyyy-MM-dd"))
        self.end.setDate(QDate.fromString(last,"yyyy-MM-dd"))
        self.term.setText(term)
        self.search()

    def period(self,n):
        self.end.setDate(QDate.currentDate())
        self.start.setDate(self.end.date().addDays(1-n))
        self.search()

    def search(self,*args):
        first,last=[x.date().toString("yyyy-MM-dd") for x in (self.start,self.end)]
        if first>last:
            self.chart.hide()
            self.output.setPlainText("开始日期不能晚于结束日期")
            return
        term=self.term.text().strip()
        rows,notes=memory.analyze(self.db,first,last,term,self.archive.isChecked())
        self.chart.show_data(rows,first,last)
        self.output.setPlainText(memory.report(rows,notes,first,last,term))

    def save_report(self):
        self.search()
        data=self.output.toPlainText().encode("utf-8-sig")
        path,_=QFileDialog.getSaveFileName(self.w,"保存当前显示的文本","LifeTrace.txt","文本 (*.txt)")
        if not path:
            return
        out=QSaveFile(path)
        if not path.lower().endswith(".txt") or not out.open(QIODevice.WriteOnly) or out.write(data)!=len(data) or not out.commit():
            QMessageBox.warning(self.w,"保存失败","请检查扩展名和磁盘空间。")

    def import_file(self):
        import retention
        path,_=QFileDialog.getOpenFileName(self.w,"导入其他设备的数据","","Windows v1 (*.jsonl)")
        if not path:
            return
        today=date.today()
        try:
            with open(path,"rb") as f:
                data=memory.parse(f.read(12*1024*1024+1),self.w.store.device,
                                  retention_start(today,retention.limits(self.w.store)["archive"]),today)
            dates=sorted(r[2] for r in data)
            if self.w.confirm("导入预览",f"{dates[0]} 至 {dates[-1]}，共 {len(data)} 段。重复记录跳过。仅加入复盘，不会改变本机计时。确认导入？"):
                if dates[0] < retention.cutoffs(retention.limits(self.w.store))["archive"]:
                    raise ValueError("导入期间保留日期有变化，请重新选择文件。")
                n=memory.ingest(self.db,data)
                self.term.clear()
                self.archive.setChecked(True)
                self.start.setDate(QDate.fromString(dates[0],"yyyy-MM-dd"))
                self.end.setDate(QDate.fromString(dates[-1],"yyyy-MM-dd"))
                self.search()
                QMessageBox.information(self.w,"导入完成",f"新增 {n} 段，跳过 {len(data)-n} 段。")
        except (OSError,ValueError) as e:
            QMessageBox.warning(self.w,"未导入",str(e))

    def build_notes(self):
        self.page=QWidget()
        self.w.tabs.addTab(self.page,"屏幕记忆")
        layout=QVBoxLayout(self.page)
        self.find=QLineEdit()
        self.find.setPlaceholderText("搜索已保存的标题或正文")
        self.find.textChanged.connect(self.list_notes)
        layout.addLayout(bar(self.find,btn("框选识别",self.snip),btn("图片识别",self.load_image),btn("新建文字",self.new)))
        self.info=QLabel("仅手动识别 · 只保存确认后的文字，按保留期清理。请避开隐私信息。")
        layout.addWidget(self.info)
        split=QSplitter()
        self.items=QListWidget()
        self.items.currentRowChanged.connect(self.view)
        split.addWidget(self.items)
        editor=QWidget()
        right=QVBoxLayout(editor)
        self.title=QLineEdit()
        self.title.setMaxLength(100)
        self.title.setPlaceholderText("标题")
        self.body=QPlainTextEdit()
        self.body.setPlaceholderText("识别结果可编辑，也可直接输入笔记。保存后才写入本机。")
        for widget in (self.items,self.body,self.title,self.term,self.find):
            widget.setStyleSheet("background:white;border:1px solid #dde6ef;border-radius:6px;padding:7px")
        right.addWidget(self.title)
        right.addWidget(self.body)
        right.addLayout(bar(btn("删除选中",self.delete),None,btn("保存文字",self.save)))
        split.addWidget(editor)
        split.setSizes([270,560])
        layout.addWidget(split)
        self.key=None
        self.original=("","")
        self.list_notes()

    def fields(self):
        return self.title.text(),self.body.toPlainText()

    def discard(self):
        return self.fields()==self.original or self.w.confirm("未保存","放弃当前未保存的修改？")

    def populate(self,key,title,body):
        self.key=key
        self.title.setText(title)
        self.body.setPlainText(body)
        self.original=self.fields()

    def list_notes(self,*args):
        s=self.find.text().casefold()
        self.notes=[r for r in self.db.execute("SELECT * FROM notes ORDER BY day DESC,stamp DESC")
                    if s in (r["title"]+" "+r["body"]).casefold()]
        self.items.blockSignals(True)
        self.items.clear()
        index=-1
        for i,r in enumerate(self.notes):
            self.items.addItem(f'{r["title"]}\n{r["day"]}   {r["stamp"]}')
            if r["id"]==self.key:
                index=i
        self.items.setCurrentRow(index)
        self.items.blockSignals(False)

    def view(self,i):
        if i<0:
            return
        if not self.discard():
            self.list_notes()
            return
        r=self.notes[i]
        self.populate(r["id"],r["title"],r["body"])

    def new(self):
        if self.discard():
            self.populate(None,"","")
            self.list_notes()

    def save(self):
        title,body=(t.strip() for t in self.fields())
        if not body:
            self.info.setText("请输入内容后再保存。")
            return
        title=title or body.splitlines()[0][:40]
        if self.key:
            with self.db:
                self.db.execute("UPDATE notes SET title=?,body=? WHERE id=?",(title,body,self.key))
        else:
            memory.note(self.db,title,body)
            self.key=self.db.execute("SELECT id FROM notes WHERE rowid=last_insert_rowid()").fetchone()[0]
        self.populate(self.key,title,body)
        self.find.clear()
        self.list_notes()
        self.info.setText("已保存到本机。")

    def delete(self):
        if self.key and self.w.confirm("删除","永久删除当前笔记？"):
            with self.db:
                self.db.execute("DELETE FROM notes WHERE id=?",(self.key,))
            self.populate(None,"","")
            self.list_notes()

    def load_image(self):
        if not self.discard():
            return
        path,_=QFileDialog.getOpenFileName(self.w,"选择图片","","图片 (*.png *.jpg *.jpeg *.bmp)")
        if path:
            self.read(QImage(path))

    def snip(self):
        if not self.discard():
            return
        self.screen=self.w.screen()
        self.w.setEnabled(False)
        self.sheet=Crop(self.screen)
        self.sheet.selected.connect(self.capture)
        self.w.hide()
        self.sheet.show()
        self.sheet.activateWindow()

    def capture(self,r):
        def grab():
            try:
                if r.width()>5 and r.height()>5:
                    self.read(self.screen.grabWindow(0,r.x(),r.y(),r.width(),r.height()).toImage())
            finally:
                self.w.setEnabled(True)
                self.w.reveal()
        QTimer.singleShot(180,grab)

    def read(self,img):
        if img.isNull():
            self.info.setText("未获得图片，请重试。")
            return
        if max(img.width(),img.height())<1600:
            img=img.scaled(img.size()*2,Qt.KeepAspectRatio,Qt.SmoothTransformation)
        elif max(img.width(),img.height())>4000:
            img=img.scaled(4000,4000,Qt.KeepAspectRatio,Qt.SmoothTransformation)
        buf=QBuffer()
        buf.open(QIODevice.WriteOnly)
        img.save(buf,"PNG")
        self.worker.png=bytes(buf.data())
        self.info.setText("正在本机识别，请稍候…")
        self.page.setEnabled(False)
        self.worker.start()

    def recognized(self,text,error):
        self.page.setEnabled(True)
        self.info.setText(error or "请核对文字后保存。未保存原图。")
        if text:
            self.populate(None,"","")
            self.body.setPlainText(text)
            self.list_notes()
