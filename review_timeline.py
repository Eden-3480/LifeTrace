"""Timeline of the selected evidence, in the reference record's UTC offset."""

from datetime import datetime

from PySide6.QtCore import QEvent, QRectF, Qt, Signal
from PySide6.QtGui import QPainter, QPen
from chart_theme import color as ink, accent
from PySide6.QtWidgets import QWidget, QToolTip

from cross_review import LABELS


class Timeline(QWidget):
    picked = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setAccessibleName("已选记录时间图，方向键选择记录，回车查看原文")
        self.setFocusPolicy(Qt.StrongFocus)
        self.set_records(None, [], 0)

    def set_records(self, anchor, records, minutes):
        self.anchor = anchor
        self.lanes = {}
        self.targets = []
        self.active = -1
        self.setAccessibleDescription("暂无所选记录")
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
            self.setAccessibleDescription(f"1 条参照与 {len(records)} 条已选依据")
        self.fit_height()
        self.update()

    def fit_height(self):
        height = self.fontMetrics().height()
        self.setFixedHeight(height + 12 + (height + 6) * len(self.lanes))

    def changeEvent(self, event):
        super().changeEvent(event)
        if hasattr(self, "lanes") and event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self.fit_height()

    def paintEvent(self, event):
        self.targets.clear()
        if self.anchor is None or self.width() < 130:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(),ink(self,"surface"))
        zone = self.anchor.start.tzinfo
        begin, end = [datetime.fromtimestamp(t, zone) for t in (self.lo, self.hi)]
        fmt = "%H:%M:%S" if begin.date() == end.date() else "%m-%d %H:%M"
        metrics = painter.fontMetrics()
        line_height = metrics.height() + 6
        left = max(metrics.horizontalAdvance(label) for label in self.lanes) + 12
        right = self.width() - 7
        span = right - left
        painter.setPen(ink(self,"muted"))
        painter.drawText(left, metrics.ascent() + 2, begin.strftime(fmt))
        last = end.strftime(fmt)
        x = right - metrics.horizontalAdvance(last)
        if x >= left + metrics.horizontalAdvance(begin.strftime(fmt)) + 8:
            painter.drawText(x, metrics.ascent() + 2, last)

        def position(t):
            return left + span * min(1, max(0, (t.timestamp() - self.lo) / (self.hi - self.lo)))

        for n, (label, rows) in enumerate(self.lanes.items()):
            baseline = line_height * (n + 1) + metrics.ascent()
            y = baseline - 10
            painter.setPen(ink(self,"text"))
            painter.drawText(2, baseline, label)
            painter.setPen(Qt.NoPen)
            painter.setBrush(ink(self,"track"))
            painter.drawRoundedRect(QRectF(left, y, span, 11), 4, 4)
            for index, item in rows:
                a, b = position(item.start), position(item.end)
                rect = QRectF(min(a, right - 4), y, max(4, b - a), 11)
                painter.setBrush(
                    accent(self,"#177c70" if n == 0 else "#447aba" if item.start != item.end else "#b87521")
                )
                painter.drawRoundedRect(rect, 3, 3)
                self.targets.append((rect, index, item))
        # The reference comes first, followed by chronological keyboard traversal.
        self.targets.sort(key=lambda target: (target[1] != 0, target[2].start, target[1]))
        if self.hasFocus() and 0 <= self.active < len(self.targets):
            rect,_,_=self.targets[self.active]
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(ink(self,"focus"),1.7))
            painter.drawRoundedRect(rect.adjusted(-1,-1,1,1),3,3)
        painter.end()

    def keyPressEvent(self,event):
        if self.targets and event.key() in (Qt.Key_Left,Qt.Key_Right,Qt.Key_Up,Qt.Key_Down,Qt.Key_Home,Qt.Key_End):
            if event.key()==Qt.Key_Home:
                self.active=0
            elif event.key()==Qt.Key_End:
                self.active=len(self.targets)-1
            else:
                step=1 if event.key() in (Qt.Key_Right,Qt.Key_Down) else -1
                self.active=((self.active if self.active>=0 else (-1 if step>0 else 0))+step)%len(self.targets)
            _,_,item=self.targets[self.active]
            self.setAccessibleDescription(item.when(self.anchor.start.tzinfo)+" "+item.title)
            self.update()
            event.accept()
        elif self.targets and event.key() in (Qt.Key_Return,Qt.Key_Enter,Qt.Key_Space):
            if self.active<0:
                self.active=0
            self.picked.emit(self.targets[self.active][1])
            event.accept()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self,event):
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self,event):
        super().focusOutEvent(event)
        self.update()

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
            self.active = next(i for i, (_, row, _) in enumerate(self.targets) if row == target[0])
            self.setAccessibleDescription(target[1].when(self.anchor.start.tzinfo) + " " + target[1].title)
            self.picked.emit(target[0])
