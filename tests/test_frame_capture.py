"""Capture concurrency, frame ownership and fallback. No display required."""

from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QTimer
from Xlib import X

from minttv.player import frame_capture
from minttv.player.preloaded_browser import FramebufferView


class Display:
    def __init__(self):
        self.in_capture = Event()
        self.finish = Event()
        self.calls = 0
        self.closed = False
        self.display = SimpleNamespace(info=SimpleNamespace(
            image_byte_order=X.LSBFirst, pixmap_formats=[SimpleNamespace(depth=24, bits_per_pixel=32)]
        ))

    def screen(self):
        return SimpleNamespace(root=self, width_in_pixels=16, height_in_pixels=9, root_depth=24)

    def get_image(self, x, y, width, height, *_):
        self.calls += 1
        self.worker = get_ident()
        self.in_capture.set()
        assert self.finish.wait(2)
        colour = b"\x10\x22\xab\x00" if self.calls == 1 else b"\x67\x54\x23\x00"
        return SimpleNamespace(data=colour * (width * height), depth=24)

    def query_extension(self, name):
        return None

    def has_extension(self, name):
        return False

    def intern_atom(self, name):
        return 1

    def close(self):
        self.closed = True


def wait_for(app, check):
    end = monotonic() + 1
    while not check():
        assert monotonic() < end
        app.processEvents()
        sleep(.001)


def test_capture_is_nonblocking_deduplicated_and_filters_stale_frames(qt_app):
    x = Display()
    view = FramebufferView(None)
    view.open_display(x)
    try:
        view.capture()
        wait_for(qt_app, x.in_capture.is_set)
        assert x.worker != get_ident()
        events = []
        QTimer.singleShot(0, lambda: events.append("processed"))
        wait_for(qt_app, lambda: events)
        for _ in range(10):
            view.capture()
        assert view.worker.requests.empty() and view.busy
        view.pause()  # a reply for the previous station is already on its way
        x.finish.set()
        wait_for(qt_app, lambda: not view.busy)
        assert view.front is None and x.calls == 1
        view.capture()
        wait_for(qt_app, lambda: view.front is not None)
        assert view.worker.backend == "XGetImage" and view.has_picture()
        assert view.held_frame().pixelColor(8, 4).name() == "#235467"
        assert not view.refresh.isActive() and x.calls == 2
    finally:
        x.finish.set()
        view.release()
    assert x.closed and view.worker is None and view.front is None


def test_midstream_shm_error_falls_back_without_exposing_partial_data(qt_app, monkeypatch):
    closed = []

    class Segment:
        def __init__(self, connection, size):
            self.size = size

        def snapshot(self, *args):
            raise OSError("SHM disabled")

        def close(self):
            closed.append(self.size)

    monkeypatch.setattr(frame_capture, "_SharedBuffer", Segment)
    x = Display()
    x.finish.set()
    view = FramebufferView(None)
    view.open_display(x)
    try:
        view.capture()
        wait_for(qt_app, lambda: view.front is not None)
        first = view.held_frame()
        view.capture()
        wait_for(qt_app, lambda: not view.busy)
        assert first.pixelColor(1, 1).name() == "#ab2210"
        assert view.held_frame().pixelColor(1, 1).name() == "#235467"
        assert closed == [16 * 9 * 4] and view.worker.backend == "XGetImage"
    finally:
        view.release()


def test_unsupported_pixel_format_closes_the_private_connection(qt_app):
    x = Display()
    x.display.info.pixmap_formats.clear()
    view = FramebufferView(None)
    with pytest.raises(ValueError, match="Unsupported"):
        view.open_display(x)
    assert x.closed
    view.release()
