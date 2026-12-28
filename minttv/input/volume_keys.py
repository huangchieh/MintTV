"""One step per tap, with a slow, predictable repeat independent of the OS."""

from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Qt, Signal

from minttv.input.actions import Action, ActionType

HOLD_DELAY_MS = 500
REPEAT_INTERVAL_MS = 250


class VolumeKeys(QObject):
    triggered = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.key: int | None = None
        self._action: Action | None = None
        self._timer = QTimer(self, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._repeat)

    def press(self, key: int, action: Action) -> bool:
        """Handle a physical press. A different command ends the previous hold."""
        if action.type not in (ActionType.VOLUME_UP, ActionType.VOLUME_DOWN):
            self.stop()
            return False
        if self.key != key:
            self.key, self._action = key, action
            self._timer.start(HOLD_DELAY_MS)
            self.triggered.emit(action)
        return True

    def release(self, key: int) -> None:
        if key == self.key:
            self.stop()

    def stop(self) -> None:
        self._timer.stop()
        self.key = self._action = None

    def _repeat(self) -> None:
        if self._action is not None:
            # Never catch up with a burst of steps after a busy event loop.
            self._timer.start(REPEAT_INTERVAL_MS)
            self.triggered.emit(self._action)
