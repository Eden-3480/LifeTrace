"""Read only the current interactive session. Never query window titles."""
import ctypes as c
from ctypes import wintypes as w
import ntpath
import os
import subprocess
import sys
import winreg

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
    path = foreground_path()
    return (ntpath.basename(path).lower() if path else None), idle


def foreground_path():
    hwnd = foreground()
    pid = w.DWORD()
    if not hwnd or not get_pid(hwnd, c.byref(pid)) or pid.value == os.getpid():
        return None
    handle = open_process(0x1000, False, pid)
    if not handle:
        return None
    try:
        size = w.DWORD(32768)
        buf = c.create_unicode_buffer(size.value)
        if image(handle, 0, buf, c.byref(size)):
            return buf.value
        return None
    finally:
        close(handle)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def launch_command():
    arguments = [sys.executable]
    if not getattr(sys, "frozen", False):
        arguments.append(os.path.abspath(sys.argv[0]))
    return subprocess.list2cmdline(arguments)


def startup_enabled(name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, name)[0] == launch_command()
    except FileNotFoundError:
        return False


def set_startup(name, enabled):
    if enabled:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, launch_command())
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass


def describe(path):
    """Read version metadata only for an executable on a local fixed drive."""
    drive = ntpath.splitdrive(path)[0]
    drive_type = bind(kernel, "GetDriveTypeW", w.UINT, w.LPCWSTR)
    if len(drive) != 2 or drive[1] != ":" or drive_type(drive + "\\") != 3:
        return None
    version = c.WinDLL("version")
    size = bind(version, "GetFileVersionInfoSizeW", w.DWORD, w.LPCWSTR, c.c_void_p)(path, None)
    if not 0 < size <= 1024 * 1024:
        return ""
    data = c.create_string_buffer(size)
    read = bind(version, "GetFileVersionInfoW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p)
    if not read(path, 0, size, data):
        return ""
    get = bind(version, "VerQueryValueW", w.BOOL, c.c_void_p, w.LPCWSTR,
               c.POINTER(c.c_void_p), c.POINTER(w.UINT))
    value, length = c.c_void_p(), w.UINT()
    if not get(data, r"\VarFileInfo\Translation", c.byref(value), c.byref(length)) or length.value < 4:
        return ""
    language, codepage = (w.WORD * 2).from_address(value.value)
    field = fr"\StringFileInfo\{language:04x}{codepage:04x}\FileDescription"
    if get(data, field, c.byref(value), c.byref(length)) and 0 < length.value <= 255:
        return c.wstring_at(value.value, length.value).strip("\x00 ")[:100]
    return ""
