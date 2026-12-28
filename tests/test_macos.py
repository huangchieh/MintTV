"""Offscreen tests for Mac-specific behavior. No Cocoa runtime needed."""

from collections import namedtuple
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from minttv import application
from minttv.core import preload, settings
from minttv.input import keyboard
from minttv.player import mac_webkit
from minttv.ui import main_window
from tests.helpers import build_controller, channel


@pytest.fixture
def mac(monkeypatch, tmp_path, qt_app):
    monkeypatch.setenv("HOME", str(tmp_path / "我的 电视"))
    for module in (preload, settings, keyboard, application):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(main_window, "QGuiApplication",
                        SimpleNamespace(platformName=lambda: "cocoa", primaryScreen=qt_app.primaryScreen))


def test_mac_user_files_and_station_directory(mac, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "unused"))
    store = settings.ConfigStore()
    assert store.user_dir == Path.home() / "Library/Application Support/MintTV"
    assert store.state_dir == Path.home() / "Library/Logs/MintTV"
    assert not store.initialize().warnings
    channels, errors = store.load_channels()
    assert not errors and len(channels) == 39
    assert 26 not in {c.number for c in channels}
    assert application._cmd_list_channels(store) == 0
    text = capsys.readouterr().out
    assert "WebKit" in text and "Firefox" not in text
    assert "四川卫视" in text and "湖南卫视" in text and "CCTV-6" in text
    assert not (tmp_path / "unused").exists()


def test_mac_load_monitor_and_missing_stats(mac, monkeypatch):
    times = namedtuple("Times", "user system idle")
    counts = iter((times(2, 1, 7), times(3, 2, 10)))
    memory = SimpleNamespace(total=16 << 30, available=7 << 30)
    monkeypatch.setitem(sys.modules, "psutil",
                        SimpleNamespace(cpu_times=counts.__next__, virtual_memory=lambda: memory))
    monitor = preload.SystemMonitor()
    assert not monitor.sample().spare
    load = monitor.sample()
    assert load.cpu_percent == pytest.approx(40) and load.spare
    assert load.available_kib == 7 << 20
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert not monitor.sample().spare


@pytest.mark.parametrize("exit_key", ["esc", "cmd", "control"])
def test_mac_fullscreen_menu_digits_volume_and_quit(mac, tmp_path, qt_app, exit_key):
    tv, player, _, store, _ = build_controller(tmp_path, [channel(1), channel(13)])
    window = main_window.MainWindow(tv.settings, store.load_keybindings())
    window.attach_controller(tv)
    window.show_initial()
    tv.start()
    player.start_playing()
    try:
        assert window.isFullScreen() and window._macos
        QTest.keyClick(window, Qt.Key.Key_Return)
        assert tv.menu_open
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert not tv.menu_open and window.isFullScreen()
        QTest.keyClick(window, Qt.Key.Key_1)
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert not tv.numeric_digits and window.isFullScreen()
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert window.isVisible() and not window.isFullScreen()
        qt_app.sendEvent(window, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                            Qt.KeyboardModifier.NoModifier, "", True))
        assert window.isVisible() and not player.released
        # The native green button can enter and exit without passing through maximized.
        window.showFullScreen()
        qt_app.processEvents()
        assert window._fullscreen_requested
        window.showNormal()
        qt_app.processEvents()
        assert not window._fullscreen_requested
        QTest.keyClick(window, Qt.Key.Key_Right)
        if exit_key == "esc":
            QTest.keyClick(window, Qt.Key.Key_Escape)
        else:
            modifier = (Qt.KeyboardModifier.ControlModifier if exit_key == "cmd"
                        else Qt.KeyboardModifier.MetaModifier)
            QTest.keyClick(window, Qt.Key.Key_Q, modifier)
        assert not window.isVisible() and player.released
        assert store.load_settings().volume == 51
    finally:
        window.close()


@pytest.fixture
def mac_window(mac, qt_app):
    window = main_window.MainWindow(settings.Settings(), settings.DEFAULT_KEYBINDINGS)
    # The offscreen test platform has no desktop window manager.
    window.isActiveWindow = lambda: True
    window.show_initial()
    qt_app.processEvents()
    try:
        yield window
    finally:
        window.close()


def test_mac_overlay_drops_only_its_own_shadow_and_stays_hidden_after_timeout(mac_window):
    window = mac_window
    overlay = window.overlay
    flag = Qt.WindowType.NoDropShadowWindowHint
    assert overlay.isVisible() and overlay.windowHandle().flags() & flag
    assert not window.windowFlags() & flag
    overlay.show_channel_info("01　CCTV-1 综合", 35)
    overlay.cover_video(False)
    assert overlay.isVisible()
    QTest.qWait(85)
    assert overlay.isHidden() and not overlay.windowHandle().isVisible()
    for _ in range(4):
        window._sync_overlay()
    assert overlay.isHidden()
    overlay.show_channel_info("20　四川卫视", 35)
    assert overlay.isVisible() and overlay.windowHandle().flags() & flag
    assert overlay.channel_info_text == "20　四川卫视"
    QTest.qWait(85)
    assert overlay.isHidden()
    overlay.show_message("缓冲中…")
    assert overlay.isVisible() and overlay.channel_info_text == "20　四川卫视"
    overlay.show_message("")
    assert overlay.isHidden()


def test_mac_expired_channel_leaves_no_pixels_while_volume_is_still_visible(mac_window):
    overlay = mac_window.overlay
    overlay.cover_video(False)
    overlay.show_volume(42, False, 0)
    volume_only = overlay.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    assert overlay.isVisible() and any(volume_only.constBits()[3::4])
    overlay.show_channel_info("13　CCTV-13 新闻", 0)
    overlay.show_message("正在换台…")
    assert overlay.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888) != volume_only
    overlay.show_channel_info("20　四川卫视", 40)
    assert not overlay.message_text
    QTest.qWait(90)
    assert overlay.isVisible() and overlay.volume_visible and not overlay.channel_info_visible
    assert overlay.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888) == volume_only
    overlay._hide_volume()
    assert overlay.isHidden()


def test_mac_other_osd_content_wakes_and_releases_the_panel(mac_window):
    overlay = mac_window.overlay
    overlay.cover_video(False)
    assert overlay.isHidden()
    for show, hide in (
        (lambda: overlay.set_numeric_input("13"), lambda: overlay.set_numeric_input("")),
        (lambda: overlay.show_menu([channel(1)]), overlay.hide_menu),
        (lambda: overlay.show_guide("选择频道"), overlay.hide_guide),
        (lambda: overlay.show_playback_notice("已暂停", 0), lambda: overlay.show_playback_notice("", 0)),
        (lambda: overlay.show_message("暂无频道信息"), overlay.clear_all),
        (lambda: overlay.cover_video(True), lambda: overlay.cover_video(False)),
    ):
        show()
        assert overlay.isVisible() and overlay.has_content
        hide()
        assert overlay.isHidden() and not overlay.has_content
    overlay.show_menu([channel(1)])
    overlay.show_channel_info("01　CCTV-1 综合", 35)
    QTest.qWait(85)
    assert overlay.isVisible() and overlay.menu_visible
    overlay.hide_menu()
    assert overlay.isHidden()


def test_mac_idle_overlay_respects_focus_and_minimization(mac_window, qt_app):
    window = mac_window
    overlay = window.overlay
    overlay.cover_video(False)
    window.isActiveWindow = lambda: False
    overlay.show_channel_info("20　四川卫视")
    assert overlay.isHidden()
    window.isActiveWindow = lambda: True
    window._sync_overlay()
    assert overlay.isVisible()
    window.showMinimized()
    qt_app.processEvents()
    overlay.show_message("缓冲中…")
    window._sync_overlay()
    assert overlay.isHidden()
    overlay.clear_all()
    window.showNormal()
    qt_app.processEvents()
    window._sync_overlay()
    assert overlay.isHidden()


def test_webkit_async_results_ignore_navigations_and_late_completions(monkeypatch):
    now = [0.]
    monkeypatch.setattr(mac_webkit, "monotonic", lambda: now[0])
    surface = Mock()
    page = mac_webkit._Page(surface, Mock())
    execute = surface.evaluateJavaScript_completionHandler_
    native = mac_webkit.WebKitAdapter
    assert native.poll(page, "null") is None
    expression, finish = execute.call_args.args
    assert '(false)' in expression
    assert native.poll(page, "null") is None and execute.call_count == 1
    finish(None, "navigation")
    assert native.poll(page, "null") is None
    sample = {"frames": 3, "time": 1.2, "presented": 5, "audio": None, "drops": 0}
    execute.call_args.args[1](json.dumps(sample), None)
    assert native.mute(page, False)
    assert native.poll(page, "null") == sample
    expression, finish = execute.call_args.args
    assert '(true)' in expression
    now[0] = 9.
    with pytest.raises(OSError):
        native.poll(page, "null")
    native.close(page)
    finish(json.dumps(sample), None)
    assert page.view is None and page.result is None and not native.mute(page, False)
    surface.removeFromSuperview.assert_called_once()


def test_webkit_configures_silent_view_before_loading():
    # Model only the Cocoa messages used during view creation.
    adapter = mac_webkit.WebKitAdapter.__new__(mac_webkit.WebKitAdapter)
    adapter.cocoa = Mock(NSViewWidthSizable=2, NSViewHeightSizable=16)
    adapter.objc = Mock(error=RuntimeError)
    adapter.store = object()
    adapter.player_class = Mock()
    adapter.webkit = Mock(WKAudiovisualMediaTypeNone=0, WKInactiveSchedulingPolicyNone=1)
    config = adapter.webkit.WKWebViewConfiguration.alloc().init()
    host = Mock()
    host.winId.return_value = 2**38
    surface = adapter.player_class.alloc().initWithFrame_configuration_.return_value

    def loading(request):
        config.userContentController().addUserScript_.assert_called_once()
        config.setMediaTypesRequiringUserActionForPlayback_.assert_called_once_with(0)
        return True

    surface.loadRequest_.side_effect = loading
    page = adapter.create(host, None, "https://tv.cctv.com/live/cctv13/")
    assert adapter.objc.objc_object.call_args.kwargs["c_void_p"].value == 2**38
    assert page.muted
    surface.setAutoresizingMask_.assert_called_once_with(18)
    adapter.close(page)
    surface.loadRequest_.side_effect = RuntimeError("native view creation error")
    with pytest.raises(OSError):
        adapter.create(host, None, "https://tv.cctv.com/live/cctv13/")


def test_cold_webkit_view_can_decode_without_becoming_audible_or_covering_previous_video():
    host = QWidget()
    host.show()
    previous = QWidget(host)
    previous.setGeometry(host.rect())
    previous.show()
    native = Mock()
    browser = mac_webkit.MacBrowser(host, native=native)
    try:
        browser.open("https://tv.cctv.com/live/cctv13/", 42)
        slot = browser.active
        assert slot.view.isVisible() and slot.shown_at is None and not browser.notified
        assert host.children().index(slot.view) < host.children().index(previous)
        native.mute.assert_not_called()
        browser.stop()
        assert slot.view.isHidden()
    finally:
        browser.release()
        host.close()
