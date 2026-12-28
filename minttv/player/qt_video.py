"""Display a complete video frame inside Qt and retain it between channels."""

from __future__ import annotations

import ctypes as ct
import logging

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QWidget

_LOG = logging.getLogger("minttv.video")


def software_decode_only():
    """Wine's emulated D3D adapter can hang even during a device query.

    On native Windows let libmpv select a supported decoder as configured.
    """
    return hasattr(ct.windll.ntdll, "wine_get_version")


class FrameBuffer:
    """Own an aligned BGRX surface shared by libmpv and Qt on one thread."""

    def __init__(self, mpv, width, height):
        self.size = (width, height)
        stride = (width * 4 + 63) & ~63
        self.storage = bytearray(stride * height + 63)
        offset = -ct.addressof(ct.c_byte.from_buffer(self.storage)) % 64
        pixels = memoryview(self.storage)[offset:offset + stride * height]
        self.image = QImage(pixels, width, height, stride, QImage.Format.Format_RGB32)
        # python-mpv 1.0.8 knows the render ABI but not its four SW options.
        # Keep pointers alive for the entire time mpv can write into the image.
        self.values = (
            (12, ct.c_int(0)),                          # BLOCK_FOR_TARGET_TIME
            (17, (ct.c_int * 2)(width, height)),        # SW_SIZE
            (18, ct.create_string_buffer(b"bgr0")),     # SW_FORMAT
            (19, ct.c_size_t(stride)),                  # SW_STRIDE
            (20, ct.c_byte.from_buffer(pixels)),        # SW_POINTER
        )
        self.params = (mpv.MpvRenderParam * (len(self.values) + 1))()
        for param, (number, value) in zip(self.params, self.values):
            param.type_id = number
            param.data = ct.addressof(value)

    def opaque_copy(self):
        # mpv's BGR0 padding can be zero. Copying it as RGB32 preserves that
        # byte, which makes a Windows layered window completely transparent.
        image = QImage(self.image.constBits(), *self.size, self.image.bytesPerLine(),
                       QImage.Format.Format_ARGB32)
        return image.convertToFormat(QImage.Format.Format_RGB32)


class VideoDisplay(QWidget):
    """One persistent surface, independent of decoder lifetimes."""

    def __init__(self, host):
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.frame = None
        self.setGeometry(host.rect())
        self.hide()

    def present(self, frame, first):
        self.frame = frame
        if first:
            if self.isHidden():
                # Prepare the native child behind a paused WebView, if any.
                self.lower()
                self.show()
                self.lower()
            self.repaint()
            self.raise_()
        else:
            self.update()

    def paintEvent(self, event):
        if self.frame is not None:
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                target = self.rect()
                if getattr(self.frame, "keep_aspect", False):
                    painter.fillRect(target, Qt.GlobalColor.black)
                    target.setSize(self.frame.image.size().scaled(
                        self.size(), Qt.AspectRatioMode.KeepAspectRatio))
                    target.moveCenter(self.rect().center())
                painter.drawImage(target, self.frame.image)


class VideoSurface(QObject):
    """Render only the selected decoder. Standbys advance without painting."""

    frame_ready = Signal()
    presented = Signal(int)

    def __init__(self, mpv, player):
        super().__init__()
        self.mpv = mpv
        self.display = self.frame = self.pending = None
        self.context = mpv.MpvRenderContext(player, "sw")
        self.frame_ready.connect(self._render, Qt.ConnectionType.QueuedConnection)
        self.context.update_cb = self.frame_ready.emit
        self.promote = QTimer(self, singleShot=True, interval=0)
        self.promote.timeout.connect(self._first_frame)

    def select(self, display, request):
        self.display, self.pending = display, request
        # Drain key events already waiting in the queue before committing a
        # warm promotion. A subsequent selection cancels this one in detach.
        self.promote.start()

    def _first_frame(self):
        self._render(True)

    def detach(self):
        # The display owns the old buffer now. Even reusing this decoder for
        # another channel cannot overwrite it before the first new frame.
        self.promote.stop()
        self.display = self.frame = self.pending = None

    @Slot()
    def _render(self, force=False):
        if self.context is None:
            return
        try:
            updated = self.context.update()
            if not updated and not force:
                return
            display = self.display
            if display is None or self.promote.isActive() or display.width() < 1 or display.height() < 1:
                # Keep the decoder and its clock running without converting
                # or scaling pictures for either muted neighbour.
                self.context.render(skip_rendering=True, block_for_target_time=False)
                return
            scale = min(display.devicePixelRatioF(), 1920 / display.width(), 1080 / display.height())
            size = (max(1, round(display.width() * scale)), max(1, round(display.height() * scale)))
            if self.frame is None or self.frame.size != size:
                self.frame = FrameBuffer(self.mpv, *size)
            # python-mpv's ctypes errcheck raises on failed renders.
            self.mpv.backend.mpv_render_context_render(self.context.handle, self.frame.params)
            request = self.pending
            if request is not None and not updated:
                # A promotion can redraw a warm frame immediately. With a
                # cold decoder a forced redraw can also be an empty surface.
                # Accept genuine black scenes on the next video update.
                thumb = self.frame.image.scaled(16, 9)
                if not any(thumb.pixel(x, y) & 0xffffff for x in range(16) for y in range(9)):
                    return
            display.present(self.frame, request is not None)
            if request is not None:
                self.pending = None
                self.presented.emit(request)
        except (ValueError, RuntimeError, OSError) as exc:
            _LOG.warning("Cannot present video frame: %s", exc)

    def release(self):
        context, self.context = self.context, None
        if context is not None:
            context.free()
        self.detach()
        self.deleteLater()
