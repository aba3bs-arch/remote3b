"""Notification-area icon for the store host, next to the Windows clock."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ICON_SIZE = 32
WM_TRAY = 0x0400 + 20
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_DESTROY = 0x0002
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
MF_STRING, MF_GRAYED = 0x0000, 0x0001
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x0002, 0x0100
MENU_STATUS = 1


def icon_pixels(size: int = ICON_SIZE) -> bytes:
    """BGRA pixels of a small blue monitor, top row first."""
    pixels = bytearray()
    margin = size // 8
    stand_top = size - size // 5
    for y in range(size):
        for x in range(size):
            inside = margin <= x < size - margin and margin <= y < stand_top - margin // 2
            border = inside and (
                x < margin + 2 or x >= size - margin - 2 or y < margin + 2 or y >= stand_top - margin // 2 - 2
            )
            stand = stand_top <= y < size - margin and size // 3 <= x < size - size // 3
            if border or stand:
                pixels += bytes((150, 90, 10, 255))
            elif inside:
                pixels += bytes((235, 170, 0, 255))
            else:
                pixels += bytes((0, 0, 0, 0))
    return bytes(pixels)


class _IconInfo(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _NotifyIconData(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_WNDPROC = WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _WindowClass(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def _create_icon():
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    user32.CreateIconIndirect.restype = wintypes.HICON
    gdi32.CreateBitmap.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    header = _BitmapInfoHeader(
        biSize=ctypes.sizeof(_BitmapInfoHeader),
        biWidth=ICON_SIZE,
        biHeight=-ICON_SIZE,
        biPlanes=1,
        biBitCount=32,
    )
    bits = ctypes.c_void_p()
    color = gdi32.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    ctypes.memmove(bits, icon_pixels(), ICON_SIZE * ICON_SIZE * 4)
    mask = gdi32.CreateBitmap(ICON_SIZE, ICON_SIZE, 1, 1, None)
    info = _IconInfo(fIcon=True, hbmMask=mask, hbmColor=color)
    icon = user32.CreateIconIndirect(ctypes.byref(info))
    gdi32.DeleteObject(color)
    gdi32.DeleteObject(mask)
    return icon


class TrayIcon:
    def __init__(self, status, menu_lines=None):
        self.status = status
        self.menu_lines = menu_lines or (lambda: [])
        self._shown = ""

    def start(self) -> bool:
        if os.name != "nt":
            return False
        ready = threading.Event()
        started = {"ok": False}

        def run() -> None:
            try:
                self._loop(ready, started)
            except Exception:
                ready.set()

        threading.Thread(target=run, daemon=True, name="am-connect-tray").start()
        ready.wait(5)
        return started["ok"]

    def _data(self, hwnd, icon, tip: str) -> _NotifyIconData:
        data = _NotifyIconData()
        data.cbSize = ctypes.sizeof(_NotifyIconData)
        data.hWnd = hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAY
        data.hIcon = icon
        data.szTip = tip[:127]
        return data

    def _show_menu(self, hwnd) -> None:
        user32 = ctypes.windll.user32
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, MENU_STATUS, self.status() or "AM-CONNECT")
        for line in self.menu_lines():
            user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, line)
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(hwnd)
        user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, point.x, point.y, 0, hwnd, None)
        user32.DestroyMenu(menu)

    def _loop(self, ready: threading.Event, started: dict) -> None:
        user32, shell32, kernel32 = ctypes.windll.user32, ctypes.windll.shell32, ctypes.windll.kernel32
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.CreateWindowExW.restype = wintypes.HWND
        taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        icon = _create_icon()

        def tip() -> str:
            text = (self.status() or "").strip().splitlines()
            return "AM-CONNECT: " + (text[0] if text else "activo")

        def wndproc(hwnd, message, wparam, lparam):
            if message == WM_TRAY and lparam in (WM_RBUTTONUP, WM_LBUTTONDBLCLK):
                self._show_menu(hwnd)
                return 0
            if message == taskbar_created:
                shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._data(hwnd, icon, tip())))
                return 0
            if message == WM_DESTROY:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data(hwnd, icon, "")))
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        self._wndproc = _WNDPROC(wndproc)
        instance = kernel32.GetModuleHandleW(None)
        window_class = _WindowClass(
            lpfnWndProc=self._wndproc,
            hInstance=instance,
            lpszClassName="AMConnectHostTray",
        )
        user32.RegisterClassW(ctypes.byref(window_class))
        # A hidden top-level window, not a message-only one, so it hears when
        # Explorer restarts and puts the icon back.
        hwnd = user32.CreateWindowExW(0, "AMConnectHostTray", "AM-CONNECT", 0, 0, 0, 0, 0, None, None, instance, None)
        if not hwnd:
            ready.set()
            return
        started["ok"] = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._data(hwnd, icon, tip()))))
        ready.set()

        def refresh() -> None:
            while True:
                time.sleep(2)
                current = tip()
                if current != self._shown:
                    self._shown = current
                    shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._data(hwnd, icon, current)))

        threading.Thread(target=refresh, daemon=True).start()
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))


def read_status(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


if __name__ == "__main__":
    sys.exit(0)
