"""File-first hub. The demonstration cannot write to the user's database."""
import json
from html import escape
from pathlib import Path
from datetime import timedelta, date
from collections import Counter
from PySide6.QtCore import Qt,QDate,QThread,QTimer,QRectF,Signal,QSignalBlocker
from PySide6.QtGui import QPainter,QColor
from chart_theme import color as ink, accent
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,QLineEdit,
    QCheckBox,QPushButton,QDateEdit,QFileDialog,QInputDialog,QMessageBox,QFrame,QHeaderView,
    QTableWidget,QTableWidgetItem,QAbstractItemView,QPlainTextEdit,QDialog,QTabBar,
    QStackedWidget,QSizePolicy)
from activity import Store
import hub
import hub_audio
import quality
import retention
from vault import atomic_write
from recording_review import Review, launch_assistant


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
        self.first=retention.cutoffs(retention.limits(parent.w.store))
        self.rows=[]
        self.error=""
        self.expired=0

    def run(self):
        try:
            audio=self.start_at is not None
            events=([hub_audio.recording(self.path,self.start_at,self.device)] if audio
                    else hub.load_file(self.path))
            today=date.today()
            self.rows,self.expired=hub.stage(events,self.first,
                                               today.isoformat(),audio)
        except (ValueError,OSError) as exc:
            self.error=str(exc)[:200]
        except Exception:
            self.error="无法解析。请使用解压后的原始文件并核对表头、编码与格式。"


class TrendChart(QWidget):
    activated=Signal(list,str)
    changed=Signal(str)

    def __init__(self):
        super().__init__()
        self.points=[]
        self.index=-1
        self.left,self.step=60,1
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("趋势图，左右键选择，回车查看记录")
        self.setMinimumHeight(100)

    def display(self,points,unit):
        self.points,self.unit=points,unit
        self.unsetCursor()
        self.peak=max((value or 0 for _,value,_ in points),default=0)
        self.select(next((i for i,(_,v,_) in enumerate(points) if v==self.peak),-1))

    def select(self,i):
        self.index=i
        tip="暂无记录，请调整日期或筛选条件"
        if i>=0:
            label,value,_=self.points[i]
            amount="无记录" if value is None else f"{value:,.2f}".rstrip("0").rstrip(".")+" "+self.unit
            tip=f"{label}    ·    {amount}"
        self.changed.emit(tip)
        self.update()

    def open(self):
        if self.index>=0:
            label,_,rows=self.points[self.index]
            if rows:
                self.activated.emit(rows,label)

    def mouseMoveEvent(self,event):
        i=int((event.position().x()-self.left)//self.step)
        if 0<=i<len(self.points):
            if i!=self.index:
                self.select(i)
            self.setCursor(Qt.PointingHandCursor if self.points[i][2] else Qt.ArrowCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            self.mouseMoveEvent(event)
            if self.left<=event.position().x()<self.width()-14:
                self.open()

    def keyPressEvent(self,event):
        if event.key() in (Qt.Key_Return,Qt.Key_Enter):
            self.open()
        elif self.points and event.key() in (Qt.Key_Left,Qt.Key_Right):
            self.select((self.index+(1 if event.key()==Qt.Key_Right else -1))%len(self.points))
        else:
            super().keyPressEvent(event)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(ink(self,"surface"))
        p.drawRoundedRect(self.rect(),10,10)
        if not self.points:
            p.setPen(ink(self,"muted"))
            p.drawText(self.rect(),Qt.AlignCenter,"此范围没有可绘制的数据")
            return
        left=self.left=max(60,p.fontMetrics().horizontalAdvance(f"{self.peak:,.2f}")+20)
        step=self.step=max(1,(self.width()-left-14)/len(self.points))
        bottom=self.height()-30
        height=bottom-18
        for part in (0,.5,1):
            y=bottom-height*part
            p.setPen(ink(self,"grid"))
            p.drawLine(left,int(y),self.width()-14,int(y))
            p.setPen(ink(self,"muted"))
            text=f"{self.peak*part:,.2f}".rstrip("0").rstrip(".")
            if self.peak or not part:
                p.drawText(QRectF(0,y-10,left-10,20),Qt.AlignRight|Qt.AlignVCenter,text)
        stride=max(1,int(55/step)+1)
        for i,(label,value,_) in enumerate(self.points):
            x=left+i*step
            p.setPen(Qt.NoPen)
            if i==self.index:
                p.setBrush(ink(self,"selected"))
                p.drawRoundedRect(QRectF(x,6,step,bottom-6),5,5)
            if value is not None:
                h=max(3,height*value/(self.peak or 1))
                width=min(70,step*.60)
                p.setBrush(accent(self,"#11695e" if i==self.index else "#48b5a1","selected" if i==self.index else "surface"))
                p.drawRoundedRect(QRectF(x+(step-width)/2,bottom-h,width,h),3,3)
            if not i%stride:
                p.setPen(ink(self,"muted"))
                tick=label[5:10] if len(label)>5 else label[:2]+"时"
                p.drawText(QRectF(x+step/2-26,bottom+4,52,22),Qt.AlignCenter,tick)


class HubPage(QWidget):
    def __init__(self,w):
        super().__init__()
        self.w=w
        self.job=None
        self.review=None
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
                             button("近 7 天",lambda:self.period(7)),None,self.mode))
        self.banner=QLabel("支持健康和手机 JSONL / CSV、Apple 健康 XML、微信与支付宝 CSV / XLSX。录音关联本机原文件。")
        self.banner.setTextFormat(Qt.PlainText)
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("color:#255b66;background:#e2f3f1;padding:9px;border-radius:6px")
        import_actions=bar(self.banner,self.pick,self.audio)
        import_actions.setStretch(0,1)
        layout.addLayout(import_actions)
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
        self.views=QTabBar()
        self.views.setDrawBase(False)
        for title in ("时间线","趋势图","数据质量"):
            self.views.addTab(title)
        self.views.setStyleSheet("QTabBar::tab {padding:8px 11px}")
        self.stats_btn=button("分项统计",self.stats)
        self.space=QLabel()
        self.space.setObjectName("hint")
        self.space.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Preferred)
        self.space.hide()
        self.reset=button("清除定位",self.apply)
        self.reset.hide()
        layout.addLayout(bar(self.views,self.kind,self.search,self.reset,self.space,
                             button("刷新",self.reload),self.stats_btn))
        self.stack=QStackedWidget()
        layout.addWidget(self.stack,1)
        timeline=self.panel()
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
        timeline.addWidget(self.grid,1)
        self.count=QLabel()
        self.count.setWordWrap(True)
        timeline.addLayout(bar(self.count,None,button("上一页",lambda:self.turn(-1)),button("下一页",lambda:self.turn(1)),
                             button("查看所选",lambda:self.detail(self.grid.currentRow(),0))))
        trends=self.panel()
        self.measure=QComboBox()
        self.measure.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.measure.setMinimumContentsLength(12)
        self.measure.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed)
        self.measure.currentIndexChanged.connect(self.draw_trend)
        self.tip=QLabel()
        self.tip.setWordWrap(True)
        self.grain=QLabel()
        self.chart=TrendChart()
        self.chart.activated.connect(self.locate)
        self.chart.changed.connect(self.tip.setText)
        trends.addLayout(bar(self.grain,self.measure,self.tip))
        trends.addWidget(self.chart,1)
        help_text=QLabel("按当地开始时间归组，睡眠按醒来时间。悬停查看数值，点击柱形或按回车查看记录。")
        help_text.setObjectName("hint")
        help_text.setWordWrap(True)
        trends.addWidget(help_text)
        checks=self.panel()
        self.sources=QTableWidget(0,7)
        self.sources.setHorizontalHeaderLabels(["来源 / 设备","记录","覆盖天数","最近日期","静默","疑似重复","时间超前"])
        self.sources.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.sources.setSelectionMode(QAbstractItemView.SingleSelection)
        self.sources.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.sources.verticalHeader().hide()
        self.sources.verticalHeader().setDefaultSectionSize(35)
        self.sources.setAlternatingRowColors(True)
        self.sources.setShowGrid(False)
        self.sources.horizontalHeader().setSectionResizeMode(0,QHeaderView.Stretch)
        for i,width in enumerate((70,100,112,82,88,88),1):
            self.sources.setColumnWidth(i,width)
        self.sources.cellDoubleClicked.connect(self.inspect)
        checks.addWidget(self.sources,1)
        self.duplicates=button("查看疑似重复",lambda:self.locate(self.issues["duplicates"],"疑似重复"))
        self.ahead=button("查看时间超前",lambda:self.locate(self.issues["ahead"],"时间超前"))
        for control in (self.duplicates,self.ahead):
            control.setStyleSheet("QPushButton:disabled {color:#889aac;background:#edf2f8}")
        checks.addLayout(bar(button("来源详情与缺失日期",self.inspect),button("定位来源",self.locate_source),
                             None,self.duplicates,self.ahead))
        self.views.currentChanged.connect(self.apply)
        self.filtered=[]
        self.report=[]

    def panel(self):
        widget=QWidget()
        self.stack.addWidget(widget)
        col=QVBoxLayout(widget)
        col.setContentsMargins(0,0,0,0)
        return col

    def busy(self):
        return self.job is not None

    def switch(self,on):
        if self.demo:
            self.demo.db.close()
            self.demo=None
        if on:
            self.demo=Store(":memory:")
            day=date.today()
            for age,minutes in enumerate((60,47,75,33,52,90,65)):
                stamp=day-timedelta(days=age)
                events=hub.demo(stamp)
                t=int(hub.instant(events[6]["start"]).timestamp())
                self.demo.save(f"demo-pc-{age}","code.exe",t,t+minutes*60,480)
                if age:
                    events[1]["data"]["value"]=minutes*27
                    events[-1]["data"]["amount_fen"]=minutes*20
                    if age==5:
                        events.append(dict(events[1],device="模拟旧手机",id="old-steps"))
                    if age%2:
                        del events[3:7]
                hub.commit(self.demo.db,hub.stage(events,stamp.isoformat(),stamp.isoformat())[0])
        self.pick.setEnabled(not on and not self.busy())
        self.audio.setEnabled(not on and not self.busy())
        with QSignalBlocker(self.kind),QSignalBlocker(self.search):
            self.search.clear()
            self.kind.setCurrentIndex(0)
        self.measure.clear()
        self.period(1)

    def period(self,n):
        with QSignalBlocker(self.start_day),QSignalBlocker(self.end_day):
            self.end_day.setDate(QDate.currentDate())
            self.start_day.setDate(self.end_day.date().addDays(1-n))
        self.reload()

    def reload(self,*args):
        self.dirty=False
        self.sources.setRowCount(0)
        self.checks=[]
        self.issues={"duplicates":[],"ahead":[]}
        self.chart.display([],"")
        self.grid.setRowCount(0)
        if self.views.currentIndex()!=1:
            self.measure.clear()
        first,last=[x.date().toString("yyyy-MM-dd") for x in (self.start_day,self.end_day)]
        self.rows=hub.timeline((self.demo or self.w.store).db,first,last)
        for r in self.rows:
            e=r["event"]
            r["description"]=hub.describe(e)
            r["find"]=" ".join((r["description"],e["device"],e["source"],e["data"].get("transcript",""))).casefold()
        self.apply()

    def apply(self,*args,subset=None):
        self.delay.stop()
        self.offset=0
        index=self.views.currentIndex()
        self.stack.setCurrentIndex(index)
        for control in (self.kind,self.search,self.stats_btn):
            control.setVisible(index!=2)
        self.space.setVisible(index==2)
        self.reset.setVisible(subset is not None)
        self.first=self.start_day.date().toPython()
        self.last=self.end_day.date().toPython()
        k=self.kind.currentData()
        q=self.search.text().casefold().strip()
        self.filtered=(subset if subset is not None else
                       [r for r in self.rows if (not k or r["kind"]==k) and q in r["find"]])
        values,self.report=hub.summary(self.filtered)
        prefix="模拟数据 · 与个人库隔离   |   " if self.demo else ""
        metrics=self.report[5:]
        hint="   ·   ".join(line.split("   ·")[0] for line in metrics[:5])
        if index==2:
            values=self.diagnostics()
            hint="按日期检查全部来源。电脑、手机与健康连续 3 个完整日无记录提示静默。超前本机 5 分钟请核对时钟。"
        elif index==1:
            current=self.measure.currentData()
            with QSignalBlocker(self.measure):
                self.measure.clear()
                for key,label in quality.series(self.filtered):
                    self.measure.addItem(label,key)
                    if key==current:
                        self.measure.setCurrentIndex(self.measure.count()-1)
            self.draw_trend()
        else:
            self.paint_rows()
        if self.first>self.last:
            hint="开始日期晚于结束日期，请调整日期范围。"
        self.banner.setText(prefix+(hint or "支持手机与健康 JSONL / CSV、Apple 健康 XML、微信或支付宝 CSV / XLSX。点击示例模式查看效果。"))
        for (title,value),(label,n) in zip(self.cards,values):
            title.setText(label)
            value.setText(str(n))

    def draw_trend(self,*args):
        key=self.measure.currentData()
        if key is None:
            return
        days=(self.last-self.first).days+1
        self.grain.setText("每小时" if days==1 else ("每日" if days<=31 else f"每 {(days+30)//31} 天"))
        self.measure.setToolTip("<p>"+escape(self.measure.currentText())+"</p>")
        if isinstance(key,tuple):
            unit=hub.METRICS[key[-1]][1]
            unit={"count":"步","min":"分钟","bpm":"次/分","kcal":"千卡"}.get(unit,unit)
        else:
            unit="元" if key in hub.DIRECTIONS else ("条" if key=="events" else "分钟")
        points=quality.trend(self.filtered,self.first,self.last,key) if self.filtered else []
        self.chart.display(points,unit)

    def diagnostics(self):
        store=self.demo or self.w.store
        self.space.setText(quality.storage(store))
        if self.first>self.last:
            self.checks=[]
            self.issues={"duplicates":[],"ahead":[]}
        else:
            previous=quality.history(store.db,self.first)
            self.checks,self.issues=quality.audit(self.rows,self.first,self.last,previous)
        self.sources.setRowCount(len(self.checks))
        self.duplicates.setEnabled(bool(self.issues["duplicates"]))
        self.ahead.setEnabled(bool(self.issues["ahead"]))
        days=(self.last-self.first).days+1
        for i,c in enumerate(self.checks):
            cells=(quality.title(c.key),c.count,f"{len(c.days)} / {days}",c.latest or "暂无",
                   f"{c.silent} 天" if c.silent else "—",c.duplicates,c.ahead)
            for j,text in enumerate(cells):
                item=QTableWidgetItem(str(text))
                if j:
                    item.setTextAlignment(Qt.AlignCenter)
                if (j==4 and c.silent) or (j>=5 and text):
                    item.setForeground(QColor("#ac4b18"))
                item.setToolTip("<p>"+escape(str(text))+"<br>双击查看来源详情与缺失日期</p>")
                self.sources.setItem(i,j,item)
        if self.checks:
            self.sources.setCurrentCell(0,0)
        return (("有记录的来源",sum(bool(c.count) for c in self.checks)),
                ("静默来源",sum(bool(c.silent) for c in self.checks)),
                ("疑似重复记录",len(self.issues["duplicates"])),
                ("时间超前记录",len(self.issues["ahead"])))

    def inspect(self,*args):
        i=self.sources.currentRow()
        if i<0:
            return
        c=self.checks[i]
        gaps=[str(a) if a==b else f"{a} 至 {b}" for a,b in c.gaps(self.first,self.last)]
        offsets="、".join(sorted(c.offsets)) or "无"
        status=(f"截至选区末尾已连续 {c.silent} 个完整日没有记录，建议检查权限、同步和设备状态。"
                if c.silent else "未触发静默提醒。账单、录音按需记录，未接入的来源不判断静默。")
        self.dialog("来源详情与缺失日期",
            f"{quality.title(c.key)}\n\n最近归档日期（含选区之前）  {c.latest or '暂无'}"
            f"\n范围内共 {c.count} 条，覆盖 {len(c.days)} 天。{status}"
            f"\n无记录日期（含今天或未来，若已选）  {'、'.join(gaps) or '无'}"
            f"\n\n原始 UTC 偏移  {offsets}\n结束时间超过本机当前时间 5 分钟的记录有 {c.ahead} 条。"
            "\n时区变化不一定是时钟错误。仅凭事件时间无法测量实际设备时差。"
            f"\n\n疑似重复 {c.duplicates} 条。按同类型、相同起止时刻和主要内容跨来源核对，"
            "匹配的各条均计入，可能是独立事件。不会自动删除或修改。")

    def locate_source(self):
        i=self.sources.currentRow()
        if i>=0:
            key=self.checks[i].key
            self.locate([r for r in self.rows if quality.source(r)==key],quality.title(key))

    def locate(self,rows,label):
        if self.views.currentIndex()==2:
            with QSignalBlocker(self.kind),QSignalBlocker(self.search):
                self.kind.setCurrentIndex(0)
                self.search.clear()
        with QSignalBlocker(self.views):
            self.views.setCurrentIndex(0)
        self.apply(subset=rows)
        self.banner.setText(("模拟数据   ·   " if self.demo else "")+"已定位   ·   "+label+
                            f"   ·   {len(rows)} 条。调整筛选或刷新会清除定位。")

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
        if event and event["kind"]=="audio" and not self.demo:
            def cross_review():
                uid=hub.validate(event,True)[0]
                dlg.accept()
                self.w.memory_page.open_review("audio",uid)
            layout.addWidget(button("查看这段录音的跨设备回顾",cross_review))
        if event and event["kind"]=="audio" and not self.demo and hasattr(self.w,"sync_page"):
            media=self.w.sync_page.core.media
            link=media.link(hub.validate(event,True)[0])
            if link:
                digest,ext=link
                layout.addWidget(QLabel("本机加密原件不随归档备份。另存的副本为明文，请妥善保管。"))
                def export(play):
                    name,_=QFileDialog.getSaveFileName(dlg,"另存明文录音副本","LifeTrace-"+digest[:10]+ext,"录音 (*"+ext+")")
                    if not name:
                        return
                    path=Path(name)
                    try:
                        if path.suffix.lower()!=ext or ext not in (".wav",".m4a"):
                            raise ValueError("extension")
                        atomic_write(path,media.read(digest))
                        if play:
                            hub_audio.play(dlg,path)
                    except (ValueError,OSError):
                        QMessageBox.warning(dlg,"录音操作失败","请检查原件、保存路径、文件扩展名和默认播放器。")
                layout.addLayout(bar(button("另存录音副本",lambda:export(False)),button("另存并播放",lambda:export(True))))
                def review():
                    draft=Review(self.w,event,media,digest)
                    self.review=draft
                    try:
                        if draft.exec() and draft.sending:
                            dlg.accept()
                            launch_assistant(self.w,event)
                    finally:
                        self.review=None
                        draft.deleteLater()
                layout.addWidget(button("本地转写与同时段复盘",review))
        if event and event["kind"]=="audio" and event["data"]["path"]:
            def listen():
                try:
                    hub_audio.play(dlg,Path(event["data"]["path"]))
                except (ValueError,OSError):
                    QMessageBox.warning(dlg,"无法打开","原文件不存在、路径不受支持或缺少播放器。")
            layout.addWidget(button("用默认播放器打开上述本机路径",listen))
        if event and event["kind"]!="windows" and not self.demo:
            def delete():
                if self.w.confirm("删除这条事件","仅删除数据中心记录，不删除原文件。归档镜像会同步这次变更。已接收的加密原件可在停止接收后到「设备同步」清理。继续？"):
                    with self.w.store.db as db:
                        db.execute("DELETE FROM hub_events WHERE uid=?",(hub.validate(event,True)[0],))
                    self.w.store.flush()
                    self.w.assistant_page.invalidate()
                    self.w.memory_page.reload()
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
                raise ValueError(f"没有可导入的记录。超出保留期 {job.expired} 条。请核对存储管理与全局保留天数。")
            days=[r[1] for r in job.rows]
            types=Counter(hub.NAMES[r[2]] for r in job.rows)
            preview="，".join(f"{k} {n} 条" for k,n in types.items())
            msg=f"{min(days)} 至 {max(days)}\n{preview}\n保留期外跳过 {job.expired} 条。\n重复记录会跳过，编号冲突则整批取消。\n仅写入本机加密库，自动归档已开启时也会同步至归档。继续？"
            if not self.w.confirm("确认数据来源与日期",msg):
                self.reload()
                return
            if job.first!=retention.cutoffs(retention.limits(self.w.store)):
                raise ValueError("导入期间保留期有变动，请重新选择文件。")
            n=hub.commit(self.w.store.db,job.rows)
            self.w.store.flush()
            with QSignalBlocker(self.search),QSignalBlocker(self.kind),QSignalBlocker(self.start_day),QSignalBlocker(self.end_day),QSignalBlocker(self.views):
                self.search.clear()
                self.kind.setCurrentIndex(0)
                self.start_day.setDate(QDate.fromString(min(days),"yyyy-MM-dd"))
                self.end_day.setDate(QDate.fromString(max(days),"yyyy-MM-dd"))
                self.views.setCurrentIndex(0)
            self.reload()
            self.banner.setText(f"新增 {n} 条，已有 {len(job.rows)-n} 条，过期 {job.expired} 条。点击「分项统计」查看汇总。")
        except ValueError as exc:
            self.banner.setText(str(exc))
        finally:
            self.job=None
            job.deleteLater()
            for control in (self.mode,self.pick,self.audio):
                control.setEnabled(True)
