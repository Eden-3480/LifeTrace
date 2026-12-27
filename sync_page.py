"""LifeTrace device management. The listener runs only for this unlocked session."""
from datetime import datetime
import sqlite3
import time

import qrcode
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFrame, QCheckBox, QMessageBox,
                               QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget)
from sync_server import SyncCore, Listener, addresses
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
    def __init__(self, window, button, label, row, table, fill):
        super().__init__()
        self.window = window
        self.core = SyncCore(window.store)
        self.listener = None
        self.fill = fill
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
        self.title = label("连接 Android 手机", "metric")
        right.addWidget(self.title)
        help_text = label("手机与电脑接入同一局域网。用系统扫码复制配对串，在手机端粘贴并确认。也可点「发现电脑」，核对证书指纹后手动补上一次性码。")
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
        layout.addWidget(card)
        self.count = label("")
        self.remove = button("撤销选中设备", self.revoke, "danger")
        self.details = button("设备详情与历史", self.show_device_history)
        layout.addLayout(row(self.count, None, self.details, button("联调报告",self.show_diagnostics), self.remove))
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
        lines.extend(f"{t.channel}  ·  {t.status}  ·  {t.reason}" for t in list(history)[-5:])
        lines.extend(["", "下一步"])
        if not live:
            lines.append("在可信的专用网络开启接收。锁屏、睡眠和退出会停止接收。")
        elif not discovery:
            lines.append("手机可用配对串。手表发现需要检查 UDP 47832 和网络隔离。")
        if not devices:
            lines.append("先配对手机或手表。请勿转发配对串或数字码。")
        else:
            lines.append("在已配对设备点「检查电脑连接」。这一步不会上传记录。")
        if live and not self.core.media.enabled:
            lines.append("需要发送录音时，请单独勾选接收原件。")
        if any(d["expired"] for d in devices):
            lines.append("存在超出保留期的记录，请核对日期、系统时钟和保留天数。")
        return "\n".join(lines)

    def show_diagnostics(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle("联调报告  /  配对计数及本次运行异常，未测试实际网络")
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(self.diagnostic_report())
        copy = dialog.addButton("复制报告",QMessageBox.ActionRole)
        dialog.addButton("关闭",QMessageBox.RejectRole)
        dialog.exec()
        if dialog.clickedButton() == copy:
            QApplication.clipboard().setText(dialog.text())

    def allow_audio(self, enabled):
        try:
            self.core.media.allow(enabled and self.listener is not None)
        except (OSError, ValueError):
            self.audio.setChecked(False)
            QMessageBox.warning(self,"无法接收录音","请检查本机加密库目录及可用空间。")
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
        self.title.setText("连接 Android 手机")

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

    def show_device_history(self):
        key = self.selected_device()
        if key not in self.core.devices:
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("选中设备详情 · 最近确认与本次运行异常")
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(self.device_details(key))
        dialog.exec()

    def selection(self):
        key = self.selected_device()
        chosen = key in self.core.devices
        self.remove.setEnabled(chosen)
        self.details.setEnabled(chosen)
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

    def stop(self):
        self.timer.stop()
        self.audio.setChecked(False)
        self.watch.setEnabled(False)
        self.audio.setEnabled(False)
        self.clean.setEnabled(True)
        self.cancel()
        if self.listener:
            self.listener.close()
            self.listener = None
        self.pin.clear()
        self.address.setEnabled(True)
        self.scan.setEnabled(True)
        self.generate.setEnabled(False)
        self.toggle.setText("开启接收")
        self.status.setText("接收已关闭")
        self.notice.setText("只在可信的专用网络开启。锁屏、睡眠或退出将停止接收，已配对设备会保留。")
