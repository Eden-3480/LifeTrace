"""Stable chart roles for the application's own light/dark preference."""
from PySide6.QtGui import QColor

PALETTES = {
 False: dict(surface="#ffffff", text="#263f57", muted="#526781", track="#eef3f8",
             grid="#d9e4ed", selected="#edf6f8", focus="#11695e",
             person="#d9f4ec", project="#dce9fc", location="#fceccf", task="#f2e6fc"),
 True: dict(surface="#182734", text="#dce6f0", muted="#b6c9d9", track="#304556",
            grid="#546b7b", selected="#2c5056", focus="#82d9cf",
            person="#28504a", project="#334b69", location="#594a28", task="#513763")
}


def night(widget):
    """Use only an explicitly applied window property, never change the OS theme."""
    while widget is not None:
        state = widget.property("lifetrace_night")
        if state is not None:
            return state is True
        widget = widget.parentWidget()
    return False


def color(widget, role):
    return QColor(PALETTES[night(widget)][role])


def rgb_linear(v):
    v = v / 255.0
    return v / 12.92 if v <= .04045 else ((v+.055)/1.055)**2.4


def contrast(a,b):
    def lum(c):
        c=QColor(c)
        return .2126*rgb_linear(c.red())+.7152*rgb_linear(c.green())+.0722*rgb_linear(c.blue())
    x,y=sorted((lum(a),lum(b)))
    return (y+.05)/(x+.05)


def accent(widget, value, against="track"):
    """Keep hue while adjusting dark chart marks to at least 3:1 contrast."""
    base=QColor(value)
    if not night(widget):
        return base
    background=color(widget,against)
    result=QColor(base)
    for percent in range(0,101,5):
        if contrast(result,background)>=3:
            return result
        fraction=(percent+5)/100
        result=QColor(*[min(255,round(v+(255-v)*fraction)) for v in
                        (base.red(),base.green(),base.blue())])
    return result
