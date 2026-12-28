"""Hide the pointer only over MintTV's active Windows fullscreen window."""

from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as win

from PySide6.QtCore import QAbstractNativeEventFilter, QTimer
from PySide6.QtGui import QGuiApplication

WM_SETCURSOR = 0x0020
HTCLIENT = 1
IDC_ARROW = 32512


def _user32():
    api = ct.WinDLL("user32")
    # HWND and HCURSOR are pointer-sized, including on 64-bit Windows.
    for name, inputs, output in (
        ("GetForegroundWindow", (), win.HWND),
        ("GetCursorPos", (ct.POINTER(win.POINT),), win.BOOL),
        ("WindowFromPoint", (win.POINT,), win.HWND),
        ("IsChild", (win.HWND, win.HWND), win.BOOL),
        ("SetCursor", (win.HANDLE,), win.HANDLE),
        ("LoadCursorW", (win.HINSTANCE, ct.c_void_p), win.HANDLE),
    ):
        fn = getattr(api, name)
        fn.argtypes, fn.restype = inputs, output
    return api


class WindowsCursor(QAbstractNativeEventFilter):
    """Handle motion and late cursor resets without touching ShowCursor's counter."""

    def __init__(self, window, *, api=None):
        super().__init__()
        self.api = api if api is not None else _user32()
        self.timer = QTimer(window, interval=80)
        self.timer.timeout.connect(self.refresh)
        self.main = self.overlay = None

    def _ours(self, hwnd):
        return bool(hwnd and (hwnd == self.main or hwnd == self.overlay or
                              self.api.IsChild(self.main, hwnd)))

    def _over_player(self):
        point = win.POINT()
        return (self.main and self.api.GetForegroundWindow() == self.main
                and self.api.GetCursorPos(ct.byref(point))
                and self._ours(self.api.WindowFromPoint(point)))

    def refresh(self):
        # A native child can set its own cursor after a channel change without
        # generating further mouse messages. Re-check ownership on every tick.
        if self._over_player():
            self.api.SetCursor(None)

    def start(self, main, overlay):
        fresh = self.main is None
        self.main, self.overlay = main, overlay
        if fresh:
            QGuiApplication.instance().installNativeEventFilter(self)
            self.timer.start()
        self.refresh()

    def stop(self):
        if self.main is None:
            return
        self.timer.stop()
        QGuiApplication.instance().removeNativeEventFilter(self)
        if self._over_player():
            self.api.SetCursor(self.api.LoadCursorW(None, IDC_ARROW))
        self.main = self.overlay = None

    def nativeEventFilter(self, event_type, message):
        if self.main and event_type == b"windows_generic_MSG" and message:
            msg = win.MSG.from_address(int(message))
            if (msg.message == WM_SETCURSOR and (msg.lParam & 0xffff) == HTCLIENT
                    and self._ours(msg.wParam) and self._over_player()):
                self.api.SetCursor(None)
                return True, 1
        return False, 0
