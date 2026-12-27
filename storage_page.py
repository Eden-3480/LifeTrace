"""Local storage use, explicit source lifetimes and receiver health. No network probes."""
from datetime import date, datetime, timedelta
import shutil
import sqlite3

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QPlainTextEdit, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from media_sync import Media
import retention


def units(n):
    for name in ("B","KiB","MiB","GiB","TiB"):
        if abs(n)<1024 or name=="TiB":
            return f"{n:.1f} {name}"
        n /= 1024


def capacity(store):
    if not hasattr(store,"path"):
        return "临时库  ·  未写入本机数据目录",None
    try:
        db = store.path.stat().st_size
        media = Media(store)
        if media.root.is_symlink() or media.root.is_junction():
            raise OSError()
        clips = parts = 0
        if media.root.exists():
            for file in media.root.iterdir():
                if not file.is_symlink() and file.is_file():
                    if file.suffix==".ltclip":
                        clips += file.stat().st_size
                    if file.suffix==".ltpart":
                        parts += file.stat().st_size
        free = shutil.disk_usage(store.path.parent).free
        warning = "   ·   空间偏低，请尽快备份" if free<max(db*2,512*1024**2) else ""
        return (f"加密库 {units(db)}    录音 {units(clips)}    分片 {units(parts)}    "
                f"磁盘可用 {units(free)}{warning}",db+clips+parts)
    except OSError:
        return "无法读取本机容量，请检查目录与设备状态。",None


def volumes(db,today):
    """Compare retained event counts by original day. Never infer byte growth from row counts."""
    first = (today-timedelta(days=13)).isoformat()
    mid = (today-timedelta(days=6)).isoformat()
    last = today.isoformat()
    counts = {}
    for key in retention.LABELS:
        table = retention.TABLES.get(key,"hub_events")
        where = " WHERE kind=?" if table=="hub_events" else ""
        args = (first,mid,mid,last)+((key,) if where else ())
        counts[key] = tuple(db.execute(f"""
            SELECT count(*),count(CASE WHEN day>=? AND day<? THEN 1 END),
                   count(CASE WHEN day BETWEEN ? AND ? THEN 1 END)
            FROM {table}{where}""",args).fetchone())
    return counts


def health_report(core):
    """No addresses, third-party event content, device identifiers, or pairing details."""
    lines = []
    now = datetime.now().astimezone()
    for watch,name in ((False,"手机"),(True,"手表")):
        group = [d for d in core.devices.values() if bool(d.get("watch"))==watch]
        stamps = [datetime.fromisoformat(d["last"]).astimezone() for d in group if d["last"]]
        recent = sum(now-s<=timedelta(hours=24) for s in stamps)
        latest = max(stamps).strftime("%m-%d %H:%M") if stamps else "暂无"
        lines.append(f"{name}    配对 {len(group)} 台    24 小时有上报 {recent} 台    最近上报 {latest}")
    lines += ["", "本次运行最近 50 次异常、相同请求重试或断点续传（仅内存）"]
    if not core.history:
        lines.append("暂无异常或重试记录。未收到的请求、网络中断和客户端队列无法从电脑统计。")
    else:
        for item in reversed(core.history):
            prefix = "重试仍失败 · " if item.retry and item.status>=400 else ""
            lines.append(f"{item.stamp}   {item.channel}   {item.status}   {prefix}{item.reason}")
    return "\n".join(lines)


def label(text):
    widget = QLabel(text)
    widget.setWordWrap(True)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName("hint")
    return widget


class StoragePage(QWidget):
    def __init__(self,window):
        super().__init__()
        self.w = window
        self.baseline = None
        self.loaded = None
        self.spins = {}
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.space = label("")
        top.addWidget(self.space,1)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.reload)
        top.addWidget(refresh)
        layout.addLayout(top)
        self.growth = label("")
        layout.addWidget(self.growth)
        pages = QTabWidget()
        layout.addWidget(pages,1)
        retention_page = QWidget()
        pages.addTab(retention_page,"来源与保留期")
        panel = QVBoxLayout(retention_page)
        self.table = QTableWidget(len(retention.LABELS),6)
        self.table.setHorizontalHeaderLabels(["来源","总记录","前 7 天","近 7 天","当前保留","设置天数"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setMinimumSectionSize(26)
        self.table.verticalHeader().setDefaultSectionSize(29)
        self.table.setStyleSheet("QHeaderView::section {padding:5px}")
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        panel.addWidget(self.table,1)
        for i,(key,name) in enumerate(retention.LABELS.items()):
            self.table.setItem(i,0,QTableWidgetItem(name))
            spin = QSpinBox()
            spin.setSpecialValueText("跟随全局")
            spin.setToolTip("0 跟随全局。单独设置只能缩短保留期。")
            spin.setStyleSheet("QSpinBox {padding: 2px 8px;}")
            self.table.setCellWidget(i,5,spin)
            self.spins[key] = spin
        self.hint = label("")
        buttons = QHBoxLayout()
        buttons.addWidget(self.hint,1)
        cancel = QPushButton("撤销编辑")
        cancel.clicked.connect(self.reset)
        buttons.addWidget(cancel)
        apply = QPushButton("预览并保存")
        apply.setObjectName("primary")
        apply.clicked.connect(self.save)
        buttons.addWidget(apply)
        panel.addLayout(buttons)
        self.notice = label("")
        panel.addWidget(self.notice)
        health = QWidget()
        pages.addTab(health,"同步健康")
        health_layout = QVBoxLayout(health)
        self.health = QPlainTextEdit()
        self.health.setReadOnly(True)
        health_layout.addWidget(self.health)
        bottom = QHBoxLayout()
        bottom.addWidget(label("上报时间不代表在线状态。仅统计到达 Windows 同步处理器的请求。"),1)
        report = QPushButton("预览匿名联调报告")
        report.clicked.connect(lambda: self.w.sync_page.show_diagnostics())
        bottom.addWidget(report)
        health_layout.addLayout(bottom)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.reload)

    def showEvent(self,event):
        super().showEvent(event)
        self.reload()
        self.timer.start(30000)

    def hideEvent(self,event):
        self.timer.stop()
        super().hideEvent(event)

    def reset(self):
        self.loaded = None
        self.notice.clear()
        self.reload()

    def reload(self):
        store = self.w.store
        days,values = store.get("days",30),store.get("retention",{})
        policy = retention.limits(store)
        if self.loaded!=(days,values):
            for key,spin in self.spins.items():
                saved = values.get(key,0)
                spin.setRange(0,max(days or 3650,saved))
                spin.setValue(saved)
            self.loaded = days,values
        self.hint.setText(f"全局上限 {retention.describe(days)}（含今天）。设为 0 跟随全局，单独设置按较短者执行。")
        text,size = capacity(store)
        self.space.setText(text)
        if self.baseline is None:
            self.baseline = size
        delta = "" if size is None else f"自首次查看变化 {units(size-self.baseline)}    ·    "
        self.growth.setText(delta+"按记录归属日对比两周留存条数。容量含未关联的无线录音，不含外部文件与归档。")
        counts = volumes(store.db,date.today())
        for i,key in enumerate(retention.LABELS):
            for j,value in enumerate((*counts[key],retention.describe(policy[key])),1):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(i,j,item)
        self.health.setPlainText(health_report(self.w.sync_page.core))

    def save(self):
        store = self.w.store
        proposed = {key:spin.value() for key,spin in self.spins.items() if spin.value()}
        if proposed==store.get("retention",{}):
            self.notice.setText("保留期没有变化。")
            return
        today = date.today()
        policy = retention.limits(store,overrides=proposed)
        current = retention.limits(store)
        counts = retention.impact(store,policy,today)
        total = sum(counts.values())
        detail = "\n".join(f"{name}    {retention.describe(current[k])} → {retention.describe(policy[k])}    立即清理 {counts[k]} 条"
                           for k,name in retention.LABELS.items() if current[k]!=policy[k] or counts[k])
        if self.w.hub.busy() or self.w.archive_page.busy():
            self.notice.setText("请等导入或归档结束后再调整。")
            return
        if total and not self.w.library.discard():
            return
        if not self.w.confirm("确认分来源保留期",
                f"{detail}\n将暂停电脑采集。确认后永久清理 {total} 条超期记录，自动归档会同步删除。"
                "原始录音文件仍保留。调长无法找回已清理的数据。继续吗？"):
            return
        if (date.today()!=today or self.loaded!=(store.get("days",30),store.get("retention",{}))
                or retention.impact(store,policy,today)!=counts or self.w.archive_page.busy()):
            self.notice.setText("数据或配置已变化，请刷新后重新预览。")
            return
        if self.w.stop() is False:
            self.notice.setText("无法确认暂停采集，已取消清理。请检查状态后重新预览。")
            return
        if total:
            self.w.memory_page.lock()
            self.w.assistant_page.invalidate()
        try:
            retention.apply(store,proposed,today)
            self.notice.setText(f"已保存，清理 {total} 条超期记录。")
        except (OSError,ValueError,sqlite3.Error):
            self.notice.setText("无法确认保存，请检查磁盘与当前设置。")
        self.w.load_config()
        self.w.library.search()
        self.w.refresh()
        self.reload()
