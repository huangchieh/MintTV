"""Present one native channel while keeping its direct-media neighbours warm."""

from __future__ import annotations

import logging
from time import monotonic
from urllib.parse import urlsplit

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget

from minttv.player.base import PlayerBase

_LOG = logging.getLogger("minttv.preload")


class _MediaSlot(QObject):
    """One reusable native video surface. All backend callbacks run on the GUI thread."""

    def __init__(self, pool):
        super().__init__(pool)
        self.pool = pool
        self.view = QWidget(pool.host)
        self.view.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.view.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.view.setGeometry(pool.host.rect())
        self.view.hide()
        self.player = pool.factory(int(self.view.winId()))
        self.player.set_muted(True)
        self.surface = getattr(self.player, "video_surface", None)
        if self.surface is not None:
            self.surface.presented.connect(self._presented)
        self.on_screen = False
        if hasattr(self.player, "preview"):
            self.player.preview.connect(pool.preview)
        self.player.playback_started.connect(self._started)
        self.player.load_failed.connect(self._failed)
        self.player.end_of_file.connect(self._ended)
        self.player.buffering_changed.connect(self._buffering)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self._timeout)
        self.audio_check = QTimer(self, singleShot=True, interval=1300)
        self.audio_check.timeout.connect(self._check_audio)
        self.health = QTimer(self, interval=3000)
        self.health.timeout.connect(self._check_output)
        self.number = self.url = self.request = None
        self.load_started = 0.
        self.generation = 0
        self.started = self.buffering = False

    def load(self, number, url, request=None):
        self.audio_check.stop()
        self.health.stop()
        self.number, self.url, self.request = number, url, request
        self.load_started = monotonic()
        self.generation += 1
        self.started = self.buffering = False
        self.player.set_muted(True)
        self.player.set_hardware_decoding(self.pool.hwdec if request is not None else self.pool.default_hwdec)
        self.timer.stop()
        if request is None:
            self.timer.start(self.pool.timeout)
        self.player.load(url, self.generation)

    def demote(self):
        self.request = None
        self.player.set_muted(True)
        self._hide()
        if self.player.is_paused():
            self.player.set_paused(False)
        if not self.started or self.buffering:
            self.timer.start(self.pool.timeout)

    def clear(self):
        self.audio_check.stop()
        self.health.stop()
        self.generation += 1
        self.timer.stop()
        self.player.set_muted(True)
        self._hide()
        self.number = self.request = self.url = None
        self.started = self.buffering = False
        self.player.stop()

    def promote(self, request):
        self.timer.stop()
        self.request = request
        if self.started and not self.player.audio_ready():
            self.started = False
            self.health.stop()
            self.audio_check.start()
        if self.started and not self.buffering:
            self._show()
            if self.request == request and hasattr(self.player, "request_preview"):
                self.player.request_preview(request)

    def _show(self):
        if self.surface is not None:
            self.surface.select(self.pool.display, self.request)
            return
        self.view.setGeometry(self.pool.host.rect())
        self.view.show()
        self.view.raise_()
        self._presented(self.request)

    def _hide(self):
        self.on_screen = False
        if self.surface is not None:
            self.surface.detach()
        else:
            self.view.hide()

    def _presented(self, request):
        if self.pool.active is not self or request != self.request or self.buffering or self.on_screen:
            return
        self.on_screen = True
        self.player.set_volume(self.pool.volume)
        self.player.set_muted(self.pool.muted)
        self.pool.playback_started.emit(request)

    def _started(self, generation):
        if generation != self.generation or self.started:
            return
        if not self.player.audio_ready():
            # Let a delayed audio track appear before trying the next source.
            self.audio_check.start()
            return
        self.started = True
        self.health.start()
        if not self.buffering:
            self.timer.stop()
            if self.request is not None:
                self._show()
            else:
                _LOG.info("Native standby ready: channel %s", self.number)
                self.pool.standby_loaded.emit((monotonic() - self.load_started) * 1000)
                self.pool.fill_pending()

    def _check_audio(self):
        if self.number is None:
            return
        if self.started:
            self._check_output(confirm=True)
            return
        if self.player.audio_ready():
            self._started(self.generation)
        else:
            self._failed(self.generation, "no audio output")

    def _check_output(self, confirm=False):
        if self.started and not self.buffering and not self.player.is_paused() and not self.player.audio_ready():
            if confirm:
                self._failed(self.generation, "no audio output")
            else:
                self.audio_check.start()

    def _buffering(self, generation, active):
        if generation != self.generation:
            return
        self.buffering = active
        if self.request is not None:
            if active and self.started:
                if self.surface is not None and not self.on_screen:
                    self.surface.detach()
                self.timer.start(self.pool.timeout)
            elif not active:
                self.timer.stop()
            if not active and self.started and not self.on_screen:
                self._show()
            self.pool.buffering_changed.emit(self.request, active)
        elif active:
            self.timer.start(self.pool.timeout)
        elif self.started:
            self.timer.stop()

    def _timeout(self):
        if self.number is not None and self.request is None:
            self._failed(self.generation, "standby timeout")
        elif self.buffering and self.started and not self.player.is_paused():
            self._failed(self.generation, "buffering timeout")

    def _ended(self, generation):
        if generation == self.generation and self.request is not None:
            self.pool.end_of_file.emit(self.request)
        else:
            self._failed(generation, "EOF")

    def _failed(self, generation, detail):
        if generation != self.generation:
            return
        if self.request is not None:
            self.pool.load_failed.emit(self.request, detail)
            return
        number = self.number
        sources = self.pool.wanted.get(number, ())
        if self.url in sources:
            next_index = sources.index(self.url) + 1
            if next_index < len(sources):
                self.load(number, sources[next_index])
                return
        self.clear()
        if detail != "standby timeout":
            self.pool.standby_failed.emit(number)
        self.pool.retry(number)
        self.pool.fill_pending()


class RollingPlayer(PlayerBase):
    """Translate controller request IDs into independent per-slot load generations."""

    standby_failed = Signal(int)
    standby_loaded = Signal(float)
    preview = Signal(int, object)

    def __init__(self, host, factory, hwdec, timeout):
        super().__init__(host)
        self.host, self.factory = host, factory
        self.stills = None
        if QApplication.platformName() == "xcb":
            from Xlib import error
            from minttv.player.frame_capture import VideoStill

            try:
                self.stills = VideoStill()
            except (error.DisplayError, OSError):
                pass
        self.default_hwdec = self.hwdec = hwdec
        self.timeout = timeout
        self.volume, self.muted = 50, False
        self.target = self.active = None
        self.wanted = {}
        self.slots = [_MediaSlot(self)]
        self.display = None
        if self.slots[0].surface is not None:
            from minttv.player.qt_video import VideoDisplay

            self.display = VideoDisplay(host)
        self.warmup = QTimer(self, singleShot=True, interval=160)
        self.warmup.timeout.connect(self._warm)
        self.retries = {}
        self.trim = QTimer(self, singleShot=True, interval=5000)
        self.trim.timeout.connect(self._trim)
        host.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.host and event.type() == QEvent.Type.Resize:
            if self.display is not None:
                self.display.setGeometry(self.host.rect())
            for slot in self.slots:
                slot.view.setGeometry(self.host.rect())
        return False

    def hold_picture(self):
        # leave() detaches the decoder. The Windows output stays mapped even
        # if the old decoder is immediately discarded or reused.
        return self.display is not None and self.display.frame is not None

    def clear_picture(self):
        if self.display is not None:
            self.display.hide()
            self.display.frame = None

    def prepare(self, target, media):
        changed = self.target != target
        self.target, self.wanted = target, media
        for number in list(self.retries):
            if number == target or number not in media:
                self.retries.pop(number).deleteLater()
        for slot in self.slots:
            if slot.number is not None and slot is not self.active and slot.url not in media.get(slot.number, ()):
                slot.clear()
        if changed or not self.warmup.isActive():
            self.warmup.start()
        if len(self.slots) > max(1, len(media)):
            self.trim.start()

    def video_frame(self):
        if self.active and self.active.started and hasattr(self.active.player, "current_image"):
            image = self.active.player.current_image()
            if image is not None:
                return image
        if self.stills and self.active and self.active.started and self.active.view.isVisible():
            from Xlib import error

            try:
                return self.stills.read(int(self.active.view.winId()))
            except (error.XError, error.ConnectionClosedError, OSError):
                pass
        return None

    @property
    def dropped_frames(self):
        return getattr(self.active.player, "dropped_frames", 0) if self.active else 0

    def _trim(self):
        # A short grace period lets a reversal reuse the decoder. Stopping
        # the unwanted stream itself is immediate in prepare().
        for slot in list(self.slots):
            if len(self.slots) <= max(1, len(self.wanted)):
                break
            if slot.number is None and slot is not self.active:
                self.slots.remove(slot)
                slot.player.release()
                slot.view.deleteLater()
                slot.deleteLater()

    def prepared(self, number):
        return any(slot.number == number for slot in self.slots)

    def can_promote(self, number):
        return any(slot.number == number and slot.started and not slot.buffering
                   and slot.player.audio_ready() for slot in self.slots)

    def prepared_source(self, number):
        return next((s.url for s in self.slots if s.number == number), None)

    def _slot(self, number):
        for slot in self.slots:
            if slot.number == number:
                return slot
        for slot in self.slots:
            if slot.number is None:
                return slot
        if len(self.slots) >= 4:
            raise RuntimeError("Native playback window is full")
        slot = _MediaSlot(self)
        self.slots.append(slot)
        return slot

    def fill_pending(self):
        if not self.warmup.isActive() and any(
                n != self.target and n not in self.retries and not self.prepared(n) for n in self.wanted):
            self.warmup.start()

    def _warm(self):
        for number, sources in self.wanted.items():
            if number == self.target or number in self.retries or self.prepared(number):
                continue
            # At most two cold background connections per origin. A direct
            # key selection bypasses this queue and always gets priority.
            origin = urlsplit(sources[0]).hostname
            if sum(s is not self.active and s.url and not s.started and urlsplit(s.url).hostname == origin
                   for s in self.slots if s.url) >= 2:
                continue
            try:
                slot = self._slot(number)
                if slot.number is None:
                    slot.load(number, sources[0])
            except RuntimeError:
                _LOG.warning("Could not prepare native channel %s", number)
                self.retry(number)

    def retry(self, number):
        if number not in self.wanted or number == self.target or number in self.retries:
            return
        timer = self.retries[number] = QTimer(self, singleShot=True, interval=30000)

        def retry():
            if self.retries.get(number) is timer:
                self.retries.pop(number)
                timer.deleteLater()
                self._warm()

        timer.timeout.connect(retry)
        timer.start()

    def load(self, url, request_id):
        try:
            slot = self._slot(self.target)
        except RuntimeError as exc:
            self.load_failed.emit(request_id, str(exc))
            return
        self.active = slot
        if slot.number == self.target and slot.url == url:
            _LOG.info("Reusing native channel %s ready=%s", self.target, slot.started and not slot.buffering)
            slot.promote(request_id)
        else:
            slot.load(self.target, url, request_id)

    def leave(self):
        if self.active:
            self.active.demote()
            self.active = None

    def stop(self):
        if self.active:
            self.active.clear()
            self.active = None

    def release(self):
        self.host.removeEventFilter(self)
        if self.stills is not None:
            self.stills.close()
            self.stills = None
        self.trim.stop()
        self.warmup.stop()
        self.wanted.clear()
        for timer in self.retries.values():
            timer.stop()
        self.retries.clear()
        self.active = None
        for slot in self.slots:
            slot.clear()
            slot.player.release()
            slot.view.deleteLater()
        self.slots.clear()
        self.clear_picture()
        if self.display is not None:
            self.display.deleteLater()
            self.display = None

    def set_hardware_decoding(self, mode):
        self.hwdec = mode

    def set_volume(self, volume):
        self.volume = volume
        if self.active:
            self.active.player.set_volume(volume)

    def set_muted(self, muted):
        self.muted = muted
        if self.active and self.active.on_screen:
            self.active.player.set_muted(muted)

    def toggle_pause(self):
        return self.active.player.toggle_pause() if self.active else None

    def is_paused(self):
        return self.active is not None and self.active.player.is_paused()
