"""Check the native Mac overlay or its Qt state offscreen on a Linux build host.

Use a local development Python with PySide6 and, on macOS, PyObjC.
An optional MintTV.app argument selects the application sources under test.
No network, screen capture or live playback is needed.
"""

from ctypes import c_void_p
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

if sys.platform != "darwin":
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if len(sys.argv) > 1:
    sys.path.insert(0, str(Path(sys.argv[1]).resolve() / "Contents/Resources/app"))

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from minttv import __version__
from minttv.ui import main_window
from tests.helpers import build_controller, channel


def check(app, root):
    native = app.platformName() == "cocoa"
    if not native:
        # Exercise the Mac branch without pretending the host runs AppKit.
        main_window.QGuiApplication = SimpleNamespace(platformName=lambda: "cocoa",
                                                      primaryScreen=app.primaryScreen)
    print(f"MintTV {__version__}, Qt platform {app.platformName()}", flush=True)
    channels = [channel(1, "CCTV-1 综合"), channel(13, "CCTV-13 新闻"), channel(20, "四川卫视")]
    tv, player, clock, store, _ = build_controller(root, channels)
    window = main_window.MainWindow(tv.settings, store.load_keybindings())
    if not native:
        # Offscreen has no window manager or active desktop.
        window.isActiveWindow = lambda: True
    window.attach_controller(tv)
    overlay = window.overlay
    window.show_initial()
    try:
        QTest.qWait(1200 if native else 150)
        tv.start()
        results = []
        for i, station in enumerate(channels):
            if i:
                QTest.keyClick(window, Qt.Key.Key_Down)
                clock.advance(250)
            start = time.monotonic()
            player.start_playing()
            QTest.qWait(100)
            assert overlay.isVisible() and overlay.channel_info_text == station.display_label()
            assert overlay._channel_timer.interval() == 15000
            shadowless = bool(overlay.windowHandle().flags() & Qt.WindowType.NoDropShadowWindowHint)
            if native:
                import objc

                view = objc.objc_object(c_void_p=c_void_p(int(overlay.winId())))
                shadowless = shadowless and not view.window().hasShadow()
            frame = overlay.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
            assert 155 in frame.constBits()[3::4]
            while time.monotonic() - start < 14.7:
                QTest.qWait(30)
            assert overlay.isVisible() and overlay.channel_info_visible
            while overlay.channel_info_visible and time.monotonic() - start < 17:
                QTest.qWait(5)
            elapsed = time.monotonic() - start
            for _ in range(3):
                QTest.qWait(65)
                window._sync_overlay()  # Same callback as the browser's geometry timer.
            frame = overlay.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
            alpha = max(frame.constBits()[3::4])
            hidden = overlay.isHidden() and not overlay.windowHandle().isVisible()
            print(f"{station.name} {elapsed:.3f}s, no shadow={shadowless}, "
                  f"hidden={hidden}, max alpha={alpha}", flush=True)
            results.append(14.99 <= elapsed < 16 and shadowless and hidden and alpha == 0)
        QTest.keyClick(window, Qt.Key.Key_I)
        QTest.qWait(100)
        assert overlay.isVisible() and overlay.channel_info_text == channels[-1].display_label()
        assert all(results), "Check the OSD shadow flag, visibility and alpha above"
    finally:
        window.close()
        app.processEvents()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        check(QApplication([]), Path(folder))
