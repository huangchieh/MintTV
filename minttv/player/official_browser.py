"""Open official live pages in Firefox and handle keys on its own X11 window."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal
from Xlib import X, XK, display, error
from Xlib.ext import shape, xtest

from minttv.channels.official_catalog import official_number
from minttv.channels.regional_pages import PLAYER_PAGES
from minttv.input.actions import ActionType
from minttv.input.keyboard import parse_binding_descriptor, resolve_action
from minttv.input.volume_keys import VolumeKeys
from minttv.player.browser_audio import BrowserAudio

_MODIFIERS = {
    "ctrl": X.ControlMask,
    "alt": X.Mod1Mask,
    "shift": X.ShiftMask,
    "meta": X.Mod4Mask,
}
_KEYSYMS = {
    "space": ("space",),
    "return": ("Return",),
    "enter": ("KP_Enter",),
    "pageup": ("Prior", "KP_Prior"),
    "pagedown": ("Next", "KP_Next"),
    "backspace": ("BackSpace",),
    "escape": ("Escape",),
    "up": ("Up", "KP_Up"),
    "down": ("Down", "KP_Down"),
    "left": ("Left",),
    "right": ("Right",),
}
_PREFS = '''
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("browser.link.open_newwindow.override.external", 1);
user_pref("media.autoplay.default", 0);
'''
_LOG = logging.getLogger("minttv.browser")


class OfficialBrowser(QObject):
    ready = Signal(int)
    audio_active = Signal()
    audio_inactive = Signal()
    failed = Signal(int)
    programme_unavailable = Signal(int)
    closed = Signal(int)
    action = Signal(object)
    cover_changed = Signal(bool)

    def __init__(self, program: str, connection, keybindings, *, kiosk: bool = True,
                 virtual_display=None, standby_sink=None, host=None):
        super().__init__()
        self._program = program
        self._display = connection
        self._root = connection.screen().root
        self._kiosk = kiosk
        self._standby_sink = standby_sink
        self._virtual_display = virtual_display is not None
        self._host = host
        self.embedded = host is not None
        self._load_timeout_ms = 75000 if standby_sink else 55000
        self._presented = standby_sink is None
        self._client_list = connection.intern_atom("_NET_CLIENT_LIST")
        self._active_window = connection.intern_atom("_NET_ACTIVE_WINDOW")
        self._pid_atom = connection.intern_atom("_NET_WM_PID")
        self._keys = self._build_keys(keybindings)
        self._volume_keys = VolumeKeys(self)
        self._volume_keys.triggered.connect(self.action.emit)
        self._profile = TemporaryDirectory(prefix="minttv-firefox-")
        prefs = _PREFS
        if os.getenv("MINTTV_USE_SYSTEM_PROXY") != "1":
            prefs += 'user_pref("network.proxy.type", 0);\n'
        if virtual_display or self.embedded:
            prefs += 'user_pref("media.suspend-bkgnd-video.enabled", false);\n'
            # This temporary profile renders only the embedded TV surface.
            # Open station links in place so the portal preview cannot keep
            # playing behind the selected channel.
            prefs += 'user_pref("browser.link.open_newwindow", 1);\n'
            prefs += 'user_pref("full-screen-api.warning.timeout", 0);\n'
            prefs += 'user_pref("full-screen-api.transition-duration.enter", "0 0");\n'
        if self.embedded:
            # Only the video element should fill the child. MintTV owns
            # the top-level window and its fullscreen state.
            prefs += 'user_pref("full-screen-api.ignore-widgets", true);\n'
            prefs += 'user_pref("full-screen-api.transition-duration.leave", "0 0");\n'
        (Path(self._profile.name) / "user.js").write_text(prefs, encoding="utf-8")
        self._process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("MOZ_ACCESSIBILITY_ATK2", "1")
        # Give each browser a distinct restore group. Moving or muting one
        # player must not change the other Firefox streams in the session.
        group = virtual_display["DISPLAY"] if virtual_display else "main"
        environment.insert("PULSE_PROP", f"module-stream-restore.id=sink-input-by-application-name:MintTV-Firefox-{group}")
        if virtual_display:
            for key, value in virtual_display.items():
                environment.insert(key, value)
            # Without desktop accessibility enabled, current Firefox may
            # never expose the video button. Use only our private AT-SPI bus.
            if virtual_display.get("AT_SPI_BUS_ADDRESS"):
                environment.insert("GNOME_ACCESSIBILITY", "1")
        if standby_sink:
            environment.insert("PULSE_SINK", standby_sink)
        self._process.setProcessEnvironment(environment)
        self._process.setStandardOutputFile(QProcess.nullDevice())
        self._process.setStandardErrorFile(QProcess.nullDevice())
        self._process.finished.connect(self._finished)
        self._process.errorOccurred.connect(self._process_error)
        self._navigation = QProcess(self)
        self._navigation.setProcessEnvironment(environment)
        self._navigation.setStandardOutputFile(QProcess.nullDevice())
        self._navigation.setStandardErrorFile(QProcess.nullDevice())
        self._navigation.finished.connect(self._navigation_finished)
        self._navigation.errorOccurred.connect(self._navigation_error)
        self._queued_channel = None
        self._last_url = None
        self._channel = None
        self._page = None
        self._fullscreen_probe = QProcess(self)
        self._fullscreen_probe.setWorkingDirectory(str(Path(__file__).resolve().parents[2]))
        self._fullscreen_probe.setProcessEnvironment(environment)
        self._fullscreen_probe.setStandardErrorFile(QProcess.nullDevice())
        self._fullscreen_probe.finished.connect(self._fullscreen_control_found)
        self._fullscreen_request = None
        self._fullscreen_confirmed = False
        self._audio_playing = False
        self._revealed = False
        self._audio = BrowserAudio(self)
        self._audio.playing.connect(self._on_audio_playing)
        self._audio.inactive.connect(self._on_audio_inactive)
        if standby_sink:
            self._audio.set_output(standby_sink)
        self._timer = QTimer(self, interval=25)
        self._timer.timeout.connect(self._poll)
        self._timeout = QTimer(self, singleShot=True, interval=12000)
        self._timeout.timeout.connect(self._timed_out)
        self._kill_timer = QTimer(self, singleShot=True, interval=1200)
        self._kill_timer.timeout.connect(self._process.kill)
        self._pending = None
        self._request = None
        self._window = None
        self._released = False

    @classmethod
    def create(cls, keybindings, *, host=None):
        program = shutil.which("firefox")
        if not program:
            return None
        try:
            connection = display.Display()
        except error.DisplayError:
            return None
        try:
            return cls(program, connection, keybindings, host=host)
        except Exception:
            connection.close()
            raise

    def _build_keys(self, keybindings):
        bindings = dict(keybindings)
        bindings["Escape"] = "escape"
        bindings["Ctrl+Q"] = "quit"
        keys = {}
        locks = {0, X.LockMask}
        num_lock = self._display.keysym_to_keycode(XK.string_to_keysym("Num_Lock"))
        for index, keycodes in enumerate(self._display.get_modifier_mapping()):
            if num_lock and num_lock in keycodes:
                locks |= {value | (1 << index) for value in locks}
                break

        for descriptor in (*bindings, *(str(n) for n in range(10))):
            parsed = parse_binding_descriptor(descriptor)
            if parsed is None:
                continue
            mods, key = parsed
            action = resolve_action(key, keybindings=bindings, **{mod: True for mod in mods})
            if action is None:
                continue
            names = _KEYSYMS.get(key, (key.upper(),) if key[0] == "f" and key[1:].isdigit() else (key,))
            if action.is_digit:
                names = (key, f"KP_{key}")
            for name in names:
                code = self._display.keysym_to_keycode(XK.string_to_keysym(name))
                if code:
                    for lock in locks:
                        keys[code, sum(_MODIFIERS[mod] for mod in mods) | lock] = action
        return keys

    def open(self, url: str, request: int):
        if self._window is not None and self._process.state() == QProcess.ProcessState.Running:
            self.cover_changed.emit(True)
            self._queued_channel = (url, request)
            self._revealed = True
            self._audio.gate(True)
            self._navigate_pending()
            return
        self.stop()
        self.cover_changed.emit(True)
        self._pending = (url, request)
        if self._process.state() == QProcess.ProcessState.NotRunning:
            self._start_pending()

    def _start_pending(self):
        if self._pending is None:
            return
        url, self._request = self._pending
        self._pending = None
        self._reset_channel(url)
        mode = "--no-remote" if self._virtual_display else "--new-instance"
        args = [mode, "--profile", self._profile.name]
        if self._kiosk:
            args.append("--kiosk")
        self._timeout.start(12000)
        self._timer.start()
        self._process.start(self._program, [*args, self._entry_url()])

    def _entry_url(self):
        return self._page.entry_url if self._page else self._last_url

    def _reset_channel(self, url):
        self._route_mouse_to_host(False)
        self._last_url = url
        self._channel = official_number(url)
        page = PLAYER_PAGES.get(self._channel)
        self._page = page if page and page.url == url else None
        self._fullscreen_confirmed = self._audio_playing = self._revealed = False
        self._audio.gate(True)

    def _navigate_pending(self):
        if self._queued_channel is None or self._navigation.state() != QProcess.ProcessState.NotRunning:
            return
        url, self._request = self._queued_channel
        self._queued_channel = None
        self._stop_fullscreen_probe()
        self._reset_channel(url)
        self._timeout.start(self._load_timeout_ms)
        self._audio.start(self._process.processId(), self._channel, switching=True)
        self._navigation.start(self._program, ["--profile", self._profile.name, self._entry_url()])

    def _navigation_finished(self, status, _exit_status):
        if self._request is None or self._released:
            return
        if status:
            pending = self._queued_channel or (self._last_url, self._request)
            self.stop()
            self._pending = pending
            if self._process.state() == QProcess.ProcessState.NotRunning:
                self._start_pending()
            return
        if self._queued_channel is not None:
            self._navigate_pending()
        else:
            self.fullscreen_video()

    def _navigation_error(self, code):
        if code == QProcess.ProcessError.FailedToStart:
            self._navigation_finished(1, None)

    def stop(self):
        self._volume_keys.stop()
        self._pending = None
        self._queued_channel = None
        self._request = None
        self._window = None
        self._stop_fullscreen_probe()
        self._audio.stop()
        self._timer.stop()
        self._timeout.stop()
        if self._navigation.state() != QProcess.ProcessState.NotRunning:
            self._navigation.kill()
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self.cover_changed.emit(True)
            self._process.terminate()
            self._kill_timer.start()

    def release(self):
        if self._released:
            return
        self._released = True
        self.stop()
        self._audio.release()
        if self._fullscreen_probe.state() != QProcess.ProcessState.NotRunning:
            self._fullscreen_probe.waitForFinished(500)
        if self._navigation.state() != QProcess.ProcessState.NotRunning:
            self._navigation.waitForFinished(500)
        if not self._process.waitForFinished(1500):
            self._process.kill()
            self._process.waitForFinished(1000)
        try:
            self._display.close()
        except error.ConnectionClosedError:
            pass
        self._profile.cleanup()

    def _finished(self, *_):
        self._volume_keys.stop()
        request, had_window = self._request, self._window is not None
        self._kill_timer.stop()
        self._timer.stop()
        self._timeout.stop()
        self._window = self._request = None
        self._stop_fullscreen_probe()
        self._audio.stop()
        if self._pending is None:
            self.cover_changed.emit(False)
        if request is not None:
            (self.closed if had_window else self.failed).emit(request)
        self._start_pending()

    def _process_error(self, code):
        if code == QProcess.ProcessError.FailedToStart:
            self._finished()

    def _timed_out(self):
        request = self._request
        _LOG.warning("Official channel %s load timed out (window=%s, fullscreen=%s, audio=%s)",
                     self._channel, self._window is not None, self._fullscreen_confirmed,
                     self._audio_playing)
        self.stop()
        if request is not None:
            self.failed.emit(request)

    def fullscreen_video(self, verify_only=False):
        if self._window is None or not self._display.has_extension("XTEST"):
            return
        page = self._page
        if page and page.provider != "chengdu" and not self._audio_playing:
            # The satellite player initially renders a placeholder and then
            # replaces its controls. Wait for playback before interacting.
            return
        if self._fullscreen_probe.state() != QProcess.ProcessState.NotRunning:
            return
        try:
            geometry = self._window.get_geometry()
        except error.BadWindow:
            return
        self._fullscreen_request = self._request
        args = [
            "-m", "minttv.player.cctv_fullscreen", str(self._process.processId()),
            str(geometry.width), str(geometry.height)
        ]
        if verify_only:
            args.append("--verify")
        elif self._standby_sink or self.embedded:
            args.append("--activate")
        if self._channel is not None:
            args.append(f"--channel={self._channel}")
        if page and page.provider == "yangshipin":
            args.append("--yangshipin")
        if page and self._virtual_display and not verify_only:
            # Show hover-only controls on the private display.
            x = geometry.width // 3
            x += int(self._root.query_pointer().root_x == x)
            y = geometry.height // 2
            xtest.fake_input(self._display, X.MotionNotify, x=x, y=y)
            self._display.flush()
        self._fullscreen_probe.start("/usr/bin/python3", args)

    def _stop_fullscreen_probe(self):
        self._fullscreen_request = None
        if self._fullscreen_probe.state() != QProcess.ProcessState.NotRunning:
            self._fullscreen_probe.kill()

    def _fullscreen_control_found(self, exit_code, _exit_status):
        request, self._fullscreen_request = self._fullscreen_request, None
        result = bytes(self._fullscreen_probe.readAllStandardOutput()).split()
        if request is None or request != self._request:
            return
        if not exit_code and result == [b"unavailable"]:
            _LOG.warning("CCTV website does not offer the current programme on channel %s", self._channel)
            self.stop()
            self.programme_unavailable.emit(request)
            return
        _LOG.debug("Fullscreen probe channel=%s status=%s result=%s",
                   self._channel, exit_code, "expanded" if result == [b"fullscreen"] else "button" if result else "waiting")
        if exit_code or not result:
            if not self._fullscreen_confirmed:
                QTimer.singleShot(350, lambda: self._retry_fullscreen(request))
            return
        if result == [b"fullscreen"]:
            self._fullscreen_confirmed = True
            self._audio.confirm_video()
            self._reveal_if_playing()
            return
        if len(result) != 2:
            return
        try:
            x, y = map(int, result)
        except ValueError:
            return
        self._click_fullscreen(request, x, y)
        QTimer.singleShot(180, lambda: self._verify_fullscreen(request))

    def _verify_fullscreen(self, request):
        if request == self._request:
            self.fullscreen_video(verify_only=True)

    def _retry_fullscreen(self, request):
        if request == self._request and not self._fullscreen_confirmed:
            self.fullscreen_video()

    def _on_audio_playing(self):
        self.audio_active.emit()
        first = not self._audio_playing
        self._audio_playing = True
        if first and not self._fullscreen_confirmed and (self._virtual_display or self._page):
            self.fullscreen_video()
        self._reveal_if_playing()

    def _on_audio_inactive(self):
        if self._audio_playing:
            self._audio_playing = False
            self.audio_inactive.emit()
            if self._revealed and self._page is None:
                # A time-slot notice may replace a previously playing video.
                # Ignore short gaps when Firefox changes its audio track.
                request = self._request
                QTimer.singleShot(900, self, lambda: self._check_programme(request))

    def _check_programme(self, request):
        if request is not None and request == self._request and not self._audio_playing:
            self.fullscreen_video(verify_only=True)

    def _reveal_if_playing(self):
        if (
            self._request is not None and self._fullscreen_confirmed
            and self._audio_playing and not self._revealed
        ):
            self._revealed = True
            self._timeout.stop()
            if self.embedded and not self._host.window().isFullScreen():
                # On page fullscreen Firefox can use the monitor dimensions
                # even when its native child is smaller. Trigger a real size
                # change within the clipped host, then let GTK process it
                # before restoring the exact bounds (it coalesces resizes).
                width, height = self._video_size()
                self._window.configure(width=width + 1, height=height,
                                       onerror=error.CatchError(error.BadWindow))
                QTimer.singleShot(100, self, self.reposition)
            self._route_mouse_to_host(True)
            self._audio.gate(not self._presented)
            self.cover_changed.emit(False)
            self.ready.emit(self._request)

    def set_volume(self, volume, muted):
        self._audio.set_volume(volume, muted)

    def present(self, visible):
        self._presented = visible
        if not visible:
            self._volume_keys.stop()
        if self._standby_sink is not None:
            output = os.environ.get("PULSE_SINK") or "@DEFAULT_SINK@"
            self._audio.set_output(output if visible else self._standby_sink,
                                   gated=not (visible and self._revealed))

    @property
    def is_open(self):
        return self._pending is not None or self._process.state() != QProcess.ProcessState.NotRunning

    def transition_in_foreground(self, main_window):
        if self._released:
            return False
        active = self._root.get_full_property(self._active_window, X.AnyPropertyType)
        if active is None or not len(active.value) or active.value[0] == 0:
            return True
        wid = int(active.value[0])
        if (wid == main_window or (self._window is not None and wid == self._window.id)
                or (self.embedded and wid == int(self._host.window().winId()))):
            return True
        try:
            candidate = self._display.create_resource_object("window", wid)
            pid = candidate.get_full_property(self._pid_atom, X.AnyPropertyType)
            return bool(pid is not None and len(pid.value) and pid.value[0] == self._process.processId())
        except error.BadWindow:
            return True

    def _owns_focus(self, window):
        active = self._root.get_full_property(self._active_window, X.AnyPropertyType)
        if active is None or not len(active.value):
            return False
        focused = int(active.value[0])
        return focused == window.id or (
            self.embedded and focused == int(self._host.window().winId())
        )

    def _click_fullscreen(self, request, x, y):
        window = self._window
        if window is None or request != self._request:
            return
        if not self._owns_focus(window):
            return
        try:
            geometry = window.get_geometry()
            origin = self._root.translate_coords(window, 0, 0)
        except error.BadWindow:
            return
        if not (origin.x <= x < origin.x + geometry.width
                and origin.y <= y < origin.y + geometry.height):
            return
        pointer = self._root.query_pointer()
        if pointer.mask & (X.Button1Mask | X.Button2Mask | X.Button3Mask):
            return
        xtest.fake_input(self._display, X.MotionNotify, x=x, y=y)
        self._display.flush()
        QTimer.singleShot(90, lambda: self._press_fullscreen(request, window, x, y, pointer))

    def _press_fullscreen(self, request, window, x, y, original):
        if request != self._request or self._window != window:
            return
        if not self._owns_focus(window):
            return
        pointer = self._root.query_pointer()
        if abs(pointer.root_x - x) > 4 or abs(pointer.root_y - y) > 4:
            return
        xtest.fake_input(self._display, X.ButtonPress, 1)
        xtest.fake_input(self._display, X.ButtonRelease, 1)
        self._display.flush()
        QTimer.singleShot(120, lambda: self._restore_pointer(request, x, y, original))

    def _restore_pointer(self, request, x, y, original):
        if request != self._request or self._released:
            return
        pointer = self._root.query_pointer()
        if (pointer.root_x, pointer.root_y) == (x, y):
            xtest.fake_input(self._display, X.MotionNotify, x=original.root_x, y=original.root_y)
            self._display.flush()

    def _find_window(self):
        windows = self._root.get_full_property(self._client_list, X.AnyPropertyType)
        if windows is None:
            return None
        for wid in windows.value:
            window = self._display.create_resource_object("window", int(wid))
            try:
                pid = window.get_full_property(self._pid_atom, X.AnyPropertyType)
                if pid is not None and pid.value[0] == self._process.processId():
                    if window.get_attributes().map_state == X.IsViewable:
                        return window
            except error.BadWindow:
                continue
        return None

    def _video_size(self):
        scale = self._host.devicePixelRatioF()
        return max(1, round(self._host.width() * scale)), max(1, round(self._host.height() * scale))

    def reposition(self):
        if self.embedded and self._window is not None:
            width, height = self._video_size()
            self._window.configure(x=0, y=0, width=width, height=height,
                                   stack_mode=X.Above, onerror=error.CatchError(error.BadWindow))
            self._display.flush()

    def _route_mouse_to_host(self, playing):
        # When controls are no longer needed, let Qt own the pointer, even
        # over Firefox. A subsequent station may need its play button again.
        if self.embedded and self._window is not None and self._display.has_extension("SHAPE"):
            if playing:
                self._window.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
            else:
                self._window.shape_mask(shape.SO.Set, shape.SK.Input, 0, 0, X.NONE)
            self._display.flush()

    def _attach_player(self, window):
        # The single-browser fallback runs on the desktop X server. Attach
        # only the verified Firefox process, before requesting video fullscreen.
        pane = self._display.create_resource_object("window", int(self._host.winId()))
        failure = error.CatchError(error.BadWindow, error.BadMatch)
        window.change_attributes(override_redirect=True, event_mask=X.StructureNotifyMask, onerror=failure)
        if self._display.has_extension("SHAPE"):
            window.shape_select_input(True)
        window.reparent(pane, 0, 0, onerror=failure)
        window.map(onerror=failure)
        self.reposition()
        self._display.sync()
        if failure.get_error() is not None:
            self._timed_out()
            return
        # Let the WM finish transferring activation from the kiosk to MintTV.
        QTimer.singleShot(130, self, lambda: self._start_embedded_video(window))

    def _start_embedded_video(self, window):
        if self._window is not window or self._released:
            return
        if self._host.isVisible() and not self._host.window().isMinimized() and self._owns_focus(window):
            window.set_input_focus(X.RevertToParent, X.CurrentTime,
                                   onerror=error.CatchError(error.BadWindow, error.BadMatch))
            self._display.flush()
        self.fullscreen_video()

    def _poll(self):
        if self._released:
            return
        if self._window is None:
            window = self._find_window()
            if window is None:
                return
            grab_error = error.CatchError(error.BadAccess, error.BadWindow)
            for code, modifiers in self._keys:
                window.grab_key(code, modifiers, False, X.GrabModeAsync, X.GrabModeAsync,
                                onerror=grab_error)
            self._display.sync()
            if grab_error.get_error() is not None:
                self._timed_out()
                return
            self._window = window
            self._timeout.start(self._load_timeout_ms)
            self._audio.start(self._process.processId(), self._channel)
            if self.embedded:
                self._attach_player(window)
            else:
                self.fullscreen_video()
        # In the single-browser fallback, X11 delivers the grabbed keys
        # here instead of to the Qt window. Use the same hold cadence.
        if self._volume_keys.key is not None and not self.transition_in_foreground(0):
            self._volume_keys.stop()
        release = None
        while self._window is not None and self._display.pending_events():
            event = self._display.next_event()
            if (event.type > X.LASTEvent and self.embedded
                    and event.type == getattr(self._display.extension_event, "ShapeNotify", None)
                    and event.affected_window == self._window and event.shape_kind == shape.SK.Input):
                # Firefox can restore its input region when GTK resizes it.
                if self._revealed and (not event.shaped or event.extents_width):
                    self._route_mouse_to_host(True)
                continue
            if event.type == X.ConfigureNotify and event.window == self._window and self.embedded:
                # Firefox may try to restore its original monitor size.
                width, height = self._video_size()
                if (event.width not in (width, width + 1) or event.height != height
                        or event.x or event.y):
                    self.reposition()
                continue
            if event.type not in (X.KeyPress, X.KeyRelease) or event.window != self._window:
                continue
            action = self._keys.get((event.detail, event.state & 0xff))
            if release is not None:
                # X autorepeat is a release and press with the same timestamp.
                # Filter it even after mute or focus loss canceled a hold.
                if (event.type == X.KeyPress and event.detail == release.detail
                        and event.time == release.time):
                    release = None
                    continue
                self._volume_keys.release(release.detail)
                release = None
            if event.type == X.KeyRelease:
                if event.detail == self._volume_keys.key or (
                    action and action.type in (ActionType.VOLUME_UP, ActionType.VOLUME_DOWN,
                                               ActionType.ESCAPE)
                ):
                    release = event
                continue
            if action is not None and not self._volume_keys.press(event.detail, action):
                self.action.emit(action)
        if release is not None:
            self._volume_keys.release(release.detail)
