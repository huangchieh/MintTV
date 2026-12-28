import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from minttv.core.settings import DEFAULT_KEYBINDINGS
from minttv.input.actions import Action, ActionType
from minttv.input.keyboard import (
    key_event_to_action,
    parse_binding_descriptor,
    resolve_action,
)


def bind(base, **kwargs):
    kwargs.setdefault("keybindings", DEFAULT_KEYBINDINGS)
    return resolve_action(base, **kwargs)


@pytest.mark.parametrize(
    "base,expected_type,page",
    [
        ("Up", ActionType.CHANNEL_PREVIOUS, False),
        ("Down", ActionType.CHANNEL_NEXT, False),
        ("PageUp", ActionType.CHANNEL_PREVIOUS, True),
        ("PageDown", ActionType.CHANNEL_NEXT, True),
        ("Right", ActionType.VOLUME_UP, False),
        ("Left", ActionType.VOLUME_DOWN, False),
        ("Return", ActionType.CONFIRM, False),
        ("Enter", ActionType.CONFIRM, False),
        ("Backspace", ActionType.LAST_CHANNEL, False),
        ("M", ActionType.MUTE, False),
        ("m", ActionType.MUTE, False),
        ("Space", ActionType.PAUSE, False),
        ("I", ActionType.SHOW_INFO, False),
        ("R", ActionType.RELOAD, False),
        ("Escape", ActionType.ESCAPE, False),
    ],
)
def test_default_bindings(base, expected_type, page):
    action = bind(base)
    assert action == Action(expected_type, page=page)


def test_esc_dispatches_a_contextual_action_even_with_legacy_or_missing_keymap():
    for mapping in (None, {"Escape": "back"}, {"Esc": "quit"}, {"Escape": "quit"}):
        assert resolve_action("Esc", keybindings=mapping) == Action(ActionType.ESCAPE)
    assert bind("F") is None
    assert resolve_action("F", keybindings={"F": "fullscreen"}) is None


def test_ctrl_q_always_quits():
    assert bind("Q", ctrl=True) == Action(ActionType.QUIT)
    assert bind("q", ctrl=True) == Action(ActionType.QUIT)
    # Always works even without keybinding table or with Ctrl+Q remapped.
    assert resolve_action("q", ctrl=True, keybindings={}) == Action(ActionType.QUIT)
    assert (
        resolve_action("q", ctrl=True, keybindings={"Ctrl+Q": "mute"})
        == Action(ActionType.QUIT)
    )
    # Bare Q is not bound.
    assert bind("Q") is None


@pytest.mark.parametrize("digit", range(10))
def test_digit_actions(digit):
    assert bind(str(digit)) == Action(ActionType.DIGIT, digit=digit)
    # Shift+symbol text is not a digit.
    assert bind(str(digit), shift=True, text="!") is None
    # Numpad modifier does not alter digit resolution.
    assert bind(str(digit), text=str(digit)) == Action(ActionType.DIGIT, digit=digit)


def test_digit_with_ctrl_or_alt_is_not_digit():
    assert bind("1", ctrl=True) is None
    assert bind("1", alt=True) is None
    assert bind("1", meta=True) is None


def test_unknown_and_malformed_bindings():
    assert bind("F12") is None
    assert parse_binding_descriptor("") is None
    assert parse_binding_descriptor("Ctrl+") is None
    assert parse_binding_descriptor("Hyper+Q") is None
    assert parse_binding_descriptor("Ctrl+Q") == (frozenset({"ctrl"}), "q")
    assert parse_binding_descriptor("Shift+M") == (frozenset({"shift"}), "m")


def test_custom_bindings():
    bindings = {"X": "channel_next", "Ctrl+M": "mute", "Return": "confirm"}
    assert resolve_action("x", keybindings=bindings) == Action(ActionType.CHANNEL_NEXT)
    assert resolve_action("m", ctrl=True, keybindings=bindings) == Action(ActionType.MUTE)
    assert resolve_action("m", keybindings=bindings) is None
    assert resolve_action("Up", keybindings=bindings) is None
    # Unknown action names in the table are ignored.
    assert resolve_action("Z", keybindings={"Z": "bogus"}) is None


def _key_event(key, modifiers=Qt.KeyboardModifier.NoModifier, text=""):
    return QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text)


def test_qt_events_main_row_and_numpad_digits():
    event = _key_event(Qt.Key.Key_1, Qt.KeyboardModifier.NoModifier, "1")
    assert key_event_to_action(event, DEFAULT_KEYBINDINGS) == Action(
        ActionType.DIGIT, digit=1
    )
    numpad = _key_event(
        Qt.Key.Key_9, Qt.KeyboardModifier.KeypadModifier, "9"
    )
    assert key_event_to_action(numpad, DEFAULT_KEYBINDINGS) == Action(
        ActionType.DIGIT, digit=9
    )
    # Shift+1 yields "!" text and should not start numeric input.
    shifted = _key_event(Qt.Key.Key_1, Qt.KeyboardModifier.ShiftModifier, "!")
    assert key_event_to_action(shifted, DEFAULT_KEYBINDINGS) is None


def test_qt_events_special_keys_and_modifiers():
    up = _key_event(Qt.Key.Key_Up)
    assert key_event_to_action(up, DEFAULT_KEYBINDINGS) == Action(
        ActionType.CHANNEL_PREVIOUS
    )
    page_up = _key_event(Qt.Key.Key_PageUp)
    assert key_event_to_action(page_up, DEFAULT_KEYBINDINGS) == Action(
        ActionType.CHANNEL_PREVIOUS, page=True
    )
    enter = _key_event(Qt.Key.Key_Enter)
    assert key_event_to_action(enter, DEFAULT_KEYBINDINGS) == Action(
        ActionType.CONFIRM
    )
    ret = _key_event(Qt.Key.Key_Return)
    assert key_event_to_action(ret, DEFAULT_KEYBINDINGS) == Action(
        ActionType.CONFIRM
    )
    ctrl_q = _key_event(Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier, "\x11")
    assert key_event_to_action(ctrl_q, DEFAULT_KEYBINDINGS) == Action(ActionType.QUIT)
    space = _key_event(Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " ")
    assert key_event_to_action(space, DEFAULT_KEYBINDINGS) == Action(ActionType.PAUSE)
    escape = _key_event(Qt.Key.Key_Escape)
    assert key_event_to_action(escape, DEFAULT_KEYBINDINGS) == Action(ActionType.ESCAPE)
    unknown = _key_event(Qt.Key.Key_F12)
    assert key_event_to_action(unknown, DEFAULT_KEYBINDINGS) is None
