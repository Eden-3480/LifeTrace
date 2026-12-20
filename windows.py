"""Read only the current interactive session. Never query window titles."""
import ctypes as c
from ctypes import wintypes as w
import ntpath

user = c.WinDLL("user32")
kernel = c.WinDLL("kernel32")
wts = c.WinDLL("wtsapi32")


def bind(dll, name, result, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = result, args
    return f


class Input(c.Structure):
    _fields_ = [("size", w.UINT), ("time", w.DWORD)]


foreground = bind(user, "GetForegroundWindow", w.HWND)
get_pid = bind(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
open_process = bind(kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
close = bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)
image = bind(kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
last_input = bind(user, "GetLastInputInfo", w.BOOL, c.POINTER(Input))
uptime = bind(kernel, "GetTickCount", w.DWORD)
register = bind(wts, "WTSRegisterSessionNotification", w.BOOL, w.HWND, w.DWORD)
unregister = bind(wts, "WTSUnRegisterSessionNotification", w.BOOL, w.HWND)
query = bind(wts, "WTSQuerySessionInformationW", w.BOOL, w.HANDLE, w.DWORD, c.c_int,
             c.POINTER(c.c_void_p), c.POINTER(w.DWORD))
free = bind(wts, "WTSFreeMemory", None, c.c_void_p)


def unlocked():
    # WTSINFOEX level 1, Windows 10/11. Data union aligned to 8 bytes.
    ptr, size = c.c_void_p(), w.DWORD()
    if not query(None, 0xffffffff, 25, c.byref(ptr), c.byref(size)):
        return False
    try:
        if size.value < 20 or not ptr.value:
            return False
        level, _, session, state, flags = (w.DWORD * 5).from_address(ptr.value)
        return level == 1 and state == 0 and flags == 1
    finally:
        free(ptr)


def current():
    inp = Input(c.sizeof(Input), 0)
    if not last_input(c.byref(inp)):
        return None, 0
    idle = ((uptime() - inp.time) & 0xffffffff) // 1000
    hwnd = foreground()
    pid = w.DWORD()
    if not hwnd or not get_pid(hwnd, c.byref(pid)):
        return None, idle
    handle = open_process(0x1000, False, pid)
    if not handle:
        return None, idle
    try:
        size = w.DWORD(32768)
        buf = c.create_unicode_buffer(size.value)
        if image(handle, 0, buf, c.byref(size)):
            return ntpath.basename(buf.value).lower(), idle
        return None, idle
    finally:
        close(handle)
