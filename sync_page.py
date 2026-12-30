"""LifeTrace device management. The listener runs only for this unlocked session."""
from datetime import datetime
import sqlite3
import time

import qrcode
import daily_receipts
import sync_diagnostics as diagnostics
from PySide6.QtCore import QIODevice, QSaveFile, Qt, QTimer
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFrame, QCheckBox, QDialog,
                               QDialogButtonBox, QFileDialog, QMessageBox, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QScrollArea, QPushButton, QVBoxLayout, QWidget)
from sync_server import REASONS, SyncCore, Listener, addresses
from collection import VERSION


def qr_image(value):
    qr = qrcode.QRCode(border=4)
    qr.add_data(value)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    scale = max(1, 210//size)
    image = QPixmap(size*scale, size*scale)
    image.fill(Qt.white)
    with QPainter(image) as painter:
        for y, line in enumerate(matrix):
            for x, block in enumerate(line):
                if block:
                    painter.fillRect(x*scale, y*scale, scale, scale, Qt.black)
    return image


class SyncPage(QWidget):
    PAIR_STEPS = (
        "电脑：在可信的专用网络选择局域网地址，然后开启接收。",
        "手机：在电脑生成配对码，用手机系统扫码后复制配对串，粘贴到 LifeTrace 并确认。有效期 5 分钟。",
        "手表：在电脑生成手表数字码，在手表发现电脑，核对完整指纹后输入 10 位数字。有效期 2 分钟。",
        "配对后在设备点「检查电脑连接」。发送录音前，单独勾选电脑端的录音接收选项。",
    )
    REPORT_ADVICE = {
        401: "配对码无效时重新生成并核对；已有配对失效时在设备端重新配对。",
        403: "接收录音需勾选本次授权；手机健康或使用数据的权限在手机系统设置核对。",
        409: "核对原记录、原件和开始时间，避免修改原时间后再次发送。",
        413: "录音单段最多 32 MiB；选择符合大小限制的原件。",
        415: "请选择 WAV 或 M4A 录音。",
        422: "重新选择并核对原件，确认内容可读取且未改动。",
        503: "检查电脑接收状态、加密库与磁盘，恢复后按原范围重试。",
        507: "释放电脑磁盘空间，重新核对后继续待传录音。",
    }

    def __init__(self, window, button, label, row, table, fill):
        super().__init__()
        self.window = window
        self.core = SyncCore(window.store)
        self.listener = None
        self.fill = fill
        self.table = table
        self.status_dialog = None
        self.receipt_dialog = None
        self.daily_dialog = None
        self.report_dialog = None
        self.ids = []
        self.copied = None
        self.version = -1
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setAccessibleName("设备同步操作和配对设备")
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setSpacing(8)
        self.scroll.setWidget(panel)
        outer.addWidget(self.scroll)
        self.address = QComboBox()
        self.address.setMinimumWidth(170)
        self.scan = button("刷新地址", self.scan_hosts)
        self.toggle = button("开启接收", self.toggle_service, "primary")
        self.status = label("接收已关闭", "metric")
        layout.addLayout(row(self.status, None, self.address, self.scan, self.toggle))
        self.notice = label("只在可信的专用网络开启。锁屏、睡眠或退出将停止接收，已配对设备会保留。")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.audio = QCheckBox("本次允许已配对设备发送录音原件")
        self.audio.setEnabled(False)
        self.audio.toggled.connect(self.allow_audio)
        self.media_state = label("")
        self.clean = button("清理未关联录音", self.cleanup)
        layout.addLayout(row(self.audio, self.media_state, None, self.clean))
        card = QFrame()
        card.setObjectName("card")
        content = QHBoxLayout(card)
        content.setContentsMargins(16, 10, 16, 10)
        self.image = QLabel("暂无配对码")
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setFixedSize(210, 210)
        content.addWidget(self.image)
        right = QVBoxLayout()
        content.addLayout(right, 1)
        self.title = label("连接手机或手表", "metric")
        right.addWidget(self.title)
        help_text = label("设备与电脑接入同一可信局域网。手机扫码配对，手表发现电脑后核对指纹并输入数字码。")
        help_text.setWordWrap(True)
        right.addWidget(help_text)
        self.pin = QLineEdit()
        self.pin.setReadOnly(True)
        self.pin.setPlaceholderText("开启后显示证书指纹")
        self.pin.setStyleSheet("font: 12px Consolas; background:#f4f7fb; padding:5px; border:none")
        right.addWidget(self.pin)
        self.secret = label("配对码有效期 5 分钟，仅可使用一次。")
        self.secret.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right.addWidget(self.secret)
        self.generate = button("生成配对码", self.issue, "primary")
        self.watch = button("手表数字码",lambda:self.issue(True))
        self.watch.setEnabled(False)
        self.copy = button("复制配对串", self.copy_pair)
        self.clear = button("取消配对码", self.cancel)
        right.addLayout(row(self.generate, self.watch, self.copy, self.clear, None))
        right.addLayout(row(button("配对步骤", self.show_pair_steps), None))
        layout.addWidget(card)
        self.count = label("")
        self.remove = button("撤销选中设备", self.revoke, "danger")
        self.details = button("设备详情与历史", self.show_device_history)
        layout.addLayout(row(self.count, None, self.details, button("联调报告与复测",self.show_diagnostics), self.remove))
        self.day_details = button("日期核对", self.show_daily_status)
        layout.addLayout(row(self.day_details, None))
        self.devices = table(["设备名称", "类型", "最近确认", "累计新增", "重复跳过", "过期跳过", "本次异常"])
        self.devices.setSelectionMode(QAbstractItemView.SingleSelection)
        self.devices.itemSelectionChanged.connect(self.selection)
        layout.addWidget(self.devices, 1)
        self.hint = label("")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self.selection)
        self.clock_timer.start(30000)
        self.generate.setEnabled(False)
        self.cancel()
        self.refresh()

    def diagnostic_report(self):
        """Only fixed labels, booleans and aggregate counters. No identifiers or endpoint details."""
        devices = list(self.core.devices.values())
        watches = sum(bool(d.get("watch")) for d in devices)
        linked = sum(bool(d["last"]) for d in devices)
        live = self.listener is not None
        discovery = live and self.listener.udp is not None
        history = self.core.history
        lines = [f"LifeTrace {VERSION}  /  Windows 联调报告",
                 "局域网接收  " + ("已开启" if live else "未开启"),
                 "设备发现  " + ("已开启" if discovery else "未开启"),
                 "录音原件  " + ("允许接收" if live and self.core.media.enabled else "未开启"),
                 f"已配对  手机 {len(devices)-watches}  ·  手表 {watches}  ·  有上报记录 {linked}",
                 "累计  "+"  ·  ".join(f"{label} {sum(d[k] for d in devices)}"
                     for label,k in (("新增","inserted"),("重复","duplicates"),("过期","expired"))),
                 f"本次运行最近 {len(history)} 次异常或重试  ·  失败 {sum(t.status>=400 for t in history)}"
                 f"  ·  重试或续传 {sum(t.retry for t in history)}"]
        for t in list(history)[-5:]:
            channel = t.channel if t.channel in ("配对", "数据", "录音", "状态") else "请求"
            reason = ("日期超出保留期" if t.reason == "日期超出保留期" else
                      REASONS.get(t.status, "请求失败") if t.status >= 400 else "重试或续传成功")
            lines.append(f"{channel}  ·  HTTP {t.status}  ·  {reason}")
        lines.extend(["", "统计范围",
                      "仅统计到达 Windows 的请求。手机待发事件、手表和手机的待传录音及设备权限须在设备端查看。",
                      "设备连接及短时钟估计以设备端主动检查为准。"])
        lines += ["", "设备自检（近 10 分钟的匿名汇总；缺报未知）"]
        for source, label in diagnostics.SOURCES.items():
            status = {name: 0 for name in diagnostics.CHECK_STATES}
            queued = awaiting = stale = windows_errors = 0
            windows_counts = dict(inserted=0, duplicates=0, expired=0)
            queue_known = awaiting_known = windows_known = False
            for key, dev in self.core.devices.items():
                if dev.get("watch") and source != "recording":
                    continue
                row = self.core.source_status(key)[source]
                check = row["device"] if live else None
                received = row["windows"] if live else None
                if received:
                    if received["state"] in ("confirmed","expired"):
                        windows_known = True
                        for metric in windows_counts:
                            windows_counts[metric] += received.get(metric,0)
                    elif received["state"] == "error":
                        windows_errors += 1
                if check is None:
                    status["unknown"] += 1
                    stale += int(live and row["stale"])
                    continue
                status[check.state] += 1
                if check.queued is not None:
                    queued += check.queued
                    queue_known = True
                if check.awaiting is not None:
                    awaiting += check.awaiting
                    awaiting_known = True
            states = " · ".join(f"{diagnostics.CHECK_STATES[k]} {n} 台"
                               for k, n in status.items() if n) or "未知"
            counted = (f" · 已上报排队 {queued}" if queue_known else "")
            counted += (f" · 已上报等待确认 {awaiting}" if awaiting_known else "")
            if stale:
                counted += f" · 摘要过期 {stale} 台"
            windows_line = (f"新增 {windows_counts['inserted']} · 重复 {windows_counts['duplicates']}"
                            f" · 过期 {windows_counts['expired']}" if windows_known else "确认未知")
            if windows_errors:
                windows_line += f" · 最新接收失败 {windows_errors} 台"
            lines.append(f"{label}：设备 {states}{counted}；Windows 各设备末次结果 {windows_line}")
        lines += ["设备自报与 Windows 确认分别统计，不能相减推算丢包。",
                  "", "复测清单"]
        lines.append("在已配对设备明确核对范围后点「发送自检摘要」，在 Windows 设备详情逐类核对。")
        lines.append("读到零条与读取失败不同；健康权限撤销后可独立检查应用使用。")
        lines.append("自检不是同步或在线证明；旧设备、离线、摘要过期或已停收时，缺报一律未知。")
        if not live:
            lines.append("在可信的专用网络开启接收。锁屏、睡眠和退出会停止接收。")
        elif not discovery:
            lines.append("手机可用配对串。手表发现需要检查 UDP 47832 和网络隔离。")
        if not devices:
            lines.append("先配对手机或手表。请勿转发配对串或数字码。")
        else:
            lines.append("在已配对设备点「检查电脑连接」，查询配对、接收状态及短时钟估计。")
        if live and not self.core.media.enabled:
            lines.append("需要发送录音时，请单独勾选接收原件。")
        if any(d["expired"] for d in devices) or any(t.reason == "日期超出保留期" for t in history):
            lines.append("存在超出保留期的记录，请核对日期、系统时钟和保留天数。")
        for status in sorted({t.status for t in history}.intersection(SyncPage.REPORT_ADVICE)):
            lines.append(f"HTTP {status}  ·  " + SyncPage.REPORT_ADVICE[status])
        lines.append("网络中断后，恢复同一地址和接收授权，再在设备端核对待发条数并重试；录音需重新确认。")
        lines.extend(["", "配对步骤", *SyncPage.PAIR_STEPS])
        return "\n".join(lines)

    def show_pair_steps(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle("配对步骤")
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText("\n\n".join(self.PAIR_STEPS) + "\n\n请勿转发配对串或数字码。")
        dialog.exec()

    def show_diagnostics(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("匿名联调报告与复测清单")
        self.report_dialog = dialog
        dialog.resize(660, 490)
        layout = QVBoxLayout(dialog)
        preview = QPlainTextEdit(self.diagnostic_report(), dialog)
        preview.setReadOnly(True)
        preview.setAccessibleName("匿名联调报告")
        layout.addWidget(preview)
        buttons = QDialogButtonBox(dialog)
        buttons.addButton("复制报告", QDialogButtonBox.ActionRole).clicked.connect(
            lambda: QApplication.clipboard().setText(self.diagnostic_report()))
        buttons.addButton("保存 TXT…", QDialogButtonBox.ActionRole).clicked.connect(
            lambda: self.save_diagnostics(dialog, self.diagnostic_report,
                                          allowed=lambda: dialog.isVisible()))
        buttons.addButton("关闭", QDialogButtonBox.RejectRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        timer = QTimer(dialog)
        def update():
            current = self.diagnostic_report()
            if current != preview.toPlainText():
                preview.setPlainText(current)
        timer.timeout.connect(update)
        timer.start(1000)
        try:
            dialog.exec()
        finally:
            timer.stop()
            self.report_dialog = None
            dialog.deleteLater()

    @staticmethod
    def save_diagnostics(parent, report, allowed=lambda: True):
        path, _ = QFileDialog.getSaveFileName(parent, "保存匿名联调报告", "LifeTrace-诊断.txt", "文本文件 (*.txt)")
        if not path or not allowed():
            return
        output = QSaveFile(path)
        content = ((report() if callable(report) else report) + "\n").encode("utf-8")
        if not output.open(QIODevice.WriteOnly) or output.write(content) != len(content) or not output.commit():
            QMessageBox.warning(parent, "保存失败", "请检查目标目录、写入权限和可用空间。")

    def allow_audio(self, enabled):
        try:
            self.core.media.allow(enabled and self.listener is not None)
        except (OSError, ValueError):
            self.audio.setChecked(False)
            QMessageBox.warning(self,"无法接收录音","请检查本机加密库目录及可用空间。")
        if not self.core.media.enabled:
            self.core.clear_recording_checks()
        self.media_state.setText("仅限 WAV / M4A，单个 32 MiB" if self.core.media.enabled else "")

    def cleanup(self):
        media = self.core.media
        try:
            files = set(media.unused()+media.parts())
            if not files:
                QMessageBox.information(self,"录音清理","没有未关联原件或未完成的传输。")
                return
            size = sum(p.stat().st_size for p in files)
            if not self.window.confirm("清理录音文件", f"永久清理 {len(files)} 个未关联原件及传输分片，共 {size/1048576:.2f} MiB？清理后无法续传。已关联录音、手机和手表原件不受影响。"):
                return
            self.allow_audio(False)
            for p in files.intersection(media.unused()+media.parts()):
                p.unlink(missing_ok=True)
            self.media_state.setText("清理完成")
        except OSError:
            QMessageBox.warning(self,"清理未完成","请检查录音文件是否被占用。")

    def scan_hosts(self):
        self.address.clear()
        self.address.addItems(addresses())
        self.toggle.setEnabled(bool(self.address.count()))
        if not self.address.count():
            self.address.setPlaceholderText("未找到局域网")
            self.notice.setText("请先连接专用网络，再刷新地址。仅支持 10、172.16–31、192.168 私有 IPv4 地址。")
        else:
            self.notice.setText("只在可信的专用网络开启。锁屏、睡眠或退出将停止接收，已配对设备会保留。")

    def toggle_service(self):
        if self.listener:
            self.stop()
            return
        self.start(self.address.currentText())

    def start(self, host, port=47831, discovery=47832):
        if self.listener:
            return
        try:
            self.listener = Listener(self.core, host, port, discovery)
        except (OSError, ValueError, sqlite3.Error):
            self.notice.setText("开启失败，请刷新地址，检查端口是否被占用及本地库是否可写。")
            return
        self.toggle.setText("停止接收")
        self.status.setText("正在接收")
        self.pin.setText(self.listener.endpoint.split("|")[3])
        self.pin.setCursorPosition(0)
        self.scan.setEnabled(False)
        self.address.setEnabled(False)
        self.generate.setEnabled(True)
        self.watch.setEnabled(True)
        self.audio.setEnabled(self.core.media.root is not None)
        self.clean.setEnabled(False)
        mode = "已开启设备发现" if self.listener.udp else "设备发现不可用，可用配对串连接"
        self.notice.setText(f"HTTPS   {host}:{self.listener.server.server_port}   ·   {mode}   ·   请仅在专用网络使用，锁屏即停止。")
        self.timer.start(80)

    def issue(self, watch=False):
        self.cancel()
        code = self.core.issue(watch)
        if watch:
            self.image.setObjectName("metric")
            self.image.setText(code[:5]+" "+code[5:])
            self.secret.setText("请在手表点「发现并配对电脑」，逐字核对指纹后输入左侧数字。限 5 次。")
        else:
            self.image.setPixmap(qr_image(self.listener.endpoint+"|"+code))
            self.secret.setText("一次性码   "+code)
            self.copy.setEnabled(True)
        self.clear.setEnabled(True)
        self.generate.setText("重新生成")
        self.tick()

    def copy_pair(self):
        if not self.core.code or self.core.deadline <= time.monotonic():
            self.cancel()
            return
        self.copied = self.listener.endpoint+"|"+self.core.code
        QApplication.clipboard().setText(self.copied)
        self.copy.setText("已复制")

    def cancel(self):
        self.core.cancel()
        if self.copied and QApplication.clipboard().text() == self.copied:
            QApplication.clipboard().clear()
        self.copied = None
        self.copy.setText("复制配对串")
        self.copy.setEnabled(False)
        self.clear.setEnabled(False)
        self.generate.setText("生成配对码")
        self.secret.setText("配对码有效期 5 分钟，仅可使用一次。请勿转发或截图。")
        self.image.setText("暂无配对码")
        self.image.setObjectName("")
        self.title.setText("连接手机或手表")

    def tick(self):
        listener = self.listener
        if not listener:
            return
        listener.pump()
        if self.core.media.progress:
            self.media_state.setText(self.core.media.progress)
        if self.clear.isEnabled():
            left = int(self.core.deadline-time.monotonic())+1
            if not self.core.code or left <= 0:
                self.cancel()
            else:
                mode = "等待手表配对" if self.core.watch else "等待手机配对"
                self.title.setText(f"{mode}   {left//60:02}:{left%60:02}")
        if self.version != self.core.version:
            self.refresh()
            if self.window.tabs.currentWidget() == self.window.hub and not self.window.hub.busy():
                self.window.hub.reload()

    @staticmethod
    def shown_time(value):
        if value:
            try:
                return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError, OverflowError):
                pass
        return "未知"

    def selected_device(self):
        i = self.devices.currentRow()
        return self.ids[i] if self.devices.selectedItems() and 0 <= i < len(self.ids) else None

    def device_details(self, key):
        # Local detail view uses the selected row rather than exposing its full device identifier.
        d = self.core.devices[key]
        lines = ["本机接收确认（不代表原始设备所有数据已同步）",
                 "最近数据确认：" + self.shown_time(d.get("last_data")),
                 "最近录音确认：" + self.shown_time(d.get("last_media"))]
        if d.get("last") and not d.get("last_data") and not d.get("last_media"):
            lines.append("旧版确认（未区分来源）：" + self.shown_time(d["last"]))
        lines.extend(["设备主动检查时钟：" + self.core.clock_summary(key),
                      "时钟估计仅为自愿上报的诊断，不等同于采集时刻，不改写记录。",
                      "最近接收摘要（成功确认可跨重启；错误仅本次运行）"])
        history = self.core.device_history(key)
        for item in history:
            channel = "录音" if item["channel"] == "media" else "数据"
            prefix = self.shown_time(item["at"])+"  ·  "+channel
            if "status" in item:
                lines.append(f"{prefix}  HTTP {item['status']}  ·  {item['hint']}")
            elif channel == "数据":
                lines.append(f"{prefix}  已确认 · 新增 {item['inserted']} / 重复 {item['duplicates']} / 过期 {item['expired']}")
            else:
                lines.append(prefix+"  已确认")
        if not history:
            lines.append("暂无接收摘要。离线、令牌失效及设备排队情况仅在设备端可核对。")
        return "\n".join(lines)

    @staticmethod
    def device_state(row):
        check = row["device"]
        if check is None:
            return "摘要过期 · 未知" if row["stale"] else "未知 · 未上报或过期"
        queued = "未知" if check.queued is None else str(check.queued)
        awaiting = "未知" if check.awaiting is None else str(check.awaiting)
        return diagnostics.CHECK_STATES[check.state] + f"\n排队 {queued} · 等待确认 {awaiting}"

    @staticmethod
    def windows_state(row):
        item = row["windows"]
        if item is None:
            return "未知 · 本次无记录"
        state = item["state"]
        if state == "confirmed":
            return f"已确认新增 {item['inserted']}\n重复 {item['duplicates']} · 过期 {item['expired']}"
        if state == "error":
            return "接收失败 · " + REASONS.get(item["status"], "请求未完成")
        return {"expired": "已过期 · 未导入", "awaiting": "分片待完成 · 等待确认",
                "cancelled": "已取消传输"}[state]

    def source_rows(self, key):
        return [(diagnostics.RECEIPT_SOURCES[name], self.device_state(row), self.windows_state(row))
                for name, row in self.core.source_status(key).items()]

    def recording_rows(self, key):
        rows = []
        for entry in self.core.recording_status(key):
            state,advice = diagnostics.RECORDING_STATES[entry["state"]]
            if entry["offset"] is not None:
                state += f' · {entry["offset"]}/{entry["size"]} 字节'
            waiting = "端侧待传 / 待确认" if entry["awaiting"] else "端侧未声明待确认"
            rows.append((entry["title"]+"\n摘要 "+entry["fingerprint"],state,waiting,advice))
        if not rows:
            rows.append(("未知", "未上报、旧端、已过期或未开放接收", "未知", "在已配对设备选择待传项并确认查询"))
        return rows

    def show_recording_status(self, key):
        if key not in self.core.devices or self.receipt_dialog is not None:
            return
        owner = self.core.devices[key]["owner"]
        dialog = QDialog(self)
        self.receipt_dialog = dialog
        dialog.setWindowTitle("逐条录音收件 · 当前配对")
        dialog.resize(750, 495)
        layout = QVBoxLayout(dialog)
        hint = QLabel("只显示端侧明确同意核对的待传录音（10 分钟有效）。核对时状态不代表持续在线；"
                      "未收到最终确认的录音仍留在设备待传列表。原件不自动删除、改动或上传。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        receipt = self.table(["设备已选录音", "Windows 核对时状态", "端侧上报", "操作建议"])
        receipt.setAccessibleName("逐条录音收件核对")
        receipt.verticalHeader().setDefaultSectionSize(72)
        receipt.setWordWrap(True)
        layout.addWidget(receipt)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, parent=dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        timer = QTimer(dialog)
        previous = None
        def update():
            nonlocal previous
            if self.core.devices.get(key, {}).get("owner") != owner:
                dialog.reject()
                return
            rows = self.recording_rows(key)
            if rows != previous:
                self.fill(receipt, rows)
                previous = rows
        timer.timeout.connect(update)
        timer.start(1000)
        update()
        try:
            dialog.exec()
        finally:
            timer.stop()
            self.receipt_dialog = None
            dialog.deleteLater()

    def daily_rows(self, key):
        rows = []
        for entry in self.core.daily_status(key):
            off = entry["offset"]
            hr, minute = divmod(abs(off), 60)
            zone = f"UTC{'+' if off >= 0 else '-'}{hr:02}:{minute:02}"
            counts = entry["counts"]
            if counts is None:
                state = "无法判断"
                next_step = "在原配对手机核对所选来源权限及读取状态后再试；没有当前配对凭据的日期不作缺失推断。"
            else:
                state = (f"已核验 {counts['verified']} · 可补传 {counts['missing']} · 冲突 {counts['conflict']}\n"
                         f"保留期外 {counts['expired']} · 无法判断 {counts['unknown']}")
                if counts["conflict"]:
                    next_step = "同标识版本不符：核对原记录，不覆盖；可在手机只补传可核验的缺项。"
                elif counts["missing"]:
                    next_step = "在原配对手机确认该日、来源和缺项笔数后补传。"
                elif counts["expired"]:
                    next_step = "核对电脑的该来源保留期，不补传保留期外记录。"
                elif counts["unknown"]:
                    next_step = "部分记录无法核验；核对时区和授权，勿用两端总数相减。"
                else:
                    next_step = "仅表示手机本次选读记录已核对，不推断其他日期或记录。"
            rows.append((f"{entry['day']} {zone}\n{daily_receipts.SOURCES[entry['source']]}",
                         self.shown_time(entry["at"]), state, next_step))
        if not rows:
            rows.append(("未知", "未知", "无法判断",
                         "在原配对手机选择「按日核对补传」。旧端、未上报、过期或停收不推断缺失。"))
        return rows

    def show_daily_status(self):
        key = self.selected_device()
        entry = self.core.devices.get(key)
        if entry is None or entry.get("watch") or self.daily_dialog is not None:
            return
        owner = entry["owner"]
        dialog = QDialog(self)
        self.daily_dialog = dialog
        dialog.setWindowTitle("日期核对 · 当前手机配对")
        dialog.resize(745, 470)
        layout = QVBoxLayout(dialog)
        hint = QLabel("由手机前台主动选择一天及一个来源。这里只显示五分钟内完成的核对或未知状态，"
                      "不显示应用名、健康数值、身份或原始事件。仅在手机明确确认后补传。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        view = self.table(["日期与来源", "本机核验时间", "核对状态", "下一步"])
        view.setAccessibleName("当前配对日期核对")
        view.setWordWrap(True)
        view.verticalHeader().setDefaultSectionSize(80)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, parent=dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        timer = QTimer(dialog)
        previous = None
        def update():
            nonlocal previous
            if (self.core.devices.get(key, {}).get("owner") != owner
                    or self.selected_device() != key):
                dialog.reject()
                return
            rows = self.daily_rows(key)
            if rows != previous:
                self.fill(view, rows)
                previous = rows
        timer.timeout.connect(update)
        update()
        timer.start(1000)
        try:
            dialog.exec()
        finally:
            timer.stop()
            self.daily_dialog = None
            dialog.deleteLater()

    def show_device_history(self):
        key = self.selected_device()
        if key not in self.core.devices or self.status_dialog is not None:
            return
        owner = self.core.devices[key]["owner"]
        dialog = QDialog(self)
        self.status_dialog = dialog
        dialog.setWindowTitle("选中设备详情 · 逐来源联调")
        dialog.resize(700, 520)
        layout = QVBoxLayout(dialog)
        hint = QLabel("设备摘要以本机收到的时刻计，10 分钟后过期，不证明设备当前在线；"
                      "Windows 侧仅统计实际收到的请求。两栏不能相减推算丢包。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        view = self.table(["来源", "设备主动自检", "Windows 本次接收"])
        view.setAccessibleName("逐来源设备主动自检和 Windows 接收结果")
        view.verticalHeader().setDefaultSectionSize(46)
        layout.addWidget(view, 2)
        receipt_button = QPushButton("逐条录音收件", dialog)
        receipt_button.clicked.connect(lambda: self.show_recording_status(key))
        layout.addWidget(receipt_button)
        history = QPlainTextEdit(dialog)
        history.setReadOnly(True)
        history.setAccessibleName("旧版与本机接收历史")
        layout.addWidget(history, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, parent=dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        timer = QTimer(dialog)

        previous = None
        def update():
            nonlocal previous
            if self.core.devices.get(key, {}).get("owner") != owner:
                dialog.reject()
                return
            rows = self.source_rows(key)
            if rows != previous:
                self.fill(view, rows)
                previous = rows
            detail = self.device_details(key)
            if detail != history.toPlainText():
                history.setPlainText(detail)

        timer.timeout.connect(update)
        timer.start(1000)
        update()
        try:
            dialog.exec()
        finally:
            timer.stop()
            self.status_dialog = None
            dialog.deleteLater()

    def selection(self):
        key = self.selected_device()
        chosen = key in self.core.devices
        self.remove.setEnabled(chosen)
        self.details.setEnabled(chosen)
        self.day_details.setEnabled(chosen and not self.core.devices[key].get("watch"))
        if not chosen:
            hint = "选择设备查看确认时间、本次运行异常和时钟提示。未收到请求的设备状态未知。"
        else:
            hint = (self.core.advice(key) or "本次运行没有待处理的已接收上传错误。") + "\n"
            hint += "时钟：" + self.core.clock_summary(key)
        self.hint.setText(hint)

    def refresh(self):
        self.version = self.core.version
        index = self.devices.currentRow()
        previous = self.ids[index] if self.devices.selectedItems() and 0 <= index < len(self.ids) else None
        self.ids = list(self.core.devices)
        cells = []
        for key in self.ids:
            d = self.core.devices[key]
            last = datetime.fromisoformat(d["last"]).astimezone().strftime("%m-%d %H:%M:%S") if d["last"] else "等待同步"
            cells.append((d["name"], "手表" if d.get("watch") else "手机", last, d["inserted"], d["duplicates"], d["expired"],
                          "需处理" if self.core.advice(key) else "—"))
        self.fill(self.devices, cells)
        for i, key in enumerate(self.ids):
            self.devices.item(i, 6).setToolTip(self.core.advice(key))
        if previous in self.ids:
            self.devices.selectRow(self.ids.index(previous))
        self.count.setText(f"已配对 {len(cells)} 台 · 待处理 {sum(bool(self.core.advice(k)) for k in self.ids)} 台")
        self.selection()

    def revoke(self):
        index = self.devices.currentRow()
        if index < 0 or not self.devices.selectedItems():
            return
        key = self.ids[index]
        owner = self.core.devices[key]["owner"]
        if not self.window.confirm("撤销设备", "确定停止接收选中设备的数据？已导入的记录保留。"):
            return
        if self.core.devices.get(key, {}).get("owner") != owner:
            return
        try:
            self.core.revoke(key)
        except (sqlite3.Error, OSError):
            self.stop()
            self.notice.setText("撤销未能保存，已暂停接收。请检查本地库可写后再次确认设备状态。")
        self.refresh()

    def reset_after_restore(self):
        """A confirmed restore requires fresh pairing; never flush stale in-memory settings."""
        self.stop()
        self.core.devices = self.window.store.get("sync_devices", {})
        self.core.feedback.clear()
        self.core.failures.clear()
        self.core.clocks.clear()
        self.core.history.clear()
        self.core._failures.clear()
        self.refresh()

    def stop(self):
        self.timer.stop()
        for dialog in (self.daily_dialog, self.receipt_dialog, self.status_dialog, self.report_dialog):
            if dialog is not None:
                dialog.reject()
        self.audio.setChecked(False)
        self.watch.setEnabled(False)
        self.audio.setEnabled(False)
        self.clean.setEnabled(True)
        self.cancel()
        if self.listener:
            self.listener.close()
            self.listener = None
        else:
            self.core.clear_diagnostics()
        self.pin.clear()
        self.address.setEnabled(True)
        self.scan.setEnabled(True)
        self.generate.setEnabled(False)
        self.toggle.setText("开启接收")
        self.status.setText("接收已关闭")
        self.notice.setText("只在可信的专用网络开启。锁屏、睡眠或退出将停止接收，已配对设备会保留。")
