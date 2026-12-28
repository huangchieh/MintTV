"""Windows-specific logic exercised offscreen, without a browser or audio device."""

import ctypes as ct
import json
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from minttv import application, controller
from minttv.channels.manager import ChannelManager
from minttv.channels.regional_pages import CCTV_PLAYERS, REGIONAL_PAGES
from minttv.core import settings
from minttv.core.preload import SystemMonitor
from minttv.input.actions import Action, ActionType
from minttv.player import webview2
from minttv.player.qt_video import FrameBuffer, VideoSurface
from minttv.player.rolling_player import RollingPlayer
from minttv.ui import main_window, windows_cursor
from minttv.ui.windows_cursor import HTCLIENT, IDC_ARROW, WM_SETCURSOR, WindowsCursor
from tests.helpers import FakeClock, FakePlayer, build_controller, channel, quiet_logger


CCTV1 = "https://tv.cctv.com/live/cctv1/"
CCTV2 = "https://tv.cctv.com/live/cctv2/"
SICHUAN = REGIONAL_PAGES[20].url
CHENGDU = REGIONAL_PAGES[33].url


class CursorAPI:
    """One active player, a child renderer, an owned overlay and a second app."""

    main, video, overlay, other = (2**33 + n for n in range(4))
    foreground = main
    under_pointer = video
    location_known = True

    def __init__(self):
        self.calls = []

    def GetForegroundWindow(self):
        return self.foreground

    def GetCursorPos(self, point):
        return self.location_known

    def WindowFromPoint(self, point):
        return self.under_pointer

    def IsChild(self, parent, child):
        return parent == self.main and child == self.video

    def LoadCursorW(self, instance, resource):
        assert instance is None and resource == IDC_ARROW
        return 2**34

    def SetCursor(self, shape):
        self.calls.append(shape)


@pytest.fixture
def windows_tv(monkeypatch, qt_app):
    for module in (settings, controller, application):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(main_window, "QGuiApplication",
                        SimpleNamespace(platformName=lambda: "windows", primaryScreen=qt_app.primaryScreen))
    monkeypatch.setattr(windows_cursor, "WindowsCursor", lambda owner: WindowsCursor(owner, api=CursorAPI()))


def test_windows_legacy_keymap_is_applied_in_memory_only(windows_tv, tmp_path):
    store = settings.ConfigStore(tmp_path)
    original = dict(settings.DEFAULT_KEYBINDINGS, Escape="back", Esc="mute", F="fullscreen",
                    F11="fullscreen", K="show_info")
    store.keybindings_path.write_text(json.dumps(original), encoding="utf-8")
    loaded = store.load_keybindings()
    assert loaded["Escape"] == "escape" and loaded["Ctrl+Q"] == "quit"
    assert "Esc" not in loaded and "fullscreen" not in loaded.values()
    assert loaded["K"] == "show_info" and loaded["Backspace"] == "last_channel"
    assert store.keybindings_path.read_text(encoding="utf-8") == json.dumps(original)
    assert store.load_keybindings() == loaded
    assert "--windowed" not in application._build_parser().format_help()


def test_windows_two_escapes_work_even_before_player_initialization(windows_tv, tmp_path):
    bindings = settings.ConfigStore(tmp_path).load_keybindings()
    window = main_window.MainWindow(settings.Settings(fullscreen=False), bindings)
    window.show_initial()
    assert window.isFullScreen()
    QTest.keyClick(window, Qt.Key.Key_Escape)
    assert window.isVisible() and not window.isFullScreen() and not window.isMaximized()
    assert not window._windows_cursor.timer.isActive()
    QTest.keyClick(window, Qt.Key.Key_Escape)
    assert not window.isVisible() and not window.overlay.isVisible()


@pytest.mark.parametrize("busy", [False, True])
def test_windows_late_maximized_size_does_not_replace_restored_bounds(windows_tv, qt_app, monkeypatch, busy):
    now = 1.0
    monkeypatch.setattr(main_window, "monotonic", lambda: now)
    window = main_window.MainWindow(settings.Settings(), settings.DEFAULT_KEYBINDINGS)
    try:
        window.show_initial()
        QTest.keyClick(window, Qt.Key.Key_Escape)
        window.setGeometry(45, 66, 390, 220)
        QTest.qWait(80)
        bounds = window.geometry()
        window.showMaximized()
        QTest.qWait(80)
        assert window.isFullScreen()
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert window.geometry() == bounds
        # Reproduce a late work-area-sized resize with the maximize flag cleared.
        QTest.qWait(40)
        now += .13
        window.setGeometry(window.screen().availableGeometry())
        if busy:
            # The resize arrived during restore, but painting delayed the timer.
            now += .19
        QTest.qWait(110)
        assert not window.isMaximized() and not window.isFullScreen()
        window.activateWindow()
        QTest.qWait(30)  # Activation queues the overlay update for the next turn.
        assert window.geometry() == bounds and window.overlay.geometry() == bounds
        now += 1
        window.setGeometry(56, 81, 400, 240)
        QTest.qWait(80)
        assert window._windowed_geometry == window.geometry() != bounds
    finally:
        window.close()


def test_windows_volume_keys_repeat_slowly_and_stop_on_close(windows_tv, tmp_path):
    tv, player, _, store, _ = build_controller(tmp_path, [channel(1)])
    window = main_window.MainWindow(tv.settings, store.load_keybindings())
    window.attach_controller(tv)
    window.show_initial()
    tv.start()
    player.start_playing()
    try:
        QTest.keyClick(window, Qt.Key.Key_Left)
        QTest.keyPress(window, Qt.Key.Key_Right)
        assert player.volumes == [50, 49, 50]
        timer = window._volume_keys._timer
        assert timer.interval() == 500
        timer.timeout.emit()
        assert timer.interval() == 250
        QTest.keyClick(window, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        assert not timer.isActive() and store.load_settings().volume == 51
    finally:
        window.close()


def test_windows_minimize_and_restore_keeps_fullscreen(windows_tv, qt_app, tmp_path):
    window = main_window.MainWindow(settings.Settings(), settings.ConfigStore(tmp_path).load_keybindings())
    try:
        window.show_initial()
        qt_app.processEvents()
        window.showMinimized()
        qt_app.processEvents()
        assert window.isMinimized() and not window._windows_cursor.timer.isActive()
        window.showNormal()
        window.activateWindow()
        qt_app.processEvents()
        qt_app.processEvents()
        assert window.isFullScreen()
    finally:
        window.close()


@pytest.mark.parametrize("state", ["loading", "playing", "menu", "digits", "close-button", "ctrl-q"])
def test_windows_escape_restores_then_closes_and_releases_player(windows_tv, tmp_path, state):
    tv, player, clock, store, events = build_controller(
        tmp_path, [channel(1), channel(13)], background_saves=True,
    )
    window = main_window.MainWindow(tv.settings, store.load_keybindings(), quiet_logger())
    window.attach_controller(tv)
    window.show_initial()
    tv.start()
    try:
        if state != "loading":
            player.start_playing()
        QTest.keyClick(window, Qt.Key.Key_F)
        tv.handle_action(Action(ActionType.BACK))
        assert window.isFullScreen()
        QTest.keyClick(window, Qt.Key.Key_Right)
        if state == "menu":
            QTest.keyClick(window, Qt.Key.Key_Return)
            assert tv.menu_open
        elif state == "digits":
            QTest.keyClick(window, Qt.Key.Key_1)
            QTest.keyClick(window, Qt.Key.Key_3)
            assert tv.numeric_digits == "13"
        if state in ("digits", "menu"):
            QTest.keyClick(window, Qt.Key.Key_Escape)
            assert not tv.menu_open and not tv.numeric_digits and window.isFullScreen()
        QTest.keyClick(window, Qt.Key.Key_Escape)
        QTest.qWait(60)
        assert not window.isFullScreen() and window.isVisible() and not player.released
        assert events.quit == 0 and not window._windows_cursor.timer.isActive()
        assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
        if state == "close-button":
            window.close()
        elif state == "ctrl-q":
            QTest.keyClick(window, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        else:
            QTest.keyClick(window, Qt.Key.Key_Escape)
        assert events.quit == int(state == "ctrl-q")
        assert not window.isVisible() and not window.overlay.isVisible()
        assert player.released and not window._windows_cursor.timer.isActive()
        assert clock.pending() == 0
        saved = store.load_settings()
        assert saved.fullscreen and saved.volume == 51 and saved.last_channel == 1
    finally:
        window.close()


@pytest.fixture
def win_cursor(qt_app):
    owner = QWidget()
    api = CursorAPI()
    guard = WindowsCursor(owner, api=api)
    guard.start(api.main, api.overlay)
    yield guard, api
    guard.stop()
    owner.close()


def test_stationary_cursor_hidden_again_after_a_native_reset_and_restored_once(win_cursor):
    guard, api = win_cursor
    assert api.calls == [None] and guard.timer.isActive()
    api.SetCursor(123)
    guard.refresh()
    assert api.calls == [None, 123, None]
    api.under_pointer = api.overlay
    guard.refresh()
    assert api.calls[-1] is None
    guard.start(api.main, api.overlay)
    guard.stop()
    guard.stop()
    guard.refresh()
    assert not guard.timer.isActive()
    assert api.calls[-1] == 2**34 and api.calls.count(2**34) == 1


@pytest.mark.parametrize("reason", ["other-monitor", "lost-focus", "position-unavailable"])
def test_fullscreen_does_not_change_the_pointer_outside_the_player(win_cursor, reason):
    guard, api = win_cursor
    api.calls.clear()
    if reason == "other-monitor":
        api.under_pointer = api.other
    elif reason == "lost-focus":
        api.foreground = api.other
    else:
        api.location_known = False
    guard.refresh()
    guard.stop()
    assert not api.calls


def test_native_cursor_filter_only_handles_client_motion_inside_minttv(win_cursor):
    from ctypes.wintypes import MSG

    guard, api = win_cursor
    api.calls.clear()
    msg = MSG()
    msg.message = WM_SETCURSOR
    msg.wParam = api.video
    msg.lParam = HTCLIENT | (0x0200 << 16)

    def dispatch(kind=b"windows_generic_MSG"):
        return guard.nativeEventFilter(kind, ct.addressof(msg))

    assert dispatch(b"windows_dispatcher_MSG") == (False, 0)
    assert dispatch() == (True, 1)
    msg.wParam = api.other
    assert dispatch() == (False, 0)
    msg.wParam = api.main
    msg.lParam = 2  # HTCAPTION
    assert dispatch() == (False, 0)
    msg.lParam = HTCLIENT
    msg.message = 0x100  # WM_KEYDOWN
    assert dispatch() == (False, 0)
    msg.message = WM_SETCURSOR
    api.foreground = api.other
    assert dispatch() == (False, 0)
    assert api.calls == [None]
    guard.stop()
    assert dispatch() == (False, 0)


def test_windows_locations_keep_all_personal_files_outside_programs(monkeypatch, tmp_path):
    env = {"APPDATA": str(tmp_path / "中文 Roaming"), "LOCALAPPDATA": str(tmp_path / "Local"),
           "XDG_CONFIG_HOME": "wrong", "XDG_STATE_HOME": "wrong"}
    monkeypatch.setattr(settings, "sys", SimpleNamespace(platform="win32"))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    store = settings.ConfigStore()
    store.initialize()
    assert store.user_dir == tmp_path / "中文 Roaming/MintTV"
    assert store.state_dir == tmp_path / "Local/MintTV"
    original = store.channels_path.read_bytes()
    store.initialize()
    assert store.channels_path.read_bytes() == original
    alternative = settings.ConfigStore(user_config_dir=tmp_path / "other")
    assert alternative.state_dir == tmp_path / "other-state"


def test_windows_load_sampling_counts_idle_only_once(monkeypatch):
    class System:
        samples = iter(((20, 60, 40), (80, 130, 70), None))

        def GetSystemTimes(self, *time_fields):
            data = next(self.samples)
            if not data:
                return False
            for ptr, value in zip(time_fields, data):
                ptr._obj.value = value
            return True

        def GlobalMemoryStatusEx(self, ptr):
            m = ptr._obj
            assert m.length == ct.sizeof(m) == 64
            m.total, m.available = 16 << 30, 5 << 30
            return True

    monkeypatch.setattr(ct, "windll", SimpleNamespace(kernel32=System()), raising=False)
    monitor = SystemMonitor()
    monitor._windows = True
    assert monitor.sample().cpu_percent is None
    sample = monitor.sample()
    assert sample.cpu_percent == pytest.approx(40)
    assert sample.available_kib == 5 << 20 and sample.memory_percent == 31.25
    assert sample.spare
    assert not monitor.sample().spare


def test_qt_rgb_surface_alignment_padding_and_channel_order():
    class Param(ct.Structure):
        _fields_ = [("type_id", ct.c_int), ("data", ct.c_void_p)]

    buf = FrameBuffer(SimpleNamespace(MpvRenderParam=Param), 103, 59)
    params = {p.type_id: p.data for p in buf.params}
    assert set(params) == {0, 12, 17, 18, 19, 20} and not params[0]
    stride = ct.c_size_t.from_address(params[19]).value
    assert buf.image.bytesPerLine() == stride and stride % 64 == 0 and stride >= 4 * 103
    assert params[20] % 64 == 0 and ct.string_at(params[18]) == b"bgr0"
    # mpv writes into a padded, shared surface, with no second image allocation.
    ct.memmove(params[20] + stride * 58 + 4 * 102, b"\x07\x12\x33\xff", 4)
    assert buf.image.pixelColor(102, 58).name() == "#331207"
    ct.memmove(params[20], b"\x07\x12\x33\x00", 4)
    copy = buf.opaque_copy()
    ct.memset(params[20], 0, 4)
    assert bytes(copy.constBits()[:4]) == b"\x07\x12\x33\xff"
    assert copy.pixelColor(102, 58).name() == "#331207"


@pytest.mark.parametrize("bad", [
    "http://tv.cctv.com/live/cctv1/", "https://tv.cctv.com.example.com/live/cctv1/",
    "https://tv.cctv.com/live/cctv1/?a=1", "https://tv.cctv.com/live/cctv18/",
    "https://user@tv.cctv.com/live/cctv1/", "file:///tmp/live/cctv1/",
    SICHUAN + "&pid=0", CHENGDU.replace("563", "000"),
])
def test_webview_only_navigates_to_catalogued_pages(bad):
    with pytest.raises(ValueError):
        webview2.station_for(bad)


def test_webview_station_routing():
    assert webview2.station_for(CCTV1)["number"] == 1
    assert webview2.station_for(CCTV2 + "m/index.shtml")["number"] == 2
    for number, page in CCTV_PLAYERS.items():
        assert webview2.station_for(page.url) == dict(
            number=number, provider="yangshipin", url=page.url, entry=page.url, name=page.choice)
        assert webview2.station_for(f"https://tv.cctv.com/live/cctv{number}/")["provider"] == "cctv"
        with pytest.raises(ValueError):
            webview2.station_for(page.url + "&pid=0")
    for number, slug in ((9, "jilu"), (14, "child")):
        url = f"https://tv.cctv.com/live/cctv{slug}/"
        for route in (url, f"https://tv.cctv.com/live/cctv{number}/"):
            assert webview2.station_for(route) == dict(number=number, provider="cctv", url=url, entry=url)
    for number, page in REGIONAL_PAGES.items():
        station = webview2.station_for(page.url)
        assert station["number"] == number
        assert station["name"] == page.choice
        assert station["entry"] == page.entry_url
    assert webview2.station_for(CHENGDU)["entry"] != CHENGDU


class Native:
    """Model WebView2's per-controller mute switch, initially closed."""

    def __init__(self):
        self.urls, self.muted, self.data, self.scripts = [], {}, {}, {}
        self.paused = []
        self.no_create = self.no_mute = False

    def create(self, view, profile, url):
        assert view.isHidden()
        if self.no_create:
            return None
        self.urls.append(url)
        handle = len(self.urls)
        self.muted[handle] = True
        return handle

    def close(self, handle):
        del self.muted[handle]

    def resize(self, handle):
        assert handle in self.muted

    def mute(self, handle, muted):
        if self.no_mute:
            return False
        self.muted[handle] = muted
        assert list(self.muted.values()).count(False) <= 1
        return True

    def poll(self, handle, script):
        self.scripts[handle] = script
        return self.data.get(handle)

    def pause_picture(self, handle):
        assert self.muted[handle]
        self.paused.append(handle)

    def present(self, handle, request):
        self.data[handle]["presented"] = request

    def sample(self, handle, n, *, audio=True):
        self.data[handle] = dict(time=n * .04, frames=n, drops=0, audio=audio)


@pytest.fixture
def browser(monkeypatch, tmp_path):
    now = [1.]
    monkeypatch.setattr(webview2, "monotonic", lambda: now[0])
    host = QWidget()
    native = Native()
    pool = webview2.WindowsBrowser(host, tmp_path, native=native)

    def step(seconds=.12):
        now[0] += seconds
        pool._update()

    yield pool, native, step
    pool.release()
    host.close()
    assert not native.muted


def test_windows_cctv_rejects_unavailable_programme_even_with_advancing_counters(browser):
    pool, native, step = browser
    ready, failed, blocked = [], [], []
    pool.ready.connect(ready.append)
    pool.failed.connect(failed.append)
    pool.programme_unavailable.connect(blocked.append)
    pool.prepare(CCTV1, (CCTV1,))
    pool.open(CCTV1, 31)
    native.sample(1, 1)
    step()
    native.sample(1, 2)
    native.data[1]["unavailable"] = True
    step()
    assert blocked == [31] and not failed and not ready and not native.muted


def test_windows_escape_and_maximize_keep_official_playback_and_standby(windows_tv, browser, tmp_path):
    pool, native, step = browser
    channels = [channel(i, name=f"CCTV-{i}", sources=[]) for i in (1, 2)]
    manager = ChannelManager(channels, official_pages={1: CCTV1, 2: CCTV2})
    store = settings.ConfigStore(tmp_path / "cfg")
    tv = controller.AppController(manager, store, settings.Settings(), FakePlayer(),
                                  clock=FakeClock(), browser=pool)
    window = main_window.MainWindow(tv.settings, store.load_keybindings(), quiet_logger())
    window.attach_controller(tv)
    window.attach_official_browser(pool)
    window.show_initial()
    try:
        tv.start()
        native.sample(1, 1)
        step(.2)
        native.sample(1, 2)
        step()
        native.present(1, pool.request)
        step(.05)
        assert tv.state == controller.STATE_WEB
        assert native.muted == {1: False, 2: True}
        active, slots, request = pool.active, dict(pool.slots), pool.request
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert window.isVisible() and not window.isFullScreen() and not pool.cursor_hidden
        assert pool.active is active and pool.slots == slots and pool.request == request
        assert native.muted == {1: False, 2: True}
        window.showMaximized()
        QTest.qWait(60)
        assert window.isFullScreen() and pool.active is active and pool.request == request
        assert pool.slots == slots and native.muted == {1: False, 2: True}
        QTest.keyClick(window, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        assert not window.isVisible() and not native.muted and not pool.timer.isActive()
        assert not window._overlay_tracking.isActive()
    finally:
        window.close()


def test_official_switch_only_unmutes_the_selected_moving_picture(browser):
    pool, api, step = browser
    ready, loaded = [], []
    pool.ready.connect(ready.append)
    pool.standby_loaded.connect(loaded.append)
    pool.prepare(CCTV1, (CCTV1, CCTV2))
    pool.set_volume(43, False)
    pool.open(CCTV1, 10)
    api.sample(1, 1)
    step(.2)
    assert api.urls == [CCTV1] and api.muted[1]
    assert "__STATION__" not in api.scripts[1] and "0.43" in api.scripts[1]
    api.sample(1, 2, audio=False)
    step()
    assert api.muted[1] and not pool.can_promote(CCTV1)
    api.sample(1, 3)
    step()
    assert api.muted[1] and not ready
    api.present(1, 10)
    step(.05)
    assert ready == [10] and api.urls == [CCTV1, CCTV2] and not api.muted[1]
    api.sample(2, 1)
    step()
    api.sample(2, 2)
    step()
    assert len(loaded) == 1 and pool.can_promote(CCTV2)
    assert api.muted == {1: False, 2: True}
    pool.prepare(CCTV2, (CCTV2, CCTV1))
    assert all(api.muted.values())
    pool.open(CCTV2, 11)
    assert all(api.muted.values())
    api.present(2, 11)
    step(.05)
    assert ready == [10, 11] and len(api.urls) == 2 and not api.muted[2]
    pool.set_volume(50, True)
    assert all(api.muted.values())
    pool.prepare(None, (CCTV2,))
    assert api.muted == {2: True} and not pool.is_open
    pool.prepare(None, ())
    assert not api.muted and not pool.timer.isActive()


def test_webview_cursor_follows_fullscreen_without_reloading_or_changing_audio(browser):
    pool, api, step = browser
    pool.set_cursor_hidden(True)
    pool.prepare(CCTV1, (CCTV1,))
    pool.open(CCTV1, 10)
    api.sample(1, 2)
    step()
    api.sample(1, 4)
    step()
    api.present(1, 10)
    step(.05)
    assert 'const cursor = "none";' in api.scripts[1] and not api.muted[1]
    pool.set_cursor_hidden(False)
    step(.05)
    assert 'const cursor = "default";' in api.scripts[1]
    pool.set_cursor_hidden(True)
    step(.05)
    assert 'const cursor = "none";' in api.scripts[1]
    assert api.urls == [CCTV1] and pool.request == 10 and not api.muted[1]


def test_failed_creation_releases_startup_cover_and_allows_retry(browser):
    pool, api, step = browser
    covered, failed = [], []
    pool.cover_changed.connect(covered.append)
    pool.failed.connect(failed.append)
    api.no_create = True
    pool.prepare(CCTV1, (CCTV1,))
    pool.open(CCTV1, 12)
    assert not pool.is_open and failed == [12] and covered == [True, False]
    api.no_create = False
    pool.open(CCTV1, 13)
    assert pool.is_open
    step(51)
    assert failed == [12, 13] and not api.muted and not pool.is_open


def test_stale_samples_are_never_promoted_and_buffering_recovers(browser):
    pool, api, step = browser
    updates = []
    pool.buffering_changed.connect(lambda *args: updates.append(args))
    pool.prepare(SICHUAN, (SICHUAN,))
    pool.open(SICHUAN, 44)
    api.data[1] = dict(time=float("nan"), frames=20, drops=1, audio=True)
    step()
    api.sample(1, 4)
    step()
    step()
    assert not pool.can_promote(SICHUAN)
    api.sample(1, 6)
    step()
    api.present(1, 44)
    step(.05)
    assert pool.can_promote(SICHUAN)
    step(3)
    assert updates == [(44, True)] and not pool.can_promote(SICHUAN)
    api.sample(1, 50)
    step(.5)
    assert updates == [(44, True), (44, False)]


def test_a_failed_mute_destroys_the_old_controller_before_next_channel(browser):
    pool, api, step = browser
    pool.prepare(CCTV1, (CCTV1,))
    pool.open(CCTV1, 4)
    api.sample(1, 1)
    step()
    api.sample(1, 2)
    step()
    api.present(1, 4)
    step(.05)
    assert not api.muted[1]
    api.no_mute = True
    pool.prepare(None, (CCTV1,))
    assert not api.muted and not pool.prepared(CCTV1)


def test_no_fixed_cctv_slots_and_no_unselected_page_becomes_visible(browser):
    pool, api, step = browser
    pool.prepare(None, (CHENGDU, SICHUAN))
    step(.3)
    step(.3)
    assert api.urls == [REGIONAL_PAGES[33].entry_url, SICHUAN]
    assert all(slot.view.isHidden() for slot in pool.slots.values())
    assert all(api.muted.values())
    pool.prepare(None, ())
    assert not api.muted


def test_windows_holds_the_visible_page_through_cold_and_superseded_tunes(browser):
    pool, api, step = browser
    ready = []
    pool.ready.connect(ready.append)
    pool.open(CCTV1, 41)
    api.sample(1, 1)
    step()
    api.sample(1, 2)
    step()
    api.present(1, 41)
    step(.05)
    first = pool.active
    assert pool.hold_picture() and api.paused == [1]
    pool.prepare(CCTV2, (CCTV2,))
    pool.open(CCTV2, 42)
    assert first is pool.held and not first.view.isHidden()
    assert first.url not in pool.slots and all(api.muted.values())
    api.sample(2, 10)
    step()
    api.sample(2, 16)
    step()
    api.present(2, 41)
    step(.4)
    assert ready == [41] and all(api.muted.values())
    assert '"presentation": 42' in api.scripts[2]
    pool.set_volume(55, False)
    assert all(api.muted.values())
    assert pool.hold_picture() and api.paused == [1]
    pool.prepare(SICHUAN, (SICHUAN, CCTV2))
    pool.open(SICHUAN, 43)
    api.present(2, 42)
    api.sample(3, 10)
    step()
    api.sample(3, 11)
    step()
    assert not first.view.isHidden() and pool.slots[CCTV2].view.isHidden()
    assert ready == [41] and all(api.muted.values())
    api.present(3, 43)
    step(.02)
    pool.release_picture()
    assert ready == [41, 43] and first.handle is None and pool.held is None
    assert api.muted == {2: True, 3: False}


def test_windows_cancel_to_paused_webview_requires_new_frame(browser):
    pool, api, step = browser
    pool.open(CCTV1, 11)
    api.sample(1, 1)
    step()
    api.sample(1, 2)
    step()
    api.present(1, 11)
    step(.04)
    assert pool.hold_picture()
    pool.prepare(CCTV2, (CCTV1, CCTV2))
    pool.open(CCTV2, 12)
    api.scripts.clear()
    step(.5)
    assert 1 not in api.scripts and pool.held is pool.slots[CCTV1]
    pool.prepare(CCTV1, (CCTV1, CCTV2))
    pool.open(CCTV1, 13)
    step(.1)
    assert not pool.notified and all(api.muted.values())
    api.sample(1, 5)
    api.present(1, 13)
    step(.03)
    pool.release_picture()
    assert pool.notified and pool.held is None
    assert not pool.active.view.isHidden() and api.muted == {1: False, 2: True}


def test_windows_unconfirmed_web_frame_times_out_without_unmuting(browser):
    pool, api, step = browser
    failed = []
    pool.failed.connect(failed.append)
    pool.open(CCTV1, 31)
    api.sample(1, 1)
    step()
    api.sample(1, 2)
    step()
    api.sample(1, 20)
    step(.8)
    assert api.muted[1] and not pool.notified
    step(8)
    assert failed == [31] and not api.muted and not pool.is_open


class SoftwareDecoder(FakePlayer):
    """Small BGRX renderer exercising the same Qt paths as the Windows DLL."""

    class MpvRenderParam(ct.Structure):
        _fields_ = [("type_id", ct.c_int), ("data", ct.c_void_p)]

    def __init__(self, wid):
        super().__init__()
        self.colour = 0
        self.updated = False
        self.skipped = 0
        self.backend = self
        self.video_surface = VideoSurface(self, self)

    def MpvRenderContext(self, player, kind):
        assert kind == "sw"
        return SimpleNamespace(handle=1, update=lambda: self.updated, render=self.skip, free=lambda: None)

    def skip(self, *, skip_rendering, block_for_target_time):
        assert skip_rendering and not block_for_target_time
        self.skipped += 1

    def mpv_render_context_render(self, handle, params):
        values = {p.type_id: p.data for p in params}
        width, height = (ct.c_int * 2).from_address(values[17])
        stride = ct.c_size_t.from_address(values[19]).value
        row = self.colour.to_bytes(4, "little") * width
        for y in range(height):
            ct.memmove(values[20] + y * stride, row, len(row))

    def release(self):
        self.video_surface.release()
        super().release()


def test_windows_display_keeps_last_picture_when_decoder_is_recycled(qt_app):
    host = QWidget()
    host.resize(320, 180)
    host.show()
    pool = RollingPlayer(host, SoftwareDecoder, "no", 10000)
    started = []
    pool.playback_started.connect(started.append)

    def select(n, colour):
        url = f"https://example.org/{n}"
        pool.leave()
        pool.prepare(n, {n: (url,)})
        pool.load(url, n)
        decoder = pool.active.player
        decoder.updated = False
        decoder.colour = colour
        decoder.start_playing()
        return decoder

    def colour():
        return pool.display.grab().toImage().pixelColor(150, 80)

    try:
        first = select(1, 0x219164)
        qt_app.processEvents()
        assert started == [1] and not first.mutes[-1] and pool.hold_picture()
        before = pool.display.frame
        assert select(2, 0) is first
        qt_app.processEvents()
        assert pool.display.frame is before and colour() == QColor("#219164")
        assert started == [1] and first.mutes[-1]
        select(3, 0x990000)
        select(4, 0)
        qt_app.processEvents()
        assert colour() == QColor("#219164") and started == [1]
        first.updated = True
        first.colour = 0x3261c1
        first.video_surface.frame_ready.emit()
        qt_app.processEvents()
        assert started == [1, 4] and colour() == QColor("#3261c1") and not first.mutes[-1]
        pool.leave()
        first.colour = 0
        first.video_surface.frame_ready.emit()
        qt_app.processEvents()
        assert first.skipped == 1 and colour() == QColor("#3261c1")
        assert first.mutes[-1] and pool.hold_picture()
    finally:
        pool.release()
        host.close()


def test_windows_window_keeps_video_under_the_osd_across_backends(windows_tv, qt_app, tmp_path):
    store = settings.ConfigStore(tmp_path / "household")
    window = main_window.MainWindow(settings.Settings(), store.load_keybindings(), quiet_logger())
    media = RollingPlayer(window.video_container, SoftwareDecoder, "no", 10000)
    api = Native()
    browser = webview2.WindowsBrowser(window.video_container, store.state_dir, native=api)
    manager = ChannelManager([channel(1, name="CCTV-1", sources=[]), channel(3)],
                             official_pages={1: CCTV1})
    clock = FakeClock()
    tv = controller.AppController(manager, store, window.settings, media, browser=browser, clock=clock)
    window.attach_controller(tv)
    window.attach_official_browser(browser)
    window.show_initial()

    def sample(n, shown=False):
        slot = browser.active
        api.sample(slot.handle, n)
        if shown:
            api.present(slot.handle, browser.request)
        slot.next_update = 0
        browser._update()

    try:
        tv.start()
        sample(1)
        sample(2)
        sample(3, shown=True)
        assert tv.state == controller.STATE_WEB
        old = browser.active
        assert tv.switch_to_channel(3)
        clock.advance(100)
        assert browser.held is old and not old.view.isHidden()
        assert api.muted[old.handle] and not window.overlay._cover_video
        assert window.overlay.channel_info_text == manager.get(3).display_label()
        # Switch mode while the outgoing WebView is paused over a cold mpv
        # decoder. Only resize the existing layers, keeping the same request.
        request = tv.current_request_id
        QTest.keyClick(window, Qt.Key.Key_Escape)
        qt_app.processEvents()
        assert not window.isFullScreen() and not browser.cursor_hidden
        assert tv.current_request_id == request and browser.held is old
        assert old.view.isVisible() and old.view.geometry() == window.video_container.rect()
        assert api.muted[old.handle] and not window.overlay._cover_video
        media.active.player.start_playing()
        qt_app.processEvents()
        assert tv.state == controller.STATE_LOADING and window._holding_surface
        assert not old.view.isHidden() and media.active.player.mutes[-1]
        media.active.player.colour = 0x119963
        media.active.player.updated = True
        media.active.surface.frame_ready.emit()
        qt_app.processEvents()
        assert tv.state == controller.STATE_PLAYING and not window._native_reveal.isActive()
        assert browser.held is None and old.view.isHidden() and not media.active.player.mutes[-1]
        picture = media.display.frame
        assert tv.switch_to_channel(1)
        clock.advance(100)
        assert window._holding_surface and window._switch_cover and not window.overlay._cover_video
        assert media.display.frame is picture and media.display.isVisible()
        request = tv.current_request_id
        window.showMaximized()
        qt_app.processEvents()
        qt_app.processEvents()
        assert window.isFullScreen() and tv.current_request_id == request
        assert media.display.frame is picture and media.display.isVisible()
        assert media.display.geometry() == window.video_container.rect()
        assert browser.active.view.geometry() == window.video_container.rect()
        assert all(api.muted.values())
        sample(4)
        assert tv.state == controller.STATE_LOADING and media.display.frame is picture
        sample(5, shown=True)
        assert tv.state == controller.STATE_WEB and not window._holding_surface
        assert not window.overlay._cover_video and not window._switch_cover
        assert media.display.frame is None and not media.display.isVisible()
        assert not api.muted[old.handle]
        assert tv.switch_to_channel(3)
        clock.advance(100)
        media.active.player.fail()
        assert old.view.isVisible() and not window.overlay._cover_video
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert window.isVisible() and not window.isFullScreen() and old.view.isVisible()
        assert old.view.geometry() == window.video_container.rect()
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert not api.muted and not window.isVisible()
    finally:
        window.close()
