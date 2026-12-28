"""Embedded official players. WebView2 and WebKit share the same handoff logic."""

from __future__ import annotations

import ctypes as ct
import json
import logging
import math
import os
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QWidget

from minttv import PROJECT_ROOT
from minttv.channels.official_catalog import official_number, parse_official_pages
from minttv.channels.regional_pages import PLAYER_PAGES

_LOG = logging.getLogger("minttv.webview2")
_SCRIPT = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")


def station_for(url: str) -> dict:
    """Only allow a packaged regional page or the exact validated CCTV route."""
    number = official_number(url)
    page = PLAYER_PAGES.get(number)
    if page and page.url == url:
        return dict(number=number, provider=page.provider, url=url, name=page.choice,
                    entry=page.entry_url)
    url = parse_official_pages({"channels": {str(number): url}})[number]
    return dict(number=number, provider="cctv", url=url, entry=url)


def webview_version() -> str | None:
    loader = ct.WinDLL(str(PROJECT_ROOT / "WebView2Loader.dll"))
    version = ct.c_wchar_p()
    get = loader.GetAvailableCoreWebView2BrowserVersionString
    get.argtypes = (ct.c_wchar_p, ct.POINTER(ct.c_wchar_p))
    get.restype = ct.c_long
    if get(None, ct.byref(version)) < 0 or not version:
        return None
    try:
        return version.value
    finally:
        ct.windll.ole32.CoTaskMemFree(version)


class _Native:
    """Bind only the small adapter shipped beside MintTV.exe."""

    def __init__(self):
        version = webview_version()
        if not version:
            raise OSError("Microsoft Edge WebView2 Runtime is missing")
        _LOG.info("WebView2 version %s", version)
        self.dll = ct.WinDLL(str(PROJECT_ROOT / "MintTVWeb.dll"))
        ptr, text = ct.c_void_p, ct.c_wchar_p
        for name, args, result in (
            ("mt_create", (ptr, text, text), ptr),
            ("mt_resize", (ptr,), None),
            ("mt_mute", (ptr, ct.c_int), ct.c_int),
            ("mt_pause_picture", (ptr,), None),
            ("mt_poll", (ptr, text, text, ct.c_uint), ct.c_int),
            ("mt_close", (ptr,), None),
        ):
            fn = getattr(self.dll, name)
            fn.argtypes, fn.restype = args, result

    def create(self, view, profile, url):
        # Prevent the native browser child from taking keyboard focus from Qt.
        hwnd = int(view.winId())
        ct.windll.user32.EnableWindow(ct.c_void_p(hwnd), False)
        return self.dll.mt_create(hwnd, str(profile), url)

    def poll(self, handle, script):
        result = ct.create_unicode_buffer(1024)
        status = self.dll.mt_poll(handle, script, result, len(result))
        if status < 0:
            raise OSError("WebView2 controller failed")
        return json.loads(result.value) if status else None

    def resize(self, handle):
        self.dll.mt_resize(handle)

    def mute(self, handle, muted):
        return bool(self.dll.mt_mute(handle, muted))

    def pause_picture(self, handle):
        self.dll.mt_pause_picture(handle)

    def close(self, handle):
        self.dll.mt_close(handle)


class _ProgrammeUnavailable(Exception):
    """The broadcaster has explicitly excluded this programme."""


class _Slot:
    def __init__(self, pool, url):
        self.url = url
        self.station = station_for(url)
        self.arm(None)
        self.view = QWidget(pool.host)
        self.view.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.view.setGeometry(pool.host.rect())
        self.view.hide()
        self.native = pool.native
        try:
            self.handle = self.native.create(self.view, pool.profile, self.station["entry"])
        except OSError:
            self.view.deleteLater()
            raise
        if not self.handle:
            self.view.deleteLater()
            raise OSError("Embedded player initialization failed")
        self.created = monotonic()
        self.last_change = self.created
        self.last_sample = None
        self.loaded = self.reported = False
        self.drops = 0
        self.next_update = 0.
        self.shown_at = None
        self.resumed_at = self.created

    def arm(self, request):
        self.presented = None
        station = dict(self.station, presentation=request)
        self.script = _SCRIPT.replace("__STATION__", json.dumps(station))

    def sample(self, now, volume, cursor_hidden):
        # No media or page content crosses into Python. Validate the few
        # numerical playback counters before using them for promotion.
        script = self.script.replace("__VOLUME__", str(volume / 100))
        script = script.replace("__CURSOR__", '"none"' if cursor_hidden else '"default"')
        data = self.native.poll(self.handle, script)
        if not isinstance(data, dict):
            return
        if self.station["provider"] == "cctv" and data.get("unavailable") is True:
            raise _ProgrammeUnavailable
        values = [data.get(k) for k in ("time", "frames", "drops")]
        if not all(type(v) in (int, float) and 0 <= v <= 1e15 and math.isfinite(v) for v in values):
            return
        stamp = tuple(values[:2])
        self.drops = int(values[2])
        if (self.last_sample is not None and stamp[0] > self.last_sample[0]
                and (stamp[1] > self.last_sample[1] or stamp[1] == self.last_sample[1] == 0)
                and data.get("audio") is not False):
            self.last_change = now
            self.loaded = True
        self.last_sample = stamp
        if type(data.get("presented")) is int and data.get("audio") is not False:
            self.presented = data["presented"]

    def healthy(self, now):
        return self.loaded and now - self.last_change < 2.5

    def map_behind(self):
        # A retained direct video may also be above this WebView.
        self.view.lower()
        self.view.show()
        self.view.lower()

    def hide(self):
        if self.shown_at is not None:
            if not self.native.mute(self.handle, True):
                self.close()
                return False
            self.shown_at = None
            self.arm(None)
        self.view.hide()
        return True

    def close(self):
        if self.handle:
            self.native.close(self.handle)
            self.handle = None
            self.view.hide()
            self.view.deleteLater()


class EmbeddedBrowser(QObject):
    ready = Signal(int)
    closed = Signal(int)
    failed = Signal(int)
    programme_unavailable = Signal(int)
    action = Signal(object)
    cover_changed = Signal(bool)
    standby_loaded = Signal(float)
    standby_failed = Signal(str)
    buffering_changed = Signal(int, bool)
    embedded = True

    def __init__(self, host, profile, *, native):
        super().__init__(host)
        self.host = host
        self.profile = profile
        self.native = native
        self.slots = {}
        self.wanted = ()
        self.target = self.active = self.request = None
        self.held = None
        self.notified = self.buffering = False
        self.volume, self.muted = 50, False
        self.cursor_hidden = False
        self.retry = {}
        self.start_at = 0.
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self._update)

    @property
    def is_open(self):
        return self.request is not None

    @property
    def dropped_frames(self):
        return self.active.drops if self.active else 0

    def transition_in_foreground(self, main_window):
        # In particular, hide the topmost OSD when Alt+Tab leaves MintTV.
        return self.host.window().isActiveWindow() and not self.host.window().isMinimized()

    def prepared(self, url):
        return url in self.slots

    def can_promote(self, url):
        return url in self.slots and self.slots[url].healthy(monotonic())

    def reposition(self):
        views = set(self.slots.values())
        if self.held is not None:
            views.add(self.held)
        for slot in views:
            slot.view.setGeometry(self.host.rect())
            self.native.resize(slot.handle)

    def hold_picture(self):
        """Keep the actual WebView on top, never grab its empty Qt parent."""
        if self.held is not None:
            return True
        slot = self.active
        if not self.notified or slot is None or slot.shown_at is None:
            return False
        if not self.native.mute(slot.handle, True):
            return False
        self.held = slot
        self.native.pause_picture(slot.handle)
        return True

    def release_picture(self):
        """Drop the outgoing layer only after the replacement has a frame."""
        slot, self.held = self.held, None
        if slot is None or slot is self.active:
            return
        if self.slots.get(slot.url) is not slot:
            slot.close()
            return
        slot.view.hide()
        # The next normal sample resumes this muted neighbour. Paused time
        # must not count against its stream health timeout.
        slot.resumed_at = monotonic()
        slot.next_update = 0

    def set_cursor_hidden(self, hidden):
        if self.cursor_hidden != hidden:
            self.cursor_hidden = hidden
            for slot in self.slots.values():
                slot.next_update = 0

    def prepare(self, target, urls):
        if self.target != target:
            self.stop()
        self.target = target
        self.wanted = tuple(dict.fromkeys(urls))
        for url in list(self.slots):
            if url not in self.wanted:
                self.invalidate(url)
        self.retry = {url: end for url, end in self.retry.items() if url in self.wanted}
        self.start_at = monotonic() + .16
        if self.wanted:
            self.timer.start()
        else:
            self.timer.stop()

    def _ensure(self, url):
        if url not in self.slots:
            self.slots[url] = _Slot(self, url)
        return self.slots[url]

    def open(self, url, request):
        self.stop()
        self.target, self.request = url, request
        self.cover_changed.emit(True)
        try:
            self.active = self._ensure(url)
        except (OSError, ValueError):
            _LOG.warning("Cannot start official channel %s", official_number(url))
            self._fail(url)
            return
        self.active.next_update = 0
        if self.active is self.held:
            self.active.resumed_at = monotonic()
        self.timer.start()
        if self.can_promote(url):
            self._show(self.active, monotonic())

    def _show(self, slot, now):
        if slot is not self.active or slot.shown_at is not None:
            return
        slot.view.setGeometry(self.host.rect())
        self.native.resize(slot.handle)
        if self.held is not slot:
            slot.map_behind()
        slot.shown_at = now
        slot.arm(self.request)
        slot.next_update = 0
        self.timer.setInterval(16)

    def set_volume(self, volume, muted):
        self.volume, self.muted = max(0, min(int(volume), 100)), bool(muted)
        if self.active:
            self.active.next_update = 0
            if (self.notified and self.active is not self.held
                    and not self.native.mute(self.active.handle, self.muted)):
                self._fail(self.active.url)
        for slot in self.slots.values():
            if slot.loaded:
                slot.next_update = 0

    def _warm(self, now):
        if now < self.start_at:
            return
        for url in self.wanted:
            if url == self.target or url in self.slots or now < self.retry.get(url, 0):
                continue
            # Give the selected page first use of its platform, then start
            # one neighbour at a time for that platform.
            if any(not s.loaded and urlsplit(s.url).hostname == urlsplit(url).hostname
                   for s in self.slots.values()):
                continue
            try:
                self._ensure(url)
            except (ValueError, OSError):
                self._fail(url)
            self.start_at = now + .25
            break

    def _update(self):
        now = monotonic()
        self._warm(now)
        for url, slot in list(self.slots.items()):
            if self.slots.get(url) is not slot:
                continue
            if slot is self.held and slot is not self.active:
                continue  # The poll script normally restarts a paused video.
            if now >= slot.next_update:
                try:
                    slot.sample(now, self.volume, self.cursor_hidden)
                except _ProgrammeUnavailable:
                    self._fail(url, programme=True)
                    continue
                except (OSError, ValueError):
                    self._fail(url)
                    continue
                if slot is self.active and not self.notified and slot.shown_at is not None:
                    interval = 0.
                elif not slot.loaded or (slot is self.active and not self.notified):
                    interval = .1
                else:
                    interval = .4 if slot is self.active else .9
                slot.next_update = now + interval
            if (not slot.loaded and now - slot.created > 50) or (
                    slot.loaded and now - max(slot.last_change, slot.resumed_at) > 18):
                self._fail(url)
                continue
            if slot is not self.active:
                if slot.loaded and not slot.reported:
                    slot.reported = True
                    self.standby_loaded.emit((now - slot.created) * 1000)
                continue
            if not self.notified:
                if slot.shown_at is not None and now - slot.shown_at > 8:
                    self._fail(url)
                    continue
                if not slot.healthy(now):
                    continue
                self._show(slot, now)
                if slot.presented != self.request:
                    continue
                if not self.native.mute(slot.handle, self.muted):
                    self._fail(url)
                    continue
                slot.view.raise_()
                self.timer.setInterval(50)
                self.notified = slot.reported = True
                slot.arm(None)
                self.cover_changed.emit(False)
                self.ready.emit(self.request)
            elif self.buffering != (not slot.healthy(now)):
                self.buffering = not self.buffering
                self.buffering_changed.emit(self.request, self.buffering)

    def _fail(self, url, *, programme=False):
        if programme:
            _LOG.warning("CCTV website does not offer the current programme on channel %s", official_number(url))
        else:
            _LOG.warning("Official playback failed in %s, channel %s", type(self).__name__, official_number(url))
        request = self.request if self.target == url else None
        if request is not None and self.notified and not programme:
            # An automatic backup can replace a live page without a keypress.
            # Let the UI retain it before invalidate() detaches its controller.
            self.cover_changed.emit(True)
        self.invalidate(url)
        if request is not None:
            (self.programme_unavailable if programme else self.failed).emit(request)
        else:
            self.retry[url] = monotonic() + 60
            self.standby_failed.emit(url)

    def stop(self):
        was_open = self.is_open
        if self.active is not None and self.active is self.held:
            self.active.shown_at = None
            self.active.arm(None)
            if not self.notified:
                # A rapid return to this same page may have resumed the video.
                self.native.pause_picture(self.active.handle)
        elif self.active and not self.active.hide():
            self.slots.pop(self.active.url, None)
        self.request = self.active = None
        self.notified = self.buffering = False
        self.timer.setInterval(50)
        if was_open:
            self.cover_changed.emit(False)

    def invalidate(self, url):
        if self.is_open and self.target == url:
            self.stop()
        slot = self.slots.pop(url, None)
        if slot and slot is not self.held:
            slot.close()
        self.retry.pop(url, None)

    def release(self):
        self.timer.stop()
        self.stop()
        self.release_picture()
        for slot in self.slots.values():
            slot.close()
        self.slots.clear()
        self.wanted = ()


class WindowsBrowser(EmbeddedBrowser):
    def __init__(self, host, state_dir, *, native=None):
        profile = Path(state_dir) / "WebView2"
        profile.mkdir(parents=True, exist_ok=True)
        if native is None:
            native = _Native()
            # Scope playback policy to the dedicated MintTV browser process.
            name = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
            os.environ[name] = (os.environ.get(name, "") +
                                " --autoplay-policy=no-user-gesture-required --hide-scrollbars").strip()
        super().__init__(host, profile, native=native)
