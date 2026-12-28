"""Test doubles and helpers: virtual clock, fake player, controller builder."""

from __future__ import annotations

import logging
from pathlib import Path

from minttv.channels.channel import Channel
from minttv.channels.manager import ChannelManager
from minttv.controller import AppController
from minttv.core.settings import ConfigStore, Settings
from minttv.player.base import PlayerBase


def quiet_logger() -> logging.Logger:
    logger = logging.getLogger("minttv.test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class FakeTimerHandle:
    def __init__(self, clock: "FakeClock", entry: dict) -> None:
        self.clock = clock
        self.entry = entry

    def cancel(self) -> None:
        self.entry["cancelled"] = True


class FakeClock:
    """Deterministic virtual clock for controller timers."""

    def __init__(self) -> None:
        self.now = 0
        self._seq = 0
        self._timers: list[dict] = []

    def schedule(self, delay_ms: int, callback) -> FakeTimerHandle:
        self._seq += 1
        entry = {
            "due": self.now + max(0, int(delay_ms)),
            "seq": self._seq,
            "callback": callback,
            "cancelled": False,
        }
        self._timers.append(entry)
        return FakeTimerHandle(self, entry)

    def pending(self) -> int:
        return sum(1 for t in self._timers if not t["cancelled"])

    def advance(self, ms: int) -> None:
        target = self.now + ms
        while True:
            due = [
                t
                for t in self._timers
                if not t["cancelled"] and t["due"] <= target
            ]
            if not due:
                break
            due.sort(key=lambda t: (t["due"], t["seq"]))
            entry = due[0]
            self._timers.remove(entry)
            if entry["cancelled"]:
                continue
            self.now = entry["due"]
            entry["callback"]()
        self.now = max(self.now, target)
        self._timers = [t for t in self._timers if not t["cancelled"]]

    def run_due(self) -> None:
        """Run all currently scheduled timers in chronological order."""
        while True:
            pending = [t for t in self._timers if not t["cancelled"]]
            if not pending:
                return
            nearest = min(t["due"] for t in pending)
            self.advance(max(0, nearest - self.now))


class FakePlayer(PlayerBase):
    def __init__(self) -> None:
        super().__init__()
        self.loads: list[tuple[str, int]] = []
        self.stops = 0
        self.volumes: list[int] = []
        self.mutes: list[bool] = []
        self.hwdecs: list[str] = []
        self.pause_supported = True
        self.paused = False
        self.released = False

    def load(self, url: str, request_id: int) -> None:
        self.loads.append((url, request_id))

    def stop(self) -> None:
        self.stops += 1

    def release(self) -> None:
        self.released = True

    def set_volume(self, volume: int) -> None:
        self.volumes.append(volume)

    def set_muted(self, muted: bool) -> None:
        self.mutes.append(muted)

    def set_hardware_decoding(self, mode: str) -> None:
        self.hwdecs.append(mode)

    def toggle_pause(self) -> bool | None:
        if not self.pause_supported:
            return None
        self.paused = not self.paused
        return self.paused

    def is_paused(self) -> bool:
        return self.paused

    # Test helpers
    @property
    def last_request(self) -> int:
        return self.loads[-1][1] if self.loads else -1

    def start_playing(self, request_id: int | None = None) -> None:
        self.playback_started.emit(
            self.last_request if request_id is None else request_id
        )

    def fail(self, detail: str = "test failure", request_id: int | None = None) -> None:
        self.load_failed.emit(
            self.last_request if request_id is None else request_id, detail
        )

    def eof(self, request_id: int | None = None) -> None:
        self.end_of_file.emit(
            self.last_request if request_id is None else request_id
        )

    def buffering(self, active: bool, request_id: int | None = None) -> None:
        self.buffering_changed.emit(
            self.last_request if request_id is None else request_id, active
        )


class SignalRecorder:
    def __init__(self, controller: AppController) -> None:
        self.controller = controller
        self.status: list[tuple[str, int]] = []
        self.channel_info: list = []
        self.channel_activated: list = []
        self.volume: list[tuple[int, bool]] = []
        self.numeric: list[str] = []
        self.menu_visibility: list[bool] = []
        self.menu_selection: list[int] = []
        self.playback_state: list[str] = []
        self.guide: list[str] = []
        self.quit = 0
        controller.status_message.connect(lambda text, ms: self.status.append((text, ms)))
        controller.playback_notice.connect(lambda text, ms: self.status.append((text, ms)))
        controller.channel_info.connect(self.channel_info.append)
        controller.channel_activated.connect(self.channel_activated.append)
        controller.volume_osd.connect(lambda v, m: self.volume.append((v, m)))
        controller.numeric_input_changed.connect(self.numeric.append)
        controller.menu_visibility_changed.connect(self.menu_visibility.append)
        controller.menu_selection_changed.connect(self.menu_selection.append)
        controller.playback_state_changed.connect(self.playback_state.append)
        controller.guide_required.connect(self.guide.append)
        controller.quit_requested.connect(self._on_quit)

    def _on_quit(self) -> None:
        self.quit += 1

    @property
    def last_status(self) -> str:
        return self.status[-1][0] if self.status else ""


def channel(
    number: int,
    name: str | None = None,
    sources: list[str] | None = None,
    *,
    enabled: bool = True,
    category: str = "测试",
) -> Channel:
    if sources is None:
        sources = [f"https://streams.example.test/{number}.m3u8"]
    return Channel(
        number=number,
        name=name or f"测试频道{number}",
        category=category,
        enabled=enabled,
        sources=list(sources),
        official_page=None,
    )


def build_controller(
    tmp_path: Path,
    channels: list[Channel],
    *,
    settings: Settings | None = None,
    clock: FakeClock | None = None,
    player: FakePlayer | None = None,
    background_saves: bool = False,
    start: bool = False,
):
    store = ConfigStore(
        user_config_dir=tmp_path / "config",
        package_config_dir=tmp_path / "package",
        logger=quiet_logger(),
    )
    store.ensure_dirs()
    settings = settings or Settings()
    store.save_settings(settings)
    store.save_channels(channels)
    player = player or FakePlayer()
    clock = clock or FakeClock()
    manager = ChannelManager(channels, logger=quiet_logger())
    controller = AppController(
        manager,
        store,
        settings,
        player,
        background_saves=background_saves,
        clock=clock,
        logger=quiet_logger(),
    )
    recorder = SignalRecorder(controller)
    return controller, player, clock, store, recorder


def start_and_play(controller: AppController, player: FakePlayer):
    controller.start()
    assert player.loads, "controller did not start loading a channel"
    player.start_playing()
