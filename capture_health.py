"""Foreground coverage uses only local intervals. Gap explanations are volatile."""
from collections import Counter, deque, defaultdict
from time import monotonic
from dataclasses import dataclass
from datetime import datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHeaderView, QLabel,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout)
from collection import ALL, EXCLUDE, SELECTED

SCOPE = {ALL:"全部应用", EXCLUDE:"排除列表", SELECTED:"允许列表"}


def clock(sec):
    return f"{sec//3600:02}:{sec//60%60:02}:{sec%60:02}"


def wall(dt):
    return dt.hour*3600+dt.minute*60+dt.second


@dataclass(frozen=True)
class Report:
    elapsed: int
    recorded: int
    last: int | None
    gaps: tuple
    apps: tuple

    @property
    def coverage(self):
        return f"{self.recorded/self.elapsed:.1%}" if self.elapsed else "—"


def daily(db, day, now=None):
    """Union in displayed local wall time, clipping repeated clock hours and overnight rows."""
    now = now or datetime.now()
    elapsed = wall(now) if day == now.date() else 86400 if day < now.date() else 0
    intervals=[]
    by_app=defaultdict(list)
    for app,start,end,offset in db.execute(
            "SELECT app,start,end,offset FROM activity_intervals WHERE day=?", (day.isoformat(),)):
        a=(start+offset*60)%86400
        b=min(elapsed,a+end-start)
        if b>a:
            intervals.append((a,b))
            by_app[app].append((a,b))
    cursor=recorded=0
    gaps=[]
    for a,b in sorted(intervals):
        if a-cursor>=300:
            gaps.append((cursor,a))
        recorded+=max(0,b-max(cursor,a))
        cursor=max(cursor,b)
    if elapsed-cursor>=300:
        gaps.append((cursor,elapsed))
    # Repeated displayed wall time (e.g. offset changes) and duplicate rows
    # must not inflate the per-application ranking either.
    apps=Counter()
    for app, ranges in by_app.items():
        end=0
        for a,b in sorted(ranges):
            apps[app]+=max(0,b-max(end,a))
            end=max(end,b)
    return Report(elapsed,recorded,cursor or None,tuple(gaps),tuple(apps.most_common()))


class Session:
    """Only a boolean lives on disk. Never infer past activity from elapsed time."""
    def __init__(self,store):
        self.store=store
        self.interrupted=bool(store.get("capture_open",False))
        self.active=False
        self.changes=deque(maxlen=512)
        self.observed_at=None
        self.observed_tick=None
        self.mark("上次未正常停止" if self.interrupted else "尚未开始")

    def mark(self,reason,now=None):
        now=now or datetime.now()
        tick=monotonic()
        if self.changes and self.observed_at is not None:
            wall_gap=(now-self.observed_at).total_seconds()
            elapsed=tick-self.observed_tick
            # On clock rollback or a large wall/monotonic discrepancy, do
            # not attribute unrelated displayed wall time to past states.
            if wall_gap < 0:
                self.changes.clear()
            elif self.changes[-1][1] in ("记录中","空闲中","应用不在范围内","前台不可用","等待采样") and (wall_gap>10 or abs(wall_gap-elapsed)>2):
                # Only the last observation is known; missed polls are unknown.
                self.changes.append((self.observed_at,"无状态记录"))
        self.observed_at,self.observed_tick=now,tick
        if not self.changes or self.changes[-1][1]!=reason:
            self.changes.append((now,reason))

    def start(self):
        self.store.set(capture_open=True)
        self.store.flush()
        self.active=True
        self.interrupted=False
        self.mark("等待采样")

    def finish(self,reason="手动暂停"):
        if self.active:
            self.store.set(capture_open=False)
            self.store.flush()
            self.active=False
            self.mark(reason)

    def hint(self,day,a,b,now=None):
        # Reasons explain only observed portions of a gap. Never invent historical causes.
        events=list(self.changes)
        now=now or datetime.now()
        origin=datetime.combine(day,datetime.min.time())
        totals=Counter()
        last=now
        if events and self.observed_at is not None and events[-1][1] in (
                "记录中","空闲中","应用不在范围内","前台不可用","等待采样"):
            last=min(now,self.observed_at+timedelta(seconds=2))
        for (start,reason),stop in zip(events,[e[0] for e in events[1:]]+[last]):
            if reason in ("记录中","无状态记录"):
                continue
            seconds=min((stop-origin).total_seconds(),b)-max((start-origin).total_seconds(),a)
            if seconds>0:
                totals[reason]+=int(seconds)
        if not totals:
            return "无状态记录"
        reason,seconds=totals.most_common(1)[0]
        return f"{reason}  ·  约 {clock(seconds)}"


def grid(columns,rows):
    widget=QTableWidget(len(rows),len(columns))
    widget.setHorizontalHeaderLabels(columns)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(38)
    widget.horizontalHeader().setSectionResizeMode(len(columns)-1,QHeaderView.ResizeToContents)
    widget.horizontalHeader().setMinimumSectionSize(125)
    widget.setSelectionBehavior(QTableWidget.SelectRows)
    widget.setEditTriggers(QTableWidget.NoEditTriggers)
    for i,row in enumerate(rows):
        for j,cell in enumerate(row):
            item=QTableWidgetItem(str(cell))
            item.setTextAlignment(Qt.AlignCenter)
            widget.setItem(i,j,item)
    return widget


class Details(QDialog):
    def __init__(self,w,day):
        super().__init__(w)
        self.setWindowTitle("电脑采集检查")
        self.resize(820,500)
        self.setStyleSheet("QLabel#heading {font-size:17px; font-weight:600; color:#155f55;} "
                           "QTableWidget {background:white; border:1px solid #d8e5ed; gridline-color:#e8eff4;} "
                           "QHeaderView::section {padding:8px; background:#e8f1f6; border:0;}")
        layout=QVBoxLayout(self)
        layout.setContentsMargins(20,18,20,15)
        layout.setSpacing(12)
        now=datetime.now()
        data=daily(w.store.db,day,now)
        session=w.session
        heading=QLabel(f"{day}    ·    前台覆盖 {data.coverage}    ·    已记录 {clock(data.recorded)}")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        if session.interrupted:
            msg=QLabel("上次记录未正常结束。已载入最后保存的数据，未补记空白时段。请核对范围后手动开始。")
            msg.setWordWrap(True)
            layout.addWidget(msg)
        details=QLabel("覆盖率按本机前台时段去重后除以当天已过时间计算。空白可能来自休息、暂停或应用筛选。"
                       "原因只显示本次运行观察到的主要状态。")
        details.setWordWrap(True)
        layout.addWidget(details)
        tabs=QTabWidget()
        gaps=[(clock(a),clock(b),clock(b-a),session.hint(day,a,b,now)) for a,b in reversed(data.gaps)]
        tabs.addTab(grid(["起点","终点","时长","本次运行的线索"],gaps),f"空白 ≥ 5 分钟  ·  {len(gaps)}")
        history=[(day-timedelta(days=i),daily(w.store.db,day-timedelta(days=i),now)) for i in range(7)]
        tabs.addTab(grid(["日期","前台时长","覆盖率","应用数","空白段"],
                         [(d,clock(r.recorded),r.coverage,len(r.apps),len(r.gaps)) for d,r in history]),
                    "七日趋势")
        prior=dict(history[1][1].apps)
        ranking=[(app,clock(n),clock(prior[app]) if app in prior else "—",
                  f"{(n-prior[app])/60:+.1f} 分" if app in prior else "—") for app,n in data.apps]
        tabs.addTab(grid(["应用","当日时长","前一日","变化"],ranking),"应用排行")
        layout.addWidget(tabs)
        buttons=QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("关闭")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
