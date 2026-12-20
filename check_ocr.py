"""Exercise PrintWindow and Windows OCR only on a hidden test control owned by this process."""
import ctypes as c
from ctypes import wintypes as wt
from PySide6.QtWidgets import QApplication
from capture_page import client,encode
from windows import bind,user
from ocr import recognize


def check():
    app=QApplication.instance() or QApplication([])
    create=bind(user,"CreateWindowExW",wt.HWND,wt.DWORD,wt.LPCWSTR,wt.LPCWSTR,wt.DWORD,
                c.c_int,c.c_int,c.c_int,c.c_int,wt.HWND,wt.HMENU,wt.HINSTANCE,wt.LPVOID)
    destroy=bind(user,"DestroyWindow",wt.BOOL,wt.HWND)
    window=create(0x08000080,"STATIC","LifeTrace 2026",0x90000000,-2000,-2000,360,80,None,None,None,None)
    if not window:
        raise RuntimeError("test window unavailable")
    try:
        result=recognize(encode(client(window).scaled(1080,240),[0,0,0,0]))
        print(result)
        assert "2026" in result
    finally:
        destroy(window)


if __name__=="__main__":
    check()

