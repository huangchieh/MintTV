"""Abstract player interface and Qt playback-state events."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class PlayerBase(QObject):
    """Long-lived player backend used by the controller.

    All signals carry the incrementing ``request_id`` assigned by the
    controller so stale callbacks from previous channels/attempts can be
    ignored.  Backends may emit signals from a worker thread; Qt queues them
    to the GUI thread automatically.
    """

    playback_started = Signal(int)          # request_id
    load_failed = Signal(int, str)          # request_id, technical detail
    end_of_file = Signal(int)               # request_id
    buffering_changed = Signal(int, bool)   # request_id, buffering

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)

    # -- lifecycle -------------------------------------------------------
    def prepare(self, target: int, media: dict[int, tuple[str, ...]]) -> None:
        """Keep only these channels available for the current tuning window."""

    def can_promote(self, number: int) -> bool:
        """Whether this channel can be selected without starting a new load."""
        return False

    def leave(self) -> None:
        """Relinquish foreground playback on a normal channel switch."""
        self.stop()

    def load(self, url: str, request_id: int) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def release(self) -> None:
        raise NotImplementedError

    # -- controls --------------------------------------------------------
    def set_volume(self, volume: int) -> None:
        raise NotImplementedError

    def set_muted(self, muted: bool) -> None:
        raise NotImplementedError

    def audio_ready(self) -> bool:
        """Whether this backend has a usable decoded audio track."""
        return True

    def set_hardware_decoding(self, mode: str) -> None:
        """Select hardware decoding mode; backends may ignore patching."""
        return None

    def set_paused(self, paused: bool) -> bool | None:
        """Pause/unpause; return new paused state, or ``None`` if unsupported."""
        return None

    def toggle_pause(self) -> bool | None:
        """Toggle pause; return new paused state, or ``None`` if unsupported."""
        return None

    def is_paused(self) -> bool:
        return False
