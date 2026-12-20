"""File-first hub. The demonstration cannot write to the user's database."""
import json
from html import escape
from pathlib import Path
from datetime import timedelta, date
from collections import Counter
from PySide6.QtCore import Qt,QDate,QThread,QTimer
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,QLineEdit,
    QCheckBox,QPushButton,QDateEdit,QFileDialog,QInputDialog,QMessageBox,QFrame,QHeaderView,
    QTableWidget,QTableWidgetItem,QAbstractItemView,QPlainTextEdit,QDialog)
from activity import Store
import hub
import hub_audio


def button(title,fn,primary=False):
    b=QPushButton(title)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(lambda:fn())
    return b


def bar(*items):
    row=QHBoxLayout()
    for item in items:
        if item is None:
            row.addStretch()
        else:
            row.addWidget(item)
    return row


class ImportJob(QThread):
    def __init__(self,parent,path,start=None,device=None):
        super().__init__(parent)
        self.path,self.start_at,self.device=path,start,device
        self.days=parent.w.store.get("days",30)
        self.rows=[]
        self.error=""
        self.expired=0

    def run(self):
        try:
            audio=self.start_at is not None
            events=([hub_audio.recording(self.path,self.start_at,self.device)] if audio
                    else hub.load_file(self.path))
            today=date.today()
            self.rows,self.expired=hub.stage(events,(today-timedelta(days=self.days-1)).isoformat(),
                                               today.isoformat(),audio)
        except (ValueError,OSError) as exc:
            self.error=str(exc)[:200]
        except Exception:
            self.error="无法解析。请使用解压后的原始文件并核对表头、编码与格式。"


class HubPage(QWidget):
    def __init__(self,w):
        super().__init__()
        self.w=w
        self.job=None
        self.rows=[]
        self.offset=0
        self.demo=None
        self.dirty=False
        layout=QVBoxLayout(self)
        layout.setSpacing(10)
        self.mode=QCheckBox("示例模式")
        self.mode.toggled.connect(self.switch)
        self.pick=button("导入数据",self.import_data,True)
        self.audio=button("添加手表录音",self.audio_file)
        self.start_day=QDateEdit(QDate.currentDate())
        self.end_day=QDateEdit(QDate.currentDate())
        for x in (self.start_day,self.end_day):
            x.setCalendarPopup(True)
            x.setDisplayFormat("yyyy-MM-dd")
            x.dateChanged.connect(self.reload)
        layout.addLayout(bar(self.start_day,QLabel("至"),self.end_day,button("今天",lambda:self.period(1)),
                             button("近 7 天",lambda:self.period(7)),None,self.mode,self.pick,self.audio))
        self.banner=QLabel("支持健康和手机 JSONL / CSV、Apple 健康 XML、微信与支付宝 CSV / XLSX。录音关联本机原文件。")
        self.banner.setTextFormat(Qt.PlainText)
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("color:#255b66;background:#e2f3f1;padding:9px;border-radius:6px")
        layout.addWidget(self.banner)
        self.cards=[]
        cards=QHBoxLayout()
        for i in range(4):
            f=QFrame()
            f.setObjectName("card")
            col=QVBoxLayout(f)
            title,value=QLabel(),QLabel()
            title.setObjectName("hint")
            value.setObjectName("metric")
            col.addWidget(title)
            col.addWidget(value)
            cards.addWidget(f)
            self.cards.append((title,value))
        layout.addLayout(cards)
        self.kind=QComboBox()
        self.kind.addItem("所有来源","")
        for k,name in hub.NAMES.items():
            self.kind.addItem(name,k)
        self.kind.currentIndexChanged.connect(self.apply)
        self.search=QLineEdit()
        self.search.setPlaceholderText("应用、商户、指标、转写或来源")
        self.search.setStyleSheet("padding:8px;background:white;border:1px solid #d4dfeb;border-radius:6px")
        self.delay=QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.apply)
        self.search.textChanged.connect(lambda:self.delay.start(230))
        layout.addLayout(bar(self.kind,self.search,button("刷新",self.reload),button("分项统计",self.stats)))
        self.grid=QTableWidget(0,4)
        self.grid.setHorizontalHeaderLabels(["开始时间","类型","内容   ·   双击查看详情","设备"])
        self.grid.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setDefaultSectionSize(35)
        self.grid.setShowGrid(False)
        self.grid.setAlternatingRowColors(True)
        self.grid.setColumnWidth(0,174)
        self.grid.setColumnWidth(1,68)
        self.grid.setColumnWidth(3,153)
        self.grid.horizontalHeader().setSectionResizeMode(2,QHeaderView.Stretch)
        self.grid.cellDoubleClicked.connect(self.detail)
        layout.addWidget(self.grid,1)
        self.count=QLabel()
        layout.addLayout(bar(self.count,None,button("上一页",lambda:self.turn(-1)),button("下一页",lambda:self.turn(1)),
                             button("查看所选",lambda:self.detail(self.grid.currentRow(),0))))
        self.filtered=[]
        self.report=[]

    def busy(self):
        return self.job is not None

    def switch(self,on):
        if self.demo:
            self.demo.db.close()
            self.demo=None
        if on:
            self.demo=Store(":memory:")
            day=date.today()
            events=hub.demo(day)
            hub.commit(self.demo.db,hub.stage(events,day.isoformat(),day.isoformat())[0])
            t=int(hub.instant(events[6]["start"]).timestamp())
            self.demo.save("demo-pc","code.exe",t,t+3600,480)
        self.pick.setEnabled(not on and not self.busy())
        self.audio.setEnabled(not on and not self.busy())
        self.search.clear()
        self.kind.setCurrentIndex(0)
        self.period(1)

    def period(self,n):
        self.end_day.setDate(QDate.currentDate())
        self.start_day.setDate(self.end_day.date().addDays(1-n))
        self.reload()

    def reload(self,*args):
        self.dirty=False
        first,last=[x.date().toString("yyyy-MM-dd") for x in (self.start_day,self.end_day)]
        self.rows=hub.timeline((self.demo or self.w.store).db,first,last)
        for r in self.rows:
            e=r["event"]
            r["description"]=hub.describe(e)
            r["find"]=" ".join((r["description"],e["device"],e["source"],e["data"].get("transcript",""))).casefold()
        self.apply()
        if first>last:
            self.banner.setText("开始日期晚于结束日期，请调整日期范围。")

    def apply(self,*args):
        self.delay.stop()
        self.offset=0
        k=self.kind.currentData()
        q=self.search.text().casefold().strip()
        self.filtered=[r for r in self.rows if (not k or r["kind"]==k) and q in r["find"]]
        values,self.report=hub.summary(self.filtered)
        for (title,value),(label,n) in zip(self.cards,values):
            title.setText(label)
            value.setText(n)
        prefix="模拟数据 · 与个人库隔离   |   " if self.demo else ""
        metrics=self.report[5:]
        hint="   ·   ".join(line.split("   ·")[0] for line in metrics[:5])
        self.banner.setText(prefix+(hint or "支持手机与健康 JSONL / CSV、Apple 健康 XML、微信或支付宝 CSV / XLSX。点击示例模式查看效果。"))
        self.paint_rows()

    def turn(self,step):
        self.offset=max(0,min(max(0,(len(self.filtered)-1)//100)*100,self.offset+100*step))
        self.paint_rows()

    def paint_rows(self):
        group=self.filtered[self.offset:self.offset+100]
        self.grid.clearSelection()
        self.grid.setCurrentCell(-1,-1)
        self.grid.setRowCount(len(group))
        for i,r in enumerate(group):
            e=r["event"]
            for j,text in enumerate((hub.instant(e["start"]).strftime("%Y-%m-%d %H:%M:%S"),hub.NAMES[r["kind"]],
                                     r["description"],e["device"])):
                item=QTableWidgetItem(text)
                item.setToolTip("<p>"+escape(text)+"</p>")
                self.grid.setItem(i,j,item)
        self.count.setText(f"筛选结果  {len(self.filtered)} 条    ·    第 {self.offset//100+1} 页    ·    睡眠按醒来日归档")
        self.grid.scrollToTop()

    def stats(self):
        self.dialog("筛选范围内的统计","\n".join(self.report)+"\n\n重叠时段仅在电脑与手机总时长中去重。健康按来源分列，同源重叠样本可能重复。支出与退款分开统计。")

    def dialog(self,title,body,event=None):
        dlg=QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(680,440)
        layout=QVBoxLayout(dlg)
        text=QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(body)
        layout.addWidget(text)
        if event and event["kind"]=="audio" and event["data"]["path"]:
            def listen():
                try:
                    hub_audio.play(dlg,Path(event["data"]["path"]))
                except (ValueError,OSError):
                    QMessageBox.warning(dlg,"无法打开","原文件不存在、路径不受支持或缺少播放器。")
            layout.addWidget(button("用默认播放器打开上述本机路径",listen))
        if event and event["kind"]!="windows" and not self.demo:
            def delete():
                if self.w.confirm("删除这条事件","仅删除数据中心记录，不删除原文件。归档镜像会同步这次变更。继续？"):
                    with self.w.store.db as db:
                        db.execute("DELETE FROM hub_events WHERE uid=?",(hub.validate(event,True)[0],))
                    self.w.store.flush()
                    self.w.assistant_page.invalidate()
                    self.reload()
                    dlg.accept()
            layout.addWidget(button("删除这条导入记录",delete))
        dlg.exec()

    def detail(self,i,j):
        if i<0 or i+self.offset>=len(self.filtered):
            return
        r=self.filtered[i+self.offset]
        e=r["event"]
        self.dialog(hub.NAMES[r["kind"]]+" · 事件详情",r["description"]+"\n\n"+json.dumps(e,ensure_ascii=False,indent=2),e)

    def import_data(self):
        f,_=QFileDialog.getOpenFileName(self,"选择导出文件","","数据文件 (*.jsonl *.ndjson *.csv *.xlsx *.xml)")
        if f:
            self.begin(Path(f))

    def audio_file(self):
        f,_=QFileDialog.getOpenFileName(self,"选择本机手表录音","","录音 (*.wav *.m4a *.mp3 *.amr *.awb *.aac *.flac *.ogg *.opus)")
        if not f:
            return
        try:
            stamp=hub_audio.suggested_start(Path(f))
            value,ok=QInputDialog.getText(self,"确认录音开始时间","文件名或修改时间推算，请校正。将读取同名 TXT / SRT，音频只保留路径。",text=stamp.isoformat())
            if ok:
                self.begin(Path(f),hub.instant(value),"watch")
        except (ValueError,OSError) as e:
            QMessageBox.warning(self,"不能读取录音",str(e))

    def begin(self,path,start=None,device=None):
        if self.demo or self.busy():
            return
        self.mode.setEnabled(False)
        self.pick.setEnabled(False)
        self.audio.setEnabled(False)
        self.banner.setText("正在本地解析，确认前不会写入…")
        self.job=ImportJob(self,path,start,device)
        self.job.finished.connect(self.finish)
        self.job.start()

    def finish(self):
        job=self.job
        try:
            if job.error:
                raise ValueError(job.error)
            if not job.rows:
                raise ValueError(f"没有可导入的记录。超出保留期 {job.expired} 条。可在采集与隐私中调整天数。")
            days=[r[1] for r in job.rows]
            types=Counter(hub.NAMES[r[2]] for r in job.rows)
            preview="，".join(f"{k} {n} 条" for k,n in types.items())
            msg=f"{min(days)} 至 {max(days)}\n{preview}\n保留期外跳过 {job.expired} 条。\n重复记录会跳过，编号冲突则整批取消。\n仅写入本机加密库，自动归档已开启时也会同步至归档。继续？"
            if not self.w.confirm("确认数据来源与日期",msg):
                self.reload()
                return
            if job.days!=self.w.store.get("days",30):
                raise ValueError("导入期间保留期有变动，请重新选择文件。")
            n=hub.commit(self.w.store.db,job.rows)
            self.w.store.flush()
            self.search.clear()
            self.kind.setCurrentIndex(0)
            self.start_day.setDate(QDate.fromString(min(days),"yyyy-MM-dd"))
            self.end_day.setDate(QDate.fromString(max(days),"yyyy-MM-dd"))
            self.reload()
            self.banner.setText(f"新增 {n} 条，已有 {len(job.rows)-n} 条，过期 {job.expired} 条。点击「分项统计」查看汇总。")
        except ValueError as exc:
            self.banner.setText(str(exc))
        finally:
            self.job=None
            job.deleteLater()
            for control in (self.mode,self.pick,self.audio):
                control.setEnabled(True)
