"""Keep neighbouring official channels warm on private embedded X11 displays."""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import socket
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QRect, QSize, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QWidget
from Xlib import X, display, error

from minttv.channels.official_catalog import official_number
from minttv.channels.regional_pages import PLAYER_PAGES, REGIONAL_PAGES
from minttv.player.frame_capture import CaptureThread
from minttv.player.official_browser import OfficialBrowser

_LOG = logging.getLogger("minttv.preload")
_YANGSHIPIN = frozenset(p.url for p in PLAYER_PAGES.values() if p.provider == "yangshipin")


def _authority(path: Path, number: int) -> None:
    fields = (socket.gethostname().encode(), str(number).encode(), b"MIT-MAGIC-COOKIE-1",
              secrets.token_bytes(16))
    path.touch(mode=0o600)
    path.write_bytes(struct.pack(">H", 256) + b"".join(
        struct.pack(">H", len(value)) + value for value in fields
    ))


def _open_display(name: str, authority: str):
    # python-xlib reads the authority file from the environment at connection
    # creation. Child process environments are supplied separately.
    previous = os.environ.get("XAUTHORITY")
    os.environ["XAUTHORITY"] = authority
    try:
        return display.Display(name)
    finally:
        if previous is None:
            os.environ.pop("XAUTHORITY", None)
        else:
            os.environ["XAUTHORITY"] = previous


class StandbyScreen(QObject):
    ready = Signal()
    unavailable = Signal(bool)  # True for an explicit programme restriction
    action = Signal(object)
    buffering = Signal(bool)

    def __init__(self, host, url, keybindings, sink):
        super().__init__(host)
        self.url = url
        self.keybindings = keybindings
        self.sink = sink
        self.loaded = False
        self.video_ready = False
        self._resume_since = None
        self.browser = None
        self.generation = 1
        self.started = False
        self.dead = False
        self.active = False
        self.screen = FramebufferView(host)
        self.server = self._process()
        self.wm = self._process()
        self.accessibility = self._process()
        self.server.finished.connect(self._server_closed)
        self.wm.finished.connect(self._server_closed)
        self.poll = QTimer(self, interval=100)
        self.poll.timeout.connect(self._locate_display)
        self.timeout = QTimer(self, singleShot=True, interval=9000)
        self.timeout.timeout.connect(self._server_closed)
        self.picture = QTimer(self, interval=50)
        self.picture.timeout.connect(self.screen.capture)
        self.screen.captured.connect(self._check_picture)
        self.screen.failed.connect(self._server_closed)
        self.health = QTimer(self, singleShot=True, interval=12000)
        self.health.timeout.connect(self._stalled)
        self.buffer_notice = QTimer(self, singleShot=True, interval=850)
        self.buffer_notice.timeout.connect(lambda: self.buffering.emit(True))
        self.temp = TemporaryDirectory(prefix="minttv-virtual-", dir="/dev/shm")
        self.connection = None

    def _process(self):
        process = QProcess(self)
        process.setStandardOutputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())
        return process

    def position(self):
        self.screen.setGeometry(self.parent().rect())
        if self.active:
            self.screen.raise_()

    def present(self, visible):
        self.active = visible
        if not visible:
            self.buffer_notice.stop()
        if self.browser:
            self.browser.present(visible)
        self.position()
        self.screen.present(visible)

    def start(self):
        if self.started or self.dead:
            return
        self.started = True
        self.position()
        while True:
            number = 100 + secrets.randbelow(900)
            if not Path(f"/tmp/.X{number}-lock").exists() and not Path(f"/tmp/.X11-unix/X{number}").exists():
                break
        name = f":{number}"
        authority = Path(self.temp.name) / "authority"
        _authority(authority, number)
        self.environment = {"DISPLAY": name, "XAUTHORITY": str(authority), "MOZ_ENABLE_WAYLAND": "0"}
        width = min(1920, max(1280, round(self.screen.width() * self.screen.devicePixelRatioF())))
        height = round(width * 9 / 16)
        # Hide the pointer at the source without moving the desktop cursor.
        self.server.start(shutil.which("Xvfb"), [
            name, "-nolisten", "tcp", "-auth", str(authority), "-nocursor",
            "-screen", "0", f"{width}x{height}x24",
        ])
        self.poll.start()
        self.timeout.start()

    def _locate_display(self):
        if self.connection is None:
            try:
                self.connection = _open_display(self.environment["DISPLAY"], self.environment["XAUTHORITY"])
            except (error.DisplayError, OSError):
                return
            env = QProcessEnvironment.systemEnvironment()
            for key, value in self.environment.items():
                env.insert(key, value)
            # Isolate the player controls as well as the video. A busy or
            # missing desktop accessibility bus must not stall TV startup.
            config = Path("/usr/share/defaults/at-spi2/accessibility.conf")
            daemon = shutil.which("dbus-daemon")
            if daemon and config.is_file():
                address = f"unix:path={self.temp.name}/accessibility"
                self.environment["AT_SPI_BUS_ADDRESS"] = address
                env.insert("AT_SPI_BUS_ADDRESS", address)
                self.accessibility.setProcessEnvironment(env)
                self.accessibility.start(daemon, [
                    "--nofork", f"--config-file={config}", f"--address={address}",
                ])
            self.wm.setProcessEnvironment(env)
            self.wm.start(shutil.which("xfwm4"), ["--compositor=on", "--sm-client-disable"])
            return
        atom = self.connection.intern_atom("_NET_SUPPORTING_WM_CHECK")
        if self.connection.screen().root.get_full_property(atom, X.AnyPropertyType) is None:
            return
        if "AT_SPI_BUS_ADDRESS" in self.environment and not (Path(self.temp.name) / "accessibility").is_socket():
            return
        try:
            # The worker and foreground browser controls must not share a connection.
            self.screen.open_display(_open_display(self.environment["DISPLAY"],
                                                   self.environment["XAUTHORITY"]))
        except (error.DisplayError, OSError, ValueError):
            self._server_closed()
            return
        self.timeout.stop()
        self.poll.stop()
        self.browser = OfficialBrowser(
            shutil.which("firefox"), self.connection, self.keybindings,
            virtual_display=self.environment, standby_sink=self.sink,
        )
        self.browser.ready.connect(self._loaded)
        self.browser.audio_active.connect(self._audio_active)
        self.browser.audio_inactive.connect(self._audio_inactive)
        self.browser.failed.connect(self._failed)
        self.browser.programme_unavailable.connect(lambda request: self._failed(request, True))
        self.browser.closed.connect(self._failed)
        self.browser.action.connect(self._forward_action)
        if self.url:
            self.browser.open(self.url, self.generation)

    def retune(self, url):
        self.health.stop()
        self.picture.stop()
        self.generation += 1
        self.video_ready = False
        self._resume_since = None
        self.loaded = False
        self.url = url
        self.present(False)
        if self.browser:
            # Stop asynchronously. A pending open waits for the old process to
            # exit, reusing its private display without overlapping audio.
            self.browser.stop()
            if url:
                self.browser.open(url, self.generation)

    def _loaded(self, request):
        if request != self.generation or self.dead or not self.url:
            return
        self.video_ready = True
        self.health.start()
        self.picture.start()
        self.screen.capture()

    def prime(self):
        if not self.screen.fresh():
            self.screen.capture()

    def ensure_fresh(self):
        if self.screen.fresh() and self.screen.has_picture():
            return True
        self.loaded = False
        self.health.start()
        self.picture.start()
        self.screen.capture()
        return False

    def _check_picture(self):
        if (not self.picture.isActive() or self.dead or not self.url
                or not self.screen.has_picture()):
            return
        self.picture.stop()
        self.loaded = True
        self.health.start()
        if self.active:
            self.screen.present(True)
            if not self.buffer_notice.isActive():
                self.buffering.emit(False)
        self.buffer_notice.stop()
        self.ready.emit()

    def _audio_active(self):
        if self.video_ready and not self.dead:
            if not self.loaded and not self.picture.isActive():
                if not self.active:
                    # A stalled standby stream can briefly report an active
                    # input while Firefox replaces it. Require a second
                    # observation before switching to that recovering slot.
                    # First loads and healthy warm switches never wait here.
                    now = monotonic()
                    if self._resume_since is None:
                        self._resume_since = now
                    if now - self._resume_since < .4:
                        return
                self.picture.start()
                self.screen.capture()
            if self.loaded:
                self.health.start()

    def _audio_inactive(self):
        self._resume_since = None
        # Firefox can suspend or replace an input while buffering. Keep the
        # last frame, but never promote this slot until audio resumes.
        if self.loaded or self.picture.isActive():
            self.picture.stop()
            self.loaded = False
            if self.active:
                self.screen.pause()
                self.buffer_notice.start()
            self.health.start()

    def _stalled(self):
        if self.url and not self.dead:
            self._failed(self.generation)

    def _forward_action(self, action):
        if self.active:
            self.action.emit(action)

    def _failed(self, request, programme=False):
        if request != self.generation or self.dead or not self.url:
            return
        self.loaded = False
        self.unavailable.emit(programme)

    def _server_closed(self, *_args):
        if not self.dead:
            self.release()
            self.unavailable.emit(False)

    def release(self):
        if self.dead:
            return
        self.buffer_notice.stop()
        self.dead = True
        self.loaded = False
        self.poll.stop()
        self.timeout.stop()
        self.picture.stop()
        self.health.stop()
        self.screen.stop_capture()
        if self.browser:
            self.browser.release()
        elif self.connection:
            self.connection.close()
        for process in (self.wm, self.accessibility, self.server):
            if process.state() != QProcess.ProcessState.NotRunning:
                process.terminate()
                if not process.waitForFinished(500):
                    process.kill()
                    process.waitForFinished(500)
        self.screen.release()
        self.screen.deleteLater()
        self.temp.cleanup()


class FramebufferView(QWidget):
    """Paint the latest completed snapshot. Never read X11 from paintEvent."""

    captured = Signal()
    failed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()
        self.worker = None
        self.front = None
        self.captured_at = 0.
        self.generation = 0
        self.busy = False
        self.missed = 0
        self.last_tick = None
        self.refresh = QTimer(self, interval=40, timerType=Qt.TimerType.PreciseTimer)
        self.refresh.timeout.connect(self.capture)

    def open_display(self, connection, *, use_shm=True):
        try:
            self.worker = CaptureThread(connection, self, use_shm=use_shm)
        except ValueError:
            connection.close()
            raise
        self.worker.frame.connect(self._accept, Qt.ConnectionType.QueuedConnection)
        self.worker.failed.connect(self.failed)
        self.worker.start()

    def capture(self):
        if self.worker is None:
            return
        if self.refresh.isActive():
            now = monotonic()
            if self.last_tick is not None:
                self.missed += max(0, int((now - self.last_tick) / .04 + .25) - 1)
            self.last_tick = now
        if self.busy:
            if self.refresh.isActive():
                self.missed += 1
            return
        self.busy = True
        self.worker.requests.put(self.generation)

    @Slot(int, object)
    def _accept(self, generation, pixels):
        self.busy = False
        if self.worker is None or generation != self.generation:
            return
        if pixels is None:
            self.missed += int(self.refresh.isActive())
            return
        self.front = pixels
        self.captured_at = monotonic()
        if self.refresh.isActive():
            self.update()
        self.captured.emit()

    def fresh(self):
        return self.front is not None and monotonic() - self.captured_at <= .04

    def has_picture(self):
        if self.front is None:
            return False
        width, height = self.worker.width, self.worker.height
        for y in range(height // 4, height * 3 // 4, max(1, height // 16)):
            for component in range(3):
                offset = y * width * 4 + (width // 4) * 4 + component
                if max(self.front[offset:offset + 2 * width:64], default=0) > 30:
                    return True
        return False

    def pause(self):
        self.refresh.stop()
        self.last_tick = None
        self.generation += 1

    def present(self, visible):
        if visible:
            self.show()
            self.raise_()
            self.refresh.start()
            self.repaint()
        else:
            self.pause()
            self.hide()
            self.front = None

    def held_frame(self):
        width, height = self.worker.width, self.worker.height
        frame = QImage(self.front, width, height, width * 4, QImage.Format.Format_ARGB32)
        return frame.convertToFormat(QImage.Format.Format_RGB32)

    def paintEvent(self, event):
        if self.front is None:
            return
        width, height = self.worker.width, self.worker.height
        frame = QImage(self.front, width, height, width * 4, QImage.Format.Format_RGB32)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        size = QSize(width, height).scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                       size.width(), size.height())
        if target != self.rect():
            painter.fillRect(self.rect(), Qt.GlobalColor.black)
        painter.drawImage(target, frame)
        painter.end()

    def stop_capture(self):
        self.present(False)
        if self.worker is not None:
            self.worker.stop()

    def release(self):
        self.stop_capture()
        self.close()
        if self.worker is not None:
            # StandbyScreen terminates its own Xvfb before this final join, so
            # even a GetImage waiting for a reply cannot hang at shutdown.
            self.worker.wait()
            self.worker = None


class PreloadedBrowser(QObject):
    """Route prepared channels to embedded browser windows and keep other URLs on the existing path."""

    ready = Signal(int)
    standby_failed = Signal(str)
    standby_loaded = Signal(float)
    buffering_changed = Signal(int, bool)
    failed = Signal(int)
    programme_unavailable = Signal(int)
    closed = Signal(int)
    action = Signal(object)
    cover_changed = Signal(bool)

    def __init__(self, fallback, host, keybindings):
        super().__init__(host)
        self.fallback = fallback
        self.host = host
        self.keybindings = keybindings
        self.urls = ()
        self.slots = {}
        self.idle = []
        self.retries = {}
        self._started_at = {}
        self.trim = QTimer(self, singleShot=True, interval=5000)
        self.trim.timeout.connect(self._trim)
        self.waiting = self.visible = self.target = None
        self._recovered_request = None
        self._restarted_neighbours = set()
        self.volume = (50, False)
        self.sink = f"minttv-standby-{os.getpid()}-{secrets.token_hex(3)}"
        self.module = None
        self.releasing = False
        self.disabled = False
        self.audio = QProcess(self)
        self.audio.finished.connect(self._sink_created)
        self.audio.errorOccurred.connect(self._sink_error)
        self.audio.setStandardErrorFile(QProcess.nullDevice())
        self.warmup = QTimer(self, singleShot=True)
        self.warmup.timeout.connect(self._warm)
        for name in ("ready", "failed", "programme_unavailable", "closed", "action"):
            getattr(fallback, name).connect(getattr(self, name))
        fallback.cover_changed.connect(self._fallback_cover)

    @classmethod
    def wrap(cls, fallback, host, keybindings):
        if (fallback and os.access("/dev/shm", os.W_OK)
                and all(shutil.which(name) for name in ("Xvfb", "xfwm4", "pactl"))):
            return cls(fallback, host, keybindings)
        return fallback

    def prepare(self, target, urls):
        if self.releasing or self.disabled:
            return
        changed = target != self.target
        self.target, self.urls = target, urls
        if self.waiting and self.waiting[0] != target:
            self.waiting = None
            self.cover_changed.emit(False)
        if self.visible and self.visible.url != target:
            self.visible.present(False)
            self.visible = None
        for url in self.slots.keys() | self.retries.keys():
            if url not in urls:
                self.invalidate(url)
        if self.idle:
            self.trim.start()
        if not urls:
            self.warmup.stop()
        elif self.module:
            if changed or not self.warmup.isActive():
                self.warmup.start(160)
        elif self.audio.state() == QProcess.ProcessState.NotRunning:
            self.audio.start(shutil.which("pactl"), [
                "load-module", "module-null-sink", f"sink_name={self.sink}",
                "sink_properties=device.description=MintTV-Standby",
            ])

    @property
    def dropped_frames(self):
        # On the website path count missed capture deadlines, not decoder
        # statistics that are unavailable outside the browser.
        return getattr(getattr(self.visible, "screen", None), "missed", 0)

    def _trim(self):
        while self.idle and len(self.slots) + len(self.idle) > len(self.urls):
            slot = self.idle.pop()
            slot.release()
            slot.deleteLater()

    def _sink_error(self, code):
        if code == QProcess.ProcessError.FailedToStart:
            self._sink_created(1, None)

    def _sink_created(self, status, _exit):
        result = bytes(self.audio.readAllStandardOutput()).strip()
        if status == 0 and result.isdigit():
            self.module = result.decode()
            if not self.releasing:
                if self.waiting:
                    self._ensure(self.waiting[0])
                self.warmup.start(160)
        elif not self.releasing:
            self.disabled = True
            if self.waiting:
                url, request = self.waiting
                self.waiting = None
                self.fallback.open(url, request)

    def _warm(self):
        if self.releasing or not self.module:
            return
        # Starting three cold Yangshipin players at once can leave the
        # selected one buffering. Start the selected stream first, then
        # stagger neighbours from the same service. Direct tunes always
        # call _ensure immediately, including a previously deferred station.
        centre = self.slots.get(self.target)
        priority = self.target in _YANGSHIPIN and not (centre and centre.loaded)
        started_satellite = False
        for url in self.urls:
            if url == self.target or url in self.retries or url in self.slots:
                continue
            if url in _YANGSHIPIN:
                if priority:
                    continue
                if started_satellite:
                    self.warmup.start(6000)
                    continue
                started_satellite = True
            origin = urlsplit(url).hostname
            if sum(candidate != self.target and not screen.loaded and urlsplit(candidate).hostname == origin
                   for candidate, screen in self.slots.items()) >= 2:
                continue
            self._ensure(url)

    def prepared(self, url):
        return url in self.slots

    def prime(self, url):
        # Overlap one complete snapshot with painting the transition cover.
        # This neither opens a page nor enables the standby audio.
        slot = self.slots.get(url)
        if slot and slot.loaded and not slot.active:
            slot.prime()

    def can_promote(self, url):
        slot = self.slots.get(url)
        return bool(slot and slot.loaded)

    def _ensure(self, url):
        slot = self.slots.get(url)
        if slot:
            return slot
        self._started_at[url] = monotonic()
        if self.idle:
            slot = self.idle.pop()
            self.slots[url] = slot
            slot.retune(url)
        else:
            slot = StandbyScreen(self.host, url, self.keybindings, self.sink)
            self.slots[url] = slot
            slot.ready.connect(lambda: self._preloaded(slot))
            slot.unavailable.connect(lambda programme: self._unavailable(slot, programme))
            slot.buffering.connect(lambda active: self._buffering(slot, active))
            slot.action.connect(self.action)
            slot.start()
        return slot

    def _buffering(self, slot, active):
        if not self.releasing and self.visible is slot:
            self.buffering_changed.emit(self._visible_request, active)

    def invalidate(self, url):
        self._restarted_neighbours.discard(url)
        self._started_at.pop(url, None)
        timer = self.retries.pop(url, None)
        if timer:
            timer.stop()
            timer.deleteLater()
        slot = self.slots.pop(url, None)
        if slot is None:
            return
        if self.visible is slot:
            self.visible = None
        if slot.dead:
            slot.deleteLater()
        else:
            slot.retune(None)
            self.idle.append(slot)

    def _preloaded(self, slot):
        if self.releasing or self.slots.get(slot.url) is not slot:
            return
        started = self._started_at.pop(slot.url, None)
        if started is not None:
            _LOG.info("Standby stream ready: channel %s", official_number(slot.url))
            if slot.url != self.target:
                self.standby_loaded.emit((monotonic() - started) * 1000)
        if self.waiting and self.waiting[0] == slot.url:
            self._show(slot, self.waiting[1])
        if any(url not in self.slots and url not in self.retries for url in self.urls):
            if slot.url in _YANGSHIPIN or not self.warmup.isActive():
                self.warmup.start(160)

    def _unavailable(self, slot, programme=False):
        if self.releasing:
            return
        if slot in self.idle:
            self.idle.remove(slot)
            slot.deleteLater()
            return
        url = slot.url
        if self.slots.get(url) is not slot:
            return
        request = None
        if self.visible is slot:
            request = self._visible_request
        elif self.waiting and self.waiting[0] == url:
            request = self.waiting[1]
            self.waiting = None
        if (not programme and request is None and url in self.urls and not slot.dead
                and url not in self._restarted_neighbours
                and (getattr(slot, "video_ready", False) or official_number(url) in REGIONAL_PAGES)):
            # A lost standby track need not take its station out of the
            # channel order. Try once in place, then use the normal backoff.
            self._restarted_neighbours.add(url)
            _LOG.info("Reopening stalled neighbour %s", official_number(url))
            slot.retune(url)
            return
        if (not programme and request is not None and not slot.dead and getattr(slot, "video_ready", False)
                and self._recovered_request != request):
            _LOG.info("Official audio stalled, reopening selected player")
            self._recovered_request = request
            self.waiting = (url, request)
            self.cover_changed.emit(True)
            self.visible = None
            slot.retune(url)
            return
        self.invalidate(url)
        if request is not None:
            self.cover_changed.emit(False)
            (self.programme_unavailable if programme else self.failed).emit(request)
        elif url in self.urls:
            self.standby_failed.emit(url)
            self.warmup.start(160)
            timer = self.retries[url] = QTimer(self, singleShot=True, interval=30000)

            def retry():
                if self.retries.get(url) is timer:
                    self.retries.pop(url)
                    timer.deleteLater()
                    self._warm()

            timer.timeout.connect(retry)
            timer.start()

    def _show(self, slot, request):
        # Re-sample on promotion instead of showing a stale standby picture.
        if not slot.ensure_fresh():
            return
        self.waiting = None
        self.visible = slot
        self._visible_request = request
        slot.browser.set_volume(*self.volume)
        slot.present(True)
        self.cover_changed.emit(False)
        self.ready.emit(request)

    def open(self, url, request):
        if self.disabled:
            self.fallback.open(url, request)
            return
        if self.visible:
            self.visible.present(False)
            self.visible = None
        if url in self.retries:
            self.invalidate(url)
        self.waiting = (url, request)
        self.cover_changed.emit(True)
        if self.module:
            slot = self._ensure(url)
            if slot.loaded:
                self._show(slot, request)
            elif slot.video_ready:
                # The viewer has selected a previously healthy but currently
                # interrupted neighbour. Give recovery the same priority as
                # an interruption that happened in the foreground.
                self.buffering_changed.emit(request, True)

    def _fallback_cover(self, visible):
        if self.disabled:
            self.cover_changed.emit(visible)

    def stop(self):
        self.waiting = None
        if self.visible:
            self.visible.present(False)
            self.visible = None
        if self.disabled:
            self.fallback.stop()
        else:
            self.cover_changed.emit(False)

    def release(self):
        if self.releasing:
            return
        self.releasing = True
        self.trim.stop()
        self.warmup.stop()
        for timer in self.retries.values():
            timer.stop()
        self.retries.clear()
        self.stop()
        self.fallback.release()
        for slot in (*self.slots.values(), *self.idle):
            slot.release()
        self.slots.clear()
        self.idle.clear()
        if self.audio.state() != QProcess.ProcessState.NotRunning:
            self.audio.waitForFinished(1000)
        if self.module:
            self.audio.start(shutil.which("pactl"), ["unload-module", self.module])
            if not self.audio.waitForFinished(1200):
                self.audio.kill()
                self.audio.waitForFinished(500)

    def set_volume(self, volume, muted):
        self.volume = (volume, muted)
        self.fallback.set_volume(volume, muted)
        if self.visible:
            self.visible.browser.set_volume(volume, muted)

    def reposition(self):
        if self.disabled:
            self.fallback.reposition()
            return
        for slot in self.slots.values():
            slot.position()

    def transition_in_foreground(self, main_window):
        return self.fallback.transition_in_foreground(main_window)

    @property
    def embedded(self):
        return not self.disabled or getattr(self.fallback, "embedded", False)

    @property
    def is_open(self):
        return bool(self.waiting or self.visible or self.fallback.is_open)
