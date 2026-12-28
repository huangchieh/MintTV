"""Real-time offscreen channel OSD check. Uses about 16 seconds."""
import os
from pathlib import Path
import sys
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from minttv.ui.osd import OsdOverlay
from minttv.ui.theme import make_theme


def run():
    app = QApplication([])
    overlays = {}
    expired = {}
    for size, expected in [((1280, 720), 25), ((1920, 1080), 38),
                           ((2560, 1600), 52), ((3840, 2160), 77)]:
        theme = make_theme(*size)
        assert theme.channel_font_px == expected
        overlay = overlays[size] = OsdOverlay()
        overlay.resize(*size)
        overlay.show_channel_info("01　CCTV-1 综合")
        overlay.show_volume(50, False, 2000)
        assert not overlay.grab().isNull()
        overlay._channel_timer.timeout.connect(
            lambda size=size: expired.update({size: time.monotonic() - begin}))
    QTest.qWait(700)
    begin = time.monotonic()
    for overlay in overlays.values():
        overlay.show_channel_info("20　四川卫视")
        assert overlay._channel_timer.timerType() == Qt.TimerType.PreciseTimer
    QTest.qWait(1800)
    assert all(o.channel_info_visible and not o.volume_visible for o in overlays.values())
    while time.monotonic() - begin < 14.7:
        QTest.qWait(50)
    assert all(o.channel_info_text == "20　四川卫视" for o in overlays.values())
    while len(expired) < 4 and time.monotonic() - begin < 17:
        app.processEvents()
        time.sleep(.002)
    for size, overlay in overlays.items():
        assert 14.999 <= expired[size] <= 16 and not overlay.channel_info_visible
        print(f"{size[0]}x{size[1]} {make_theme(*size).channel_font_px}px {expired[size]:.3f}s")
        overlay.close()


if __name__ == "__main__":
    run()
