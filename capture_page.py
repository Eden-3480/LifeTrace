"""Time-limited, foreground-only Windows OCR. No desktop capture fallback."""
import ctypes as c
from ctypes import wintypes as wt
from datetime import datetime
import hashlib
import os
import time

from PySide6.QtCore import Qt, QTimer, QThread, QBuffer, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                               QLabel, QSpinBox, QPlainTextEdit)
import memory
import windows as win
import ocr

gdi = c.WinDLL("gdi32")
rect = win.bind(win.user, "GetClientRect", wt.BOOL, wt.HWND, c.POINTER(wt.RECT))
draw = win.bind(win.user, "PrintWindow", wt.BOOL, wt.HWND, wt.HDC, wt.UINT)
get_dc = win.bind(win.user, "GetDC", wt.HDC, wt.HWND)
release = win.bind(win.user, "ReleaseDC", c.c_int, wt.HWND, wt.HDC)
compatible = win.bind(gdi, "CreateCompatibleDC", wt.HDC, wt.HDC)
bitmap = win.bind(gdi, "CreateCompatibleBitmap", wt.HANDLE, wt.HDC, c.c_int, c.c_int)
select = win.bind(gdi, "SelectObject", wt.HANDLE, wt.HDC, wt.HANDLE)
delete = win.bind(gdi, "DeleteObject", wt.BOOL, wt.HANDLE)
delete_dc = win.bind(gdi, "DeleteDC", wt.BOOL, wt.HDC)


def target():
    hwnd = win.foreground()
    pid = wt.DWORD()
    if not hwnd or not win.get_pid(hwnd, c.byref(pid)) or pid.value == os.getpid():
        return None
    app, _ = win.current()
    if app and hwnd == win.foreground():
        return hwnd, pid.value, app


def client(hwnd):
    r = wt.RECT()
    if not rect(hwnd, c.byref(r)) or not (0 < r.right * r.bottom <= 20000000):
        raise RuntimeError
    dc = get_dc(hwnd)
    if not dc:
        raise RuntimeError
    mem = bmp = None
    try:
        mem = compatible(dc)
        bmp = bitmap(dc, r.right, r.bottom)
        old = select(mem, bmp) if mem and bmp else None
        if not old:
            raise RuntimeError
        try:
            if not draw(hwnd, mem, 3):  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
                raise RuntimeError
        finally:
            select(mem, old)
        image = QImage.fromHBITMAP(bmp).convertToFormat(QImage.Format_RGB32)
        if image.isNull():
            raise RuntimeError
        return image
    finally:
        if mem:
            delete_dc(mem)
        if bmp:
            delete(bmp)
        release(hwnd, dc)


def encode(image, margins):
    left, top, right, bottom = margins
    w, h = image.width(), image.height()
    x, y = w*left//100, h*top//100
    region = image.copy(x, y, w*(100-right)//100-x, h*(100-bottom)//100-y)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    if not region.save(buf, "PNG"):
        raise RuntimeError
    return bytes(buf.data())


class Scan(QThread):
    def __init__(self, parent, source, margins, last):
        super().__init__(parent)
        self.source, self.margins, self.digest = source, margins, last
        self.error = self.text = ""

    def valid(self):
        return not self.isInterruptionRequested() and win.unlocked() and target() == self.source

    def run(self):
        try:
            if not self.valid():
                return
            png = encode(client(self.source[0]), self.margins)
            digest = hashlib.sha256(png).digest()
            if self.valid() and digest != self.digest:
                self.digest = digest
                self.text = ocr.recognize(png)
        except Exception:
            self.error = "识别失败，已停止。请检查窗口是否支持采集及 Windows OCR 语言包。"


class CapturePage(QWidget):
    def __init__(self, w):
        super().__init__()
        self.w = w
        self.worker = self.source = None
        self.active = False
        self.seen = set()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        layout = QVBoxLayout(self)
        help_text = QLabel("先开启活动记录，点击选择后在 5 秒内切换到当前采集范围内的窗口。核对置顶按钮上的应用，点击才开始。"
                           "切换窗口、锁屏或暂停即停止。同一窗口内的其他标签页也可能被识别，请避开敏感内容。")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.controls = []
        for label, lo, hi, value, unit in [
                ("间隔",5,120,15," 秒"), ("时长",1,15,3," 分钟"),
                ("裁左",0,45,0,"%"), ("上",0,45,0,"%"), ("右",0,45,0,"%"), ("下",0,45,0,"%")]:
            box = QSpinBox()
            box.setRange(lo, hi)
            box.setValue(value)
            box.setSuffix(unit)
            self.controls.append(box)
            row.addWidget(QLabel(label))
            row.addWidget(box)
        self.start = QPushButton("选择前台窗口（5 秒后定位）")
        self.start.clicked.connect(self.prepare)
        layout.addWidget(self.start)
        self.status = QLabel("按窗口客户区比例自动裁剪，图像仅在内存中处理。停止后请核对文字再保存。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.draft = QPlainTextEdit()
        self.draft.setPlaceholderText("等待识别 · 重复内容自动跳过，锁屏清空未保存文字")
        layout.addWidget(self.draft)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.save_button = QPushButton("确认并保存为本机笔记")
        self.save_button.clicked.connect(self.save)
        self.clear_button = QPushButton("清空草稿")
        self.clear_button.clicked.connect(self.draft.clear)
        for b in (self.clear_button, self.save_button):
            actions.addWidget(b)
        self.banner = QPushButton()
        self.banner.setParent(self, Qt.Tool | Qt.WindowStaysOnTopHint |
                              Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.banner.setAttribute(Qt.WA_ShowWithoutActivating)
        self.banner.setStyleSheet("background:#ad2339;color:white;padding:13px;font-weight:bold")
        self.banner.clicked.connect(self.toggle)

    def busy(self):
        return self.worker is not None and self.worker.isRunning()

    def prepare(self):
        if not self.w.recording or not win.unlocked():
            self.status.setText("请先开启活动记录。")
            return
        if self.draft.toPlainText().strip():
            self.status.setText("请先保存或清空上一份草稿。")
            return
        self.deadline = time.monotonic()+5
        self.last = None
        self.seen.clear()
        self.enable(False)
        self.banner.setText("请切换到目标窗口 · 点击取消")
        self.banner.adjustSize()
        self.banner.move(self.screen().availableGeometry().topLeft())
        self.banner.show()
        self.timer.start(250)
        self.tick()

    def enable(self, state):
        for item in [*self.controls, self.start, self.save_button, self.clear_button]:
            item.setEnabled(state)
        self.draft.setReadOnly(not state)

    def toggle(self):
        if self.active or not self.source or not self.safe() or time.monotonic() >= self.deadline:
            self.stop()
            return
        self.active = True
        self.deadline = time.monotonic()+60*self.controls[1].value()
        self.next_scan = 0
        self.tick()

    def safe(self):
        return (self.w.recording and win.unlocked() and self.banner.isVisible()
                and not self.banner.isMinimized() and self.w.tracker.accepts(self.source[2])
                and target() == self.source)

    def tick(self):
        now = time.monotonic()
        if not win.unlocked():
            self.lock()
            return
        if not self.w.recording or not self.banner.isVisible():
            self.stop()
            return
        if not self.source:
            if now < self.deadline:
                return
            self.source = target()
            self.deadline = now+15
        if not self.source or not self.safe() or now >= self.deadline:
            self.stop()
            return
        label = "识别中 · 点击停止" if self.active else "点击开始识别"
        self.banner.setText(f"{self.source[2]} · {label} · {int(self.deadline-now)+1} 秒")
        self.banner.adjustSize()
        if self.active and now >= self.next_scan and self.worker is None:
            self.next_scan = now+self.controls[0].value()
            self.worker = Scan(self, self.source, [b.value() for b in self.controls[2:]], self.last)
            self.worker.finished.connect(self.finish)
            self.worker.start()

    def finish(self):
        job, self.worker = self.worker, None
        job.deleteLater()
        if not self.active:
            self.enable(True)
            return
        if not self.safe() or job.error or time.monotonic() >= self.deadline:
            self.stop()
            if job.error:
                self.status.setText(job.error)
            return
        self.last = job.digest
        key = " ".join(job.text.split())
        if key and key not in self.seen:
            self.seen.add(key)
            self.draft.appendPlainText(datetime.now().strftime("[%H:%M:%S]\n")+job.text+"\n")

    def stop(self):
        self.timer.stop()
        self.banner.hide()
        self.active = False
        self.source = None
        if self.worker:
            self.worker.requestInterruption()
        self.enable(self.worker is None)
        self.status.setText(f"已停止 · {len(self.seen)} 条不同内容。仅支持当前采集范围内的前台窗口。")
        self.seen.clear()
        self.last = None

    def lock(self):
        self.seen.clear()
        self.stop()
        self.draft.clear()

    def save(self):
        body = self.draft.toPlainText().strip()
        if body and not self.timer.isActive() and win.unlocked():
            try:
                memory.note(self.w.store.db, "窗口识别 "+datetime.now().strftime("%m-%d %H:%M"), body)
            except Exception:
                self.status.setText("保存失败，请检查本机存储。")
                return
            self.draft.clear()
            self.status.setText("已保存到本机笔记。")
