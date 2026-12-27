"""Timeline of the selected evidence, in the reference record's UTC offset."""

from datetime import datetime

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget, QToolTip

from cross_review import LABELS


class Timeline(QWidget):
    picked = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setAccessibleName("已选记录时间图，点色条查看原文，也可从左侧列表逐行查看")
        self.set_records(None, [], 0)

    def set_records(self, anchor, records, minutes):
        self.anchor = anchor
        self.lanes = {}
        self.targets = []
        self.setCursor(Qt.ArrowCursor)
        QToolTip.hideText()
        if anchor:
            self.lo = anchor.start.timestamp() - minutes * 60
            self.hi = anchor.end.timestamp() + minutes * 60
            if self.lo == self.hi:
                self.lo -= 30
                self.hi += 30
            self.lanes["参照"] = [(0, anchor)]
            for row, item in records:
                self.lanes.setdefault(LABELS[item.kind], []).append((row, item))
        self.setFixedHeight(30 + 19 * len(self.lanes))
        self.update()

    def paintEvent(self, event):
        self.targets.clear()
        if self.anchor is None or self.width() < 130:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        zone = self.anchor.start.tzinfo
        begin, end = [datetime.fromtimestamp(t, zone) for t in (self.lo, self.hi)]
        fmt = "%H:%M:%S" if begin.date() == end.date() else "%m-%d %H:%M"
        left, right = 64, self.width() - 6
        span = right - left
        painter.setPen(QColor("#526b80"))
        painter.drawText(left, 16, begin.strftime(fmt))
        last = end.strftime(fmt)
        x = right - painter.fontMetrics().horizontalAdvance(last)
        if x > left + painter.fontMetrics().horizontalAdvance(begin.strftime(fmt)):
            painter.drawText(x, 16, last)

        def position(t):
            return left + span * min(1, max(0, (t.timestamp() - self.lo) / (self.hi - self.lo)))

        for n, (label, rows) in enumerate(self.lanes.items()):
            y = 26 + 19 * n
            painter.setPen(QColor("#345168"))
            painter.drawText(2, y + 10, label)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#e9f0f5"))
            painter.drawRoundedRect(QRectF(left, y, span, 11), 4, 4)
            for index, item in rows:
                a, b = position(item.start), position(item.end)
                rect = QRectF(min(a, right - 4), y, max(4, b - a), 11)
                painter.setBrush(
                    QColor("#177c70" if n == 0 else "#447aba" if item.start != item.end else "#b87521")
                )
                painter.drawRoundedRect(rect, 3, 3)
                self.targets.append((rect, index, item))
        painter.end()

    def hit(self, position):
        return next(
            ((row, item) for rect, row, item in reversed(self.targets) if rect.contains(position)), None
        )

    def mouseMoveEvent(self, event):
        target = self.hit(event.position())
        self.setCursor(Qt.PointingHandCursor if target else Qt.ArrowCursor)
        if target:
            _, item = target
            QToolTip.showText(
                event.globalPosition().toPoint(), item.when(self.anchor.start.tzinfo), self
            )
        else:
            QToolTip.hideText()

    def mousePressEvent(self, event):
        target = self.hit(event.position())
        if target and event.button() == Qt.LeftButton:
            self.picked.emit(target[0])
