"""Internal input actions shared by the keyboard mapping and controller."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ActionType(str, Enum):
    CHANNEL_NEXT = "channel_next"
    CHANNEL_PREVIOUS = "channel_previous"
    VOLUME_UP = "volume_up"
    VOLUME_DOWN = "volume_down"
    CONFIRM = "confirm"
    LAST_CHANNEL = "last_channel"
    MUTE = "mute"
    PAUSE = "pause"
    SHOW_INFO = "show_info"
    RELOAD = "reload"
    BACK = "back"
    ESCAPE = "escape"
    QUIT = "quit"
    DIGIT = "digit"


@dataclass(frozen=True)
class Action:
    type: ActionType
    digit: int | None = None
    page: bool = False

    def __post_init__(self) -> None:
        if self.type is ActionType.DIGIT:
            if self.digit is None or not 0 <= self.digit <= 9:
                raise ValueError("DIGIT action requires a digit in 0..9")

    @property
    def is_digit(self) -> bool:
        return self.type is ActionType.DIGIT

    @property
    def name(self) -> str:
        if self.type is ActionType.DIGIT:
            return f"digit:{self.digit}"
        return self.type.value


ACTION_TYPES_BY_NAME: dict[str, ActionType] = {
    action.value: action for action in ActionType if action is not ActionType.DIGIT
}


def digit_action(digit: int) -> Action:
    return Action(ActionType.DIGIT, digit=digit)
