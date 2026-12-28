"""Key holds for Qt playback and the single Firefox fallback."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent, QKeyEvent
from PySide6.QtTest import QTest
from Xlib import X

from minttv.input.actions import Action, ActionType
from minttv.input.volume_keys import VolumeKeys
from minttv.player.official_browser import OfficialBrowser
from minttv.ui.main_window import MainWindow
from tests.helpers import build_controller, channel

LEFT = Qt.Key.Key_Left
RIGHT = Qt.Key.Key_Right


@pytest.fixture
def tv(qt_app, tmp_path):
    ctl, player, _, store, rec = build_controller(tmp_path, [channel(1), channel(2)])
    window = MainWindow(ctl.settings, store.load_keybindings())
    window.attach_controller(ctl)
    window.show_initial()
    ctl.start()
    player.start_playing()
    qt_app.processEvents()
    try:
        yield window, ctl, player, rec
    finally:
        window.close()


def system_repeat(window, key):
    for kind in (QEvent.Type.KeyRelease, QEvent.Type.KeyPress):
        event = QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, "", True, 1)
        if kind == QEvent.Type.KeyRelease:
            window.keyReleaseEvent(event)
        else:
            window.keyPressEvent(event)


def test_fast_individual_taps_are_not_throttled(tv):
    win, ctl, player, rec = tv
    for key in (RIGHT, RIGHT, LEFT, RIGHT, LEFT, LEFT):
        QTest.keyClick(win, key)
    assert ctl.settings.volume == 50
    assert player.volumes == [50, 51, 52, 51, 52, 51, 50]
    assert rec.volume == [(v, False) for v in player.volumes[1:]]
    assert not win._volume_keys._timer.isActive()


@pytest.mark.parametrize("key, direction", [(RIGHT, 1), (LEFT, -1)])
def test_held_volume_filters_system_repeat_and_stops_on_release(tv, key, direction):
    win, ctl, player, rec = tv
    QTest.keyPress(win, key)
    assert ctl.settings.volume == 50 + direction
    for _ in range(50):
        system_repeat(win, key)
    timer = win._volume_keys._timer
    assert timer.isActive() and timer.interval() == 500
    assert len(rec.volume) == 1
    # Exercise the same timer callback without waiting on the wall clock.
    timer.timeout.emit()
    assert timer.isActive() and timer.interval() == 250
    timer.timeout.emit()
    assert ctl.settings.volume == 50 + 3 * direction
    QTest.keyRelease(win, key)
    assert not timer.isActive()
    timer.timeout.emit()
    system_repeat(win, key)
    assert len(rec.volume) == 3


def test_reversing_a_hold_restarts_delay_and_ignores_release_of_old_key(tv):
    win, ctl, player, rec = tv
    QTest.keyPress(win, RIGHT)
    timer = win._volume_keys._timer
    timer.timeout.emit()
    QTest.keyPress(win, LEFT)
    QTest.keyRelease(win, RIGHT)
    assert timer.isActive() and timer.interval() == 500
    timer.timeout.emit()
    QTest.keyRelease(win, LEFT)
    assert player.volumes == [50, 51, 52, 51, 50]
    assert not timer.isActive()


@pytest.mark.parametrize("interruption", ["focus", "minimize", "mute", "quit", "escape", "hide", "change"])
def test_interrupted_hold_never_changes_volume_later(tv, interruption):
    win, ctl, player, rec = tv
    QTest.keyPress(win, RIGHT)
    if interruption == "focus":
        win.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
    elif interruption == "minimize":
        win.showMinimized()
    elif interruption == "mute":
        QTest.keyClick(win, Qt.Key.Key_M)
    elif interruption == "quit":
        QTest.keyClick(win, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
    elif interruption == "escape":
        QTest.keyClick(win, Qt.Key.Key_Escape)
    elif interruption == "hide":
        win.hide()
    else:
        QTest.keyClick(win, Qt.Key.Key_Down)
    assert not win._volume_keys._timer.isActive()
    win._volume_keys._timer.timeout.emit()
    system_repeat(win, RIGHT)
    assert ctl.settings.volume == 51
    assert ctl.settings.muted == (interruption == "mute")


def test_volume_limits_do_not_resubmit_the_same_gain(tv):
    win, ctl, player, rec = tv
    ctl.settings.volume = 99
    QTest.keyPress(win, RIGHT)
    for _ in range(4):
        win._volume_keys._timer.timeout.emit()
    QTest.keyRelease(win, RIGHT)
    assert player.volumes == [50, 100] and rec.volume[-1] == (100, False)
    ctl.settings.volume = 1
    QTest.keyPress(win, LEFT)
    win._volume_keys._timer.timeout.emit()
    QTest.keyRelease(win, LEFT)
    assert player.volumes == [50, 100, 0] and rec.volume[-1] == (0, False)


def test_x11_fallback_ignores_repeat_pairs_and_stops_on_focus_loss():
    key = 114
    window = object()
    events, received = [], []
    action = Action(ActionType.VOLUME_UP)
    volume = VolumeKeys()
    volume.triggered.connect(received.append)
    browser = SimpleNamespace(
        _released=False, _window=window, _keys={(key, 0): action}, _volume_keys=volume,
        _display=SimpleNamespace(pending_events=lambda: len(events), next_event=lambda: events.pop(0)),
        transition_in_foreground=lambda _: True, action=SimpleNamespace(emit=received.append),
    )

    def queue(kind, ms):
        events.append(SimpleNamespace(type=kind, detail=key, time=ms, state=0, window=window))

    queue(X.KeyPress, 0)
    for time_ms in range(100, 400, 10):
        queue(X.KeyRelease, time_ms)
        queue(X.KeyPress, time_ms)
    OfficialBrowser._poll(browser)
    assert received == [action] and volume._timer.interval() == 500
    volume._timer.timeout.emit()
    queue(X.KeyRelease, 650)
    OfficialBrowser._poll(browser)
    assert received == [action, action] and not volume._timer.isActive()
    queue(X.KeyPress, 710)
    OfficialBrowser._poll(browser)
    browser.transition_in_foreground = lambda _: False
    queue(X.KeyRelease, 900)
    queue(X.KeyPress, 900)
    OfficialBrowser._poll(browser)
    assert received == [action] * 3 and not volume._timer.isActive()


def test_single_browser_held_escape_only_dismisses_the_menu_once():
    window = object()
    action = Action(ActionType.ESCAPE)
    received = []
    events = [
        SimpleNamespace(type=kind, detail=9, time=ms, state=0, window=window)
        for kind, ms in [(X.KeyPress, 0), (X.KeyRelease, 500), (X.KeyPress, 500),
                         (X.KeyRelease, 550), (X.KeyPress, 550), (X.KeyRelease, 600)]
    ]
    browser = SimpleNamespace(
        _released=False, _window=window, _keys={(9, 0): action}, _volume_keys=VolumeKeys(),
        _display=SimpleNamespace(pending_events=lambda: len(events), next_event=lambda: events.pop(0)),
        action=SimpleNamespace(emit=received.append),
    )
    OfficialBrowser._poll(browser)
    assert received == [action]
    events.append(SimpleNamespace(type=X.KeyPress, detail=9, time=700, state=0, window=window))
    OfficialBrowser._poll(browser)
    assert received == [action, action]
