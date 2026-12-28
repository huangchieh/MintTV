"""Map Qt key events and keybinding config to internal :class:`Action`s."""

from __future__ import annotations

import sys
from typing import Mapping

from minttv.input.actions import ACTION_TYPES_BY_NAME, Action, ActionType

# Normalised names for non-printable keys.
_QT_SPECIAL_KEYS: dict[int, str] = {}
_MODIFIER_NAMES = ("ctrl", "alt", "shift", "meta")
_SPECIAL_ALIASES = {
    "esc": "escape",
    "escape": "escape",
    "return": "return",
    "enter": "enter",
    "space": "space",
    "backspace": "backspace",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "pageup": "pageup",
    "pagedown": "pagedown",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "home": "home",
    "end": "end",
    "tab": "tab",
    "delete": "delete",
    "del": "delete",
}


def _init_qt_keys() -> None:
    # Imported lazily so pure tests of resolve_action() do not need Qt.
    try:
        from PySide6.QtCore import Qt
    except Exception:  # pragma: no cover - PySide6 is a hard dependency at runtime
        return
    mapping = {
        Qt.Key.Key_Up: "up",
        Qt.Key.Key_Down: "down",
        Qt.Key.Key_Left: "left",
        Qt.Key.Key_Right: "right",
        Qt.Key.Key_PageUp: "pageup",
        Qt.Key.Key_PageDown: "pagedown",
        Qt.Key.Key_Return: "return",
        Qt.Key.Key_Enter: "enter",
        Qt.Key.Key_Backspace: "backspace",
        Qt.Key.Key_Escape: "escape",
        Qt.Key.Key_Space: "space",
        Qt.Key.Key_Tab: "tab",
        Qt.Key.Key_Home: "home",
        Qt.Key.Key_End: "end",
        Qt.Key.Key_Delete: "delete",
    }
    for index in range(1, 13):
        key = getattr(Qt.Key, f"Key_F{index}", None)
        if key is not None:
            mapping[key] = f"f{index}"
    _QT_SPECIAL_KEYS.update({int(k): v for k, v in mapping.items()})


_init_qt_keys()


def normalize_base_key(base_key: str) -> str:
    """Normalise a key name (letters are case-insensitive)."""
    value = (base_key or "").strip()
    if not value:
        return ""
    lowered = value.lower()
    if lowered in _SPECIAL_ALIASES:
        return _SPECIAL_ALIASES[lowered]
    if len(value) == 1:
        return lowered
    return lowered


def parse_binding_descriptor(descriptor: str) -> tuple[frozenset[str], str] | None:
    """Parse ``Ctrl+Q`` into ``({"ctrl"}, "q")``."""
    if not isinstance(descriptor, str) or not descriptor.strip():
        return None
    parts = [part.strip() for part in descriptor.split("+")]
    if any(not part for part in parts):
        return None
    mods: set[str] = set()
    for token in parts[:-1]:
        lowered = token.lower()
        if lowered in ("ctrl", "control"):
            mods.add("ctrl")
        elif lowered in ("alt", "option"):
            mods.add("alt")
        elif lowered in ("shift",):
            mods.add("shift")
        elif lowered in ("meta", "super", "win", "windows", "cmd"):
            mods.add("meta")
        else:
            return None
    base = normalize_base_key(parts[-1])
    if not base:
        return None
    return frozenset(mods), base


def _match_bindings(
    base_key: str,
    mods: frozenset[str],
    keybindings: Mapping[str, str] | None,
) -> tuple[str, str] | None:
    if not keybindings:
        return None
    for descriptor, action_name in keybindings.items():
        parsed = parse_binding_descriptor(descriptor)
        if parsed is None:
            continue
        binding_mods, binding_base = parsed
        if binding_mods == mods and binding_base == base_key:
            return action_name, descriptor
    return None


def resolve_action(
    base_key: str,
    *,
    ctrl: bool = False,
    alt: bool = False,
    shift: bool = False,
    meta: bool = False,
    keybindings: Mapping[str, str] | None,
    text: str | None = None,
) -> Action | None:
    """Resolve a key name + modifiers into an internal action.

    Digits are handled independently of keybindings and work with both the
    main number row and the numeric keypad. Reserve Esc and Ctrl+Q even
    for older profiles where Esc used to quit.
    """
    base = normalize_base_key(base_key)
    if not base:
        return None
    mods = frozenset(
        name
        for name, active in (
            ("ctrl", ctrl),
            ("alt", alt),
            ("shift", shift),
            ("meta", meta),
        )
        if active
    )

    if base.isdigit() and len(base) == 1:
        if not (ctrl or alt or meta):
            # Shift+1 produces "!" in normal text input, but the key code is
            # still Key_1; only treat it as a digit when the text is a digit
            # or unavailable.
            if text is None or text == base:
                return Action(ActionType.DIGIT, digit=int(base))
        return None

    if base == "escape" and not mods:
        return Action(ActionType.ESCAPE)
    if ctrl and not alt and base == "q":
        return Action(ActionType.QUIT)

    match = _match_bindings(base, mods, keybindings)
    if match is None:
        return None
    action_name, descriptor = match
    action_type = ACTION_TYPES_BY_NAME.get(action_name)
    if action_type is None:
        return None
    page = action_type in (
        ActionType.CHANNEL_NEXT,
        ActionType.CHANNEL_PREVIOUS,
    ) and descriptor.strip().lower() in ("pageup", "pagedown")
    return Action(action_type, page=page)


def qt_key_to_name(key: int) -> str | None:
    """Convert a Qt key code to a normalised key name."""
    if key in _QT_SPECIAL_KEYS:
        return _QT_SPECIAL_KEYS[key]
    if 0x30 <= key <= 0x39:  # 0..9
        return chr(key)
    if 0x41 <= key <= 0x5A:  # A..Z
        return chr(key).lower()
    return None


def key_event_to_action(event, keybindings: Mapping[str, str]) -> Action | None:  # type: ignore[no-untyped-def]
    """Convert a QKeyEvent to an internal action using the current bindings."""
    from PySide6.QtCore import Qt

    base = qt_key_to_name(int(event.key()))
    if base is None:
        # Fall back to printable text (e.g. layout-specific keys).
        text = (event.text() or "").strip()
        if len(text) == 1 and text.isprintable():
            base = text.lower()
        else:
            return None
    modifiers = event.modifiers()
    ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
    alt = bool(modifiers & Qt.KeyboardModifier.AltModifier)
    shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
    meta = bool(modifiers & Qt.KeyboardModifier.MetaModifier)
    # Qt maps Command to ControlModifier and physical Control to MetaModifier.
    if sys.platform == "darwin" and base == "q" and meta and not (alt or shift):
        return Action(ActionType.QUIT)
    return resolve_action(
        base,
        ctrl=ctrl,
        alt=alt,
        shift=shift,
        meta=meta,
        keybindings=keybindings,
        text=event.text(),
    )
