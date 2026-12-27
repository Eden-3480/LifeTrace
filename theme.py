"""Window-local night theme. Keep explicit legacy-only colors where needed."""
import re
from weakref import WeakKeyDictionary

from PySide6.QtCore import QObject, QEvent, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget, QTableWidget

PROPERTIES = re.compile(r"\b((?:alternate-|selection-)?background(?:-color)?|selection-color|color|border(?:-[\w-]+)?)\s*:\s*([^;{}]+)", re.I)
COLORS = re.compile(r"#[0-9a-fA-F]{6}\b|\bwhite\b|\bblack\b", re.I)


def intensity(name):
    c = QColor(name)
    return (c.red()*0.2126+c.green()*0.7152+c.blue()*0.0722)


def dark_style(style):
    def property_(m):
        kind, value = m.groups()
        def recolor(c):
            raw = c.group()
            lum = intensity(raw)
            if kind == "color" or kind == "selection-color":
                return "#dce6f0" if lum < 112 else "#c3d2df" if lum < 162 else raw
            if kind.startswith("border"):
                return "#455667" if lum >= 150 else raw
            if kind == "selection-background-color":
                return "#254c52"
            if lum > 205:
                return "#182734" if raw.lower() in ("white","#ffffff") else "#233443"
            if lum > 160:
                return "#294953"
            return raw
        return f"{kind}:"+COLORS.sub(recolor,value)
    return PROPERTIES.sub(property_, style)


def palette():
    p = QPalette()
    for role, color in (
        (QPalette.Window, "#182734"), (QPalette.WindowText, "#dce6f0"),
        (QPalette.Base, "#182734"), (QPalette.AlternateBase, "#233443"),
        (QPalette.Text, "#dce6f0"), (QPalette.Button, "#233443"),
        (QPalette.ButtonText, "#dce6f0"), (QPalette.Highlight, "#254c52"),
        (QPalette.HighlightedText, "#f1f6f8"), (QPalette.ToolTipBase, "#304453"),
        (QPalette.ToolTipText, "#f1f6f8"), (QPalette.PlaceholderText, "#96a9ba"),
        (QPalette.Link, "#73bfce"),
    ):
        p.setColor(role, QColor(color))
    p.setColor(QPalette.Disabled,QPalette.Text,QColor("#99aabb"))
    p.setColor(QPalette.Disabled,QPalette.ButtonText,QColor("#99aabb"))
    return p


SUPPLEMENT = """
QLineEdit,QPlainTextEdit,QTextEdit,QListWidget,QTreeWidget,QComboBox QAbstractItemView {
 background:#182734; color:#dce6f0; selection-background-color:#254c52;
 selection-color:#f1f6f8; border:1px solid #455667; border-radius:5px }
QLineEdit:disabled,QPlainTextEdit:disabled {background:#233443;color:#99aabb}
QPushButton:focus,QLineEdit:focus,QComboBox:focus,QDateEdit:focus {border:1px solid #73bfce}
QToolTip {background:#304453;color:#f1f6f8;border:1px solid #455667}
"""
LIGHT_TABLE = """
QTableWidget {background:white;color:#19324a;alternate-background-color:#f9fbfe;
 selection-background-color:#d5f4ed;selection-color:#19324a}
QHeaderView::section {background:#e8eff6;color:#38516a}
"""


class Theme(QObject):
    def __init__(self, window, base):
        super().__init__(window)
        self.window, self.base = window, base
        self.window.setProperty("lifetrace_night",False)
        self.original_window = window.styleSheet()
        self.light_palette = window.palette()
        self.saved = WeakKeyDictionary()
        self.active = False
        self.pending = False
        self.installed = False
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self.refresh)

    def _legacy(self, widget):
        # QColor literals in these custom plots/tables are not palette-aware.
        if widget in (getattr(self.window.hub,"sources",None),
                      getattr(self.window.memory_page.cross_review,"table",None)):
            return LIGHT_TABLE
        return ""

    def refresh(self):
        self.pending = False
        if not self.active:
            return
        for widget in self.window.findChildren(QWidget):
            style = widget.styleSheet()
            legacy = self._legacy(widget)
            previous = self.saved.get(widget)
            if previous and style == previous[1]:
                continue
            if not style and not legacy:
                continue
            original = style
            target = original + legacy if legacy else dark_style(original)
            if "#sideRail" in original:
                target += ("QFrame#sideRail QPushButton:checked {background:#2c5253;color:#f1faf7;"
                           "border:1px solid #579c94} QFrame#sideRail QPushButton:hover "
                           "{background:#304c54;border-color:#579c94}")
            self.saved[widget] = (original, target)
            if style != target:
                widget.setStyleSheet(target)

    def _owned(self, widget):
        while widget is not None:
            if widget is self.window:
                return True
            widget = widget.parent()
        return False

    def eventFilter(self, watched, event):
        if (self.active and not self.pending and event.type() == QEvent.Show
                and isinstance(watched, QWidget) and self._owned(watched)):
            self.pending = True
            self.refresh_timer.start(0)
        return super().eventFilter(watched, event)

    def apply(self, dark):
        dark = bool(dark)
        if self.active == dark:
            return
        self.active = dark
        self.window.setProperty("lifetrace_night",dark)
        if dark:
            QApplication.instance().installEventFilter(self)
            self.installed = True
            self.window.setPalette(palette())
            self.window.setStyleSheet(dark_style(self.base) + SUPPLEMENT)
            self.refresh()
        else:
            self._stop_refresh()
            # Existing widgets originally had their own light style or inherited
            # the app style; restore exactly what they used before night mode.
            for widget, (original, target) in list(self.saved.items()):
                try:
                    if widget.styleSheet() == target:
                        widget.setStyleSheet(original)
                except RuntimeError:
                    pass
            self.saved.clear()
            self.window.setStyleSheet(self.original_window)
            self.window.setPalette(self.light_palette)

    def _stop_refresh(self):
        self.refresh_timer.stop()
        self.pending = False
        if self.installed:
            QApplication.instance().removeEventFilter(self)
            self.installed = False

    def close(self):
        # A closed window must never keep a global Qt event hook or a
        # queued recursive repolish callback, even if wrappers survive.
        self.apply(False)
        self._stop_refresh()
