"""Application controller: input state machine, switching and recovery.

The controller is independent of concrete widgets.  It talks to the UI via Qt
signals, to a :class:`~minttv.player.base.PlayerBase` backend and to the
:class:`~minttv.channels.manager.ChannelManager`.  Timeouts go through a small
clock abstraction so automated tests can use a virtual clock.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import sys
import time
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Qt, Signal, Slot

from minttv.channels.channel import Channel
from minttv.channels.manager import ChannelManager
from minttv.channels.official_catalog import CCTV_BACKUPS
from minttv.core.logger import safe_text, sanitize_url
from minttv.core.settings import ConfigStore, Settings
from minttv.core.preload import PreloadPolicy, SystemMonitor
from minttv.input.actions import Action, ActionType
from minttv.player.base import PlayerBase

STATE_IDLE = "idle"
STATE_LOADING = "loading"
STATE_PLAYING = "playing"
STATE_FAILED = "failed"
STATE_WEB = "web"

STATUS_FAILED = "频道暂不可用，按 R 重试或按上下键换台"
STATUS_PROGRAMME_UNAVAILABLE = "本时段暂无法播放，请换台或稍后按 R 重试"
STATUS_NO_PREVIOUS = "暂无上一频道"
STATUS_PAUSE_UNSUPPORTED = "当前直播源不支持暂停"
STATUS_PAUSED = "已暂停"
STATUS_RESUMED = "继续播放"
STATUS_BUFFERING = "缓冲中…"
# A stalled first player must not consume the full browser timeout ahead
# of a working second player. Healthy preloads still promote immediately.
_PRIMARY_WEB_TIMEOUT_MS = 18000


class TimerHandle:
    def cancel(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class _QtTimerHandle(TimerHandle):
    def __init__(self, timer: QTimer) -> None:
        self._timer = timer

    def cancel(self) -> None:
        timer = self._timer
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except RuntimeError:
                pass
            self._timer = None  # type: ignore[assignment]


class QtClock:
    """Default clock backed by single-shot QTimers on the GUI thread."""

    def __init__(self, parent: QObject | None = None) -> None:
        self._parent = parent

    @property
    def now(self) -> int:
        return time.monotonic_ns() // 1_000_000

    def schedule(self, delay_ms: int, callback: Callable[[], None]) -> TimerHandle:
        timer = QTimer(self._parent)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(max(0, int(delay_ms)))
        timer.timeout.connect(callback)
        timer.start()
        return _QtTimerHandle(timer)


class AppController(QObject):
    # UI-facing signals
    channel_info = Signal(object)            # Channel
    channel_activated = Signal(object)       # Channel (first frame played)
    status_message = Signal(str, int)        # channel status, 0 = persistent
    playback_notice = Signal(str, int)       # pause/resume, separate from tuning
    volume_osd = Signal(int, bool)           # volume, muted
    numeric_input_changed = Signal(str)      # "" hides the numeric input
    menu_visibility_changed = Signal(bool)
    menu_selection_changed = Signal(int)
    playback_state_changed = Signal(str)
    switch_started = Signal()
    guide_required = Signal(str)
    channels_changed = Signal()
    escape_requested = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        manager: ChannelManager,
        store: ConfigStore,
        settings: Settings,
        player: PlayerBase,
        *,
        browser=None,
        background_saves: bool = False,
        clock: QtClock | object | None = None,
        logger: logging.Logger | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.store = store
        # GUI writes must never hold a new frame behind a disk flush. Keep
        # synchronous persistence available to non-GUI controller clients.
        self._writer = (ThreadPoolExecutor(max_workers=1, thread_name_prefix="minttv-settings")
                        if background_saves else None)
        self._pending_save = None
        self.settings = settings
        self.player = player
        self.browser = browser
        self._web_request: int | None = None
        self._web_url: str | None = None
        if browser is not None:
            browser.ready.connect(self._official_ready)
            browser.closed.connect(self._official_closed)
            browser.failed.connect(self._official_failed)
            if hasattr(browser, "programme_unavailable"):
                browser.programme_unavailable.connect(lambda request: self._official_failed(request, programme=True))
            browser.action.connect(self.handle_action)
            if hasattr(browser, "buffering_changed"):
                browser.buffering_changed.connect(self._on_buffering_changed)
        self.clock = clock or QtClock(self)
        self.logger = logger or logging.getLogger("minttv.controller")

        # Loaded persisted snapshot, used when remember_* is disabled.
        self._loaded_last_channel = settings.last_channel
        self._loaded_volume = settings.volume
        self._loaded_muted = settings.muted

        self.state = STATE_IDLE
        self.target_channel: Channel | None = None
        self.is_paused = False
        self._buffering = False
        self._started = False
        self._switch_time = None
        self._last_key_tune = None
        self._rapid_tunes = 0
        self._tune_timer = None
        self._shutdown = False

        self.preload = PreloadPolicy()
        self.monitor = SystemMonitor()
        self._resource_timer = QTimer(self, interval=1000, timerType=Qt.TimerType.PreciseTimer)
        self._resource_timer.timeout.connect(self._sample_resources)
        self._prediction_timer = None
        self._foreground_only = False
        self._last_drops = self._next_stats = 0
        self._planned: tuple[int, ...] = ()
        self._route_count = 0
        self._predicted: set[int] = set()

        # Numeric input / channel menu modes
        self.numeric_digits = ""
        self.menu_open = False
        self.menu_channels: list[Channel] = []
        self.menu_index = 0

        # Request/timer state
        self._request_counter = 0
        self._current_request_id = 0
        self._source_index = 0
        self._attempt = 0
        self._had_success_for_target = False
        self._software_hwdec_active = False
        self._applied_hwdec = settings.hardware_decoding

        self._load_timer: TimerHandle | None = None
        self._retry_timer: TimerHandle | None = None
        self._neighbour_timer: TimerHandle | None = None
        self._neighbours_suspended = False
        self._numeric_timer: TimerHandle | None = None
        self._menu_timer: TimerHandle | None = None
        self._numeric_token = 0
        self._menu_token = 0
        self._retry_token = 0

        # Startup fallback queue
        self._startup_fallbacks: list[int] = []
        self._startup_tried: set[int] = set()

        self.player.playback_started.connect(self._on_playback_started)
        self.player.load_failed.connect(self._on_load_failed)
        self.player.end_of_file.connect(self._on_end_of_file)
        self.player.buffering_changed.connect(self._on_buffering_changed)
        if hasattr(self.player, "standby_loaded"):
            self.player.standby_loaded.connect(lambda ms: self.preload.observe_cost("mpv", ms))
        if hasattr(browser, "standby_loaded"):
            browser.standby_loaded.connect(lambda ms: self.preload.observe_cost("official", ms))
        if hasattr(self.player, "standby_failed"):
            self.player.standby_failed.connect(self._native_standby_failed)
        if hasattr(browser, "standby_failed"):
            browser.standby_failed.connect(self._web_standby_failed)

    def _native_standby_failed(self, number):
        channel = self.manager.get(number)
        if channel and len(channel.sources) == 1 and not self.manager.official_url(channel):
            self.manager.temporarily_skip(number)

    def _web_standby_failed(self, url):
        if url in CCTV_BACKUPS:
            # The viewer can still tune the same number via its second site.
            return
        for number, page in self.manager.official_pages.items():
            if page == url:
                self.manager.temporarily_skip(number)
                break

    # -- properties ------------------------------------------------------
    @property
    def current_channel(self) -> Channel | None:
        number = self.manager.current_number
        if number is None:
            return None
        return self.manager.get(number)

    @property
    def previous_channel(self) -> Channel | None:
        number = self.manager.previous_number
        if number is None:
            return None
        return self.manager.get(number)

    @property
    def current_request_id(self) -> int:
        return self._current_request_id

    @property
    def numeric_input_active(self) -> bool:
        return bool(self.numeric_digits)

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        if self._started or self._shutdown:
            return
        self._started = True
        if isinstance(self.clock, QtClock):
            self._sample_resources()
            self._resource_timer.start()
        # Apply persisted audio and decoding preferences before the first load.
        self.player.set_volume(self.settings.volume)
        self.player.set_muted(self.settings.muted)
        self.player.set_hardware_decoding(self.settings.hardware_decoding)
        self._applied_hwdec = self.settings.hardware_decoding
        self._software_hwdec_active = False

        if not self.manager.has_playable_channels():
            self._show_no_channels_guide()
            return

        candidates: list[int] = []
        if self.settings.remember_channel:
            candidates.append(self.settings.last_channel)
        candidates.append(self.settings.default_channel)
        # "首个可用频道" fallback: try the playable channels in ascending
        # order when both last and default channels are unavailable/dead.
        tunable = self.manager.playable_channels()
        candidates.extend(c.number for c in tunable if c.has_playable_source)
        candidates.extend(c.number for c in tunable if not c.has_playable_source)
        candidates = list(dict.fromkeys(candidates))

        self._startup_tried = set()
        for index, number in enumerate(candidates):
            channel = self.manager.get(number)
            if (
                channel is None
                or not self.manager.is_tunable(channel)
                or number in self._startup_tried
            ):
                continue
            remaining = [
                n
                for n in candidates[index + 1 :]
                if n not in self._startup_tried and n != number
            ]
            self._begin_switch(channel, startup_fallbacks=remaining)
            return
        # All candidates were invalid/disabled; pick any remaining playable.
        channel = self.manager.first_playable()
        if channel is not None:
            self._begin_switch(channel, startup_fallbacks=[])
        else:
            self._show_no_channels_guide()

    def _no_channels_guide_text(self) -> str:
        path = self.store.channels_path
        launcher = "MintTV.exe" if sys.platform == "win32" else "bash run.sh"
        if sys.platform == "darwin":
            launcher = "/Applications/MintTV.app/Contents/MacOS/MintTV"
        return (
            "当前没有可播放的直播源\n\n"
            f"配置文件：{path}\n\n"
            "导入 M3U 直播列表：\n"
            f"{launcher} --import-playlist <文件.m3u>\n\n"
            "也可以编辑 channels.json 的 sources 字段后重新启动。\n"
            "按 Esc 返回窗口，再按一次退出。也可按 Ctrl+Q 退出。"
        )

    def _show_no_channels_guide(self) -> None:
        self.state = STATE_FAILED if self.manager.playable_channels() else STATE_IDLE
        self.playback_state_changed.emit(self.state)
        self.guide_required.emit(self._no_channels_guide_text())

    # -- timers ----------------------------------------------------------
    def _cancel_timer(self, name: str) -> None:
        handle: TimerHandle | None = getattr(self, name, None)
        if handle is not None:
            try:
                handle.cancel()
            except Exception:
                pass
            setattr(self, name, None)

    def _cancel_all_channel_timers(self) -> None:
        self._cancel_timer("_tune_timer")
        self._cancel_timer("_load_timer")
        self._cancel_timer("_retry_timer")
        self._cancel_timer("_neighbour_timer")
        self._neighbours_suspended = self._foreground_only = False

    def _invalidate_request(self) -> int:
        """Advance the request id so all callbacks from earlier attempts are stale."""
        self._request_counter += 1
        self._current_request_id = self._request_counter
        return self._current_request_id

    # -- channel switching ----------------------------------------------
    def _window_channels(self):
        """Target, forward neighbour, return neighbour and an optional lookahead."""
        target = self.target_channel
        forward, back = self.manager.next_playable, self.manager.previous_playable
        if self.preload.direction <= 0:
            forward, back = back, forward
        near = forward(target.number)
        other = back(target.number)
        items = {item.number: item for item in (target, near, other) if item is not None}
        if self._foreground_only:
            return (target,)
        extra_backend = None
        if (len(items) == 3 and self.preload.interval is not None
                and self.state in (STATE_PLAYING, STATE_WEB)
                and not (self._buffering or self.is_paused or self._neighbours_suspended)):
            extra = forward(near.number)
            if extra is not None and extra.number not in items:
                extra_backend = "mpv" if extra.has_playable_source else "official"
                items[extra.number] = extra
        return tuple(items.values())[:self.preload.budget(self.clock.now, extra_backend)]

    def _refresh_window(self):
        if (self._shutdown or not self.target_channel or self.state in (STATE_IDLE, STATE_FAILED)):
            return
        if tuple(item.number for item in self._window_channels()) != self._planned:
            self._prepare_window(web_fallback=self._web_request is not None)

    def _reset_direction(self):
        self._cancel_timer("_prediction_timer")
        self.preload.step(0, self.clock.now, warm=False)
        self._refresh_window()

    def _prepare_window(self, *, web_fallback=False):
        channel = self.target_channel
        if channel is None or self._shutdown:
            return
        number = channel.number
        media, pages = {}, {}
        items = self._window_channels()
        self._planned = tuple(item.number for item in items)
        for item in items:
            defer = self._neighbours_suspended and item.number != number
            if item.has_playable_source and not (web_fallback and item.number == number):
                if not defer or self.player.can_promote(item.number):
                    media[item.number] = tuple(item.sources)
            else:
                # Keep a live fallback in its existing slot across load,
                # catalogue and directional window changes.
                url = (self._web_url if web_fallback and item.number == number
                       else self.manager.official_url(item))
                if url and (not defer or (hasattr(self.browser, "can_promote") and self.browser.can_promote(url))):
                    pages[item.number] = url
        self._route_count = len(media) + len(pages)
        self._predicted.intersection_update(media.keys() | pages.keys())
        self._predicted.discard(number)
        if len(items) == 4:
            self._predicted.add(items[-1].number)
        self.logger.info("Tuning window target=%s native=%s web=%s", number, list(media), list(pages))
        self.player.prepare(number, media)
        if hasattr(self.browser, "prepare"):
            self.browser.prepare(pages.get(number), tuple(pages.values()))

    def _drops(self) -> int:
        backend = self.browser if self._web_request is not None else self.player
        return getattr(backend, "dropped_frames", 0)

    def _sample_resources(self):
        if self._shutdown:
            return
        now = self.clock.now
        count = self._drops()
        playing = self.state in (STATE_WEB, STATE_PLAYING) and not self.is_paused
        drops = max(0, count - self._last_drops) if playing else 0
        self._last_drops = count
        before = self._planned
        self.preload.sample(now, self.monitor.sample(), drops)
        self._refresh_window()
        if self._planned != before or now >= self._next_stats:
            self._log_performance()

    def _log_performance(self):
        now = self.clock.now
        policy = self.preload
        load = policy.load
        self.logger.info(
            "Playback stats streams=%d warm=%d/%d hit_pct=%.1f predicted_hits=%d "
            "cpu_pct=%s available_MiB=%s free_pct=%s buffer_events=%d buffer_ms=%d drops=%d",
            self._route_count, policy.hits, policy.switches, policy.hits * 100 / max(1, policy.switches),
            policy.predicted_hits, round(load.cpu_percent, 1) if load.cpu_percent is not None else "unknown",
            load.available_kib // 1024 if load.available_kib is not None else "unknown",
            round(load.memory_percent, 1) if load.memory_percent is not None else "unknown",
            policy.buffer_events, policy.buffer_ms(now), policy.drops,
        )
        self._next_stats = now + 30000

    def _log_tune(self, channel, backend):
        self.preload.buffering(self.clock.now, False)
        self._last_drops = self._drops()
        if self._switch_time is not None:
            elapsed_ms = (time.monotonic() - self._switch_time) * 1000
            hit = self._switch_warm and backend == self._switch_backend
            if self._user_tune:
                self.preload.switches += 1
                self.preload.hits += int(hit)
                self.preload.predicted_hits += int(hit and self._switch_predicted)
            if not self._switch_prepared:
                self.preload.observe_cost(backend, self.clock.now - self._switch_at)
            self.logger.info("Tune ready channel=%s backend=%s elapsed_ms=%.1f warm=%d predicted=%d",
                             channel.number, backend, elapsed_ms, hit, self._switch_predicted)
            self._switch_time = None
        self._refresh_window()
        self._log_performance()

    def _begin_switch(
        self,
        channel: Channel,
        *,
        startup_fallbacks: list[int] | None = None,
        direction: int = 0,
    ) -> None:
        if self._shutdown:
            return
        if startup_fallbacks is None:
            self._startup_fallbacks = []
            self._startup_tried = set()
        else:
            self._startup_fallbacks = list(startup_fallbacks)
            self._startup_tried.add(channel.number)
        self._switch_time = time.monotonic()
        backend = self.player if channel.sources else self.browser
        key = channel.number if channel.sources else self.manager.official_url(channel)
        if hasattr(backend, "prime"):
            backend.prime(key)
        self._user_tune = startup_fallbacks is None
        self._switch_backend = "mpv" if channel.sources else "official"
        self._switch_predicted = channel.number in self._predicted
        self._switch_prepared = hasattr(backend, "prepared") and backend.prepared(key)
        self._switch_warm = hasattr(backend, "can_promote") and backend.can_promote(key)
        self._switch_at = self.clock.now
        self.preload.buffering(self.clock.now, False)
        self.preload.step(direction, self._switch_at, warm=self._switch_warm)
        self._cancel_timer("_prediction_timer")
        if self.preload.interval is not None:
            self._prediction_timer = self.clock.schedule(self.preload.IDLE_MS, self._reset_direction)
        rapid = (startup_fallbacks is None and self._last_key_tune is not None
                 and self._switch_time - self._last_key_tune < 0.16)
        self._rapid_tunes = self._rapid_tunes + 1 if rapid else 0
        self._last_key_tune = self._switch_time if startup_fallbacks is None else None
        self.logger.info(
            "Switching to channel %s (%s)",
            channel.number,
            channel.name,
        )
        self.channel_info.emit(channel)
        self.switch_started.emit()
        if channel.sources or self.manager.official_url(channel) is None:
            self._stop_official()
        self._cancel_all_channel_timers()
        self._clear_numeric()
        self._close_menu()
        self.target_channel = channel
        self._source_index = 0
        self._attempt = 0
        self._had_success_for_target = bool(
            self.current_channel is not None
            and self.current_channel.number == channel.number
            and self.state == STATE_PLAYING
        )
        self.state = STATE_LOADING
        self.is_paused = False
        self._buffering = False
        self._set_hwdec(self.settings.hardware_decoding)
        self.player.leave()
        self.playback_state_changed.emit(STATE_LOADING)
        self.status_message.emit("正在加载…", 0)
        self._prepare_window()
        if channel.sources and hasattr(self.player, "prepared_source"):
            prepared = self.player.prepared_source(channel.number)
            if prepared in channel.sources:
                self._source_index = channel.sources.index(prepared)
        if rapid and hasattr(backend, "prepared"):
            prepared = backend.prepared(key)
            if not prepared or self._rapid_tunes >= 2:
                # Honour every key for the displayed number. After two quick
                # changes, settle on the final stream before moving audio:
                # the sound server can otherwise still be switching sinks
                # after dozens of queued promotions.
                self._web_request = None
                token = self._invalidate_request()
                self._tune_timer = self.clock.schedule(
                    55 if prepared else 90, lambda: self._finish_switch(channel, token)
                )
                return
        self._finish_switch(channel, self._current_request_id)

    def _finish_switch(self, channel, token):
        if self._shutdown or token != self._current_request_id or self.target_channel is not channel:
            return
        self._tune_timer = None
        if channel.sources:
            self._try_load_source()
        else:
            self._open_official(channel)

    def _open_official(self, channel: Channel, *, backup: str | None = None) -> bool:
        url = backup or self.manager.official_url(channel)
        if self.browser is None or url is None:
            return False
        self._web_url = url
        if channel.sources or backup:
            self._prepare_window(web_fallback=True)
        self._web_request = self._invalidate_request()
        if url in CCTV_BACKUPS:
            request = self._web_request
            self._load_timer = self.clock.schedule(
                _PRIMARY_WEB_TIMEOUT_MS, lambda: self._official_failed(request)
            )
        self.status_message.emit("正在尝试备用直播…" if backup else "正在换台…", 0)
        self.browser.set_volume(self.settings.volume, self.settings.muted)
        self.browser.open(url, self._web_request)
        return True

    def _stop_official(self) -> None:
        if self._web_request is not None:
            self._cancel_timer("_load_timer")
            self._web_request = None
            self._web_url = None
            self.browser.stop()

    def _official_ready(self, request: int) -> None:
        channel = self.target_channel
        if request != self._web_request or channel is None:
            return
        self._cancel_timer("_load_timer")
        self.state = STATE_WEB
        self._buffering = False
        self._schedule_neighbours(request, suspend=False)
        self._log_tune(channel, "official")
        self.manager.commit_success(channel)
        if self.settings.remember_channel:
            self.settings.last_channel = channel.number
            self._persist_settings()
        self.channel_activated.emit(channel)
        self.logger.info("Official channel %s playing (fullscreen and audio stream ready)", channel.number)
        self._startup_fallbacks = []
        self._startup_tried.clear()
        self.playback_state_changed.emit(STATE_WEB)
        self.status_message.emit("", 0)

    def _official_closed(self, request: int) -> None:
        if request != self._web_request:
            return
        self._cancel_timer("_load_timer")
        self._web_request = None
        self._web_url = None
        self.state = STATE_IDLE
        self.playback_state_changed.emit(STATE_IDLE)
        self.status_message.emit("按频道号和回车重新选台", self.settings.osd_timeout_ms)

    def _official_failed(self, request: int, *, programme: bool = False) -> None:
        if self._shutdown or request != self._web_request:
            return
        self._cancel_timer("_load_timer")
        backup = CCTV_BACKUPS.get(self._web_url)
        self._web_request = None
        self._web_url = None
        if backup and self.target_channel:
            self.logger.warning("Trying CCTV website for channel %s", self.target_channel.number)
            self._switch_warm = self._switch_prepared = False
            self._buffering = False
            self.preload.buffering(self.clock.now, False)
            if self.state != STATE_LOADING:
                self.state = STATE_LOADING
                self.playback_state_changed.emit(STATE_LOADING)
            if self._open_official(self.target_channel, backup=backup):
                return
        self._fail_target(STATUS_PROGRAMME_UNAVAILABLE if programme else STATUS_FAILED)

    def _set_hwdec(self, mode: str) -> None:
        if mode == self._applied_hwdec:
            return
        self.player.set_hardware_decoding(mode)
        self._applied_hwdec = mode
        if mode == "no" and self.settings.hardware_decoding != "no":
            self._software_hwdec_active = True
            self.logger.info("Hardware decoding failed; falling back to software decoding")
        else:
            self._software_hwdec_active = False

    def _try_load_source(self) -> None:
        if self._shutdown or self.target_channel is None:
            return
        channel = self.target_channel
        if not channel.sources or self._source_index >= len(channel.sources):
            self._fail_target()
            return
        self._cancel_timer("_load_timer")
        self._cancel_timer("_retry_timer")
        source = channel.sources[self._source_index]
        request_id = self._invalidate_request()

        desired_hwdec = self.settings.hardware_decoding
        if self._attempt > 0 and desired_hwdec != "no":
            desired_hwdec = "no"
        self._set_hwdec(desired_hwdec)

        self.logger.info(
            "Loading channel %s source %d/%d attempt %d url=%s",
            channel.number,
            self._source_index + 1,
            len(channel.sources),
            self._attempt,
            sanitize_url(source),
        )
        timeout_ms = max(1, int(self.settings.load_timeout_ms))
        self._load_timer = self.clock.schedule(  # type: ignore[union-attr]
            timeout_ms, lambda req=request_id: self._on_load_timeout(req)
        )
        # A warmed neighbour can complete synchronously, cancelling this timer.
        self.player.load(source, request_id)

    def _on_load_timeout(self, request_id: int) -> None:
        if self._shutdown or request_id != self._current_request_id:
            self.logger.debug("Ignoring stale load timeout req=%s", request_id)
            return
        self._load_timer = None
        self.logger.warning(
            "Load timeout channel=%s req=%s",
            self.target_channel.number if self.target_channel else None,
            request_id,
        )
        try:
            self.player.stop()
        except Exception:
            pass
        self._handle_source_failure("timeout")

    def _on_playback_started(self, request_id: int) -> None:
        if self._shutdown or request_id != self._current_request_id:
            self.logger.debug(
                "Ignoring stale playback_started req=%s current=%s",
                request_id,
                self._current_request_id,
            )
            return
        channel = self.target_channel
        if channel is None:
            return
        self._cancel_all_channel_timers()
        self._attempt = 0
        self._buffering = False
        self.is_paused = False
        self.state = STATE_PLAYING
        self._log_tune(channel, "mpv")
        first_success = not self._had_success_for_target
        if first_success:
            self.manager.commit_success(channel)
            self._had_success_for_target = True
            self.logger.info(
                "Channel %s playing (success)", channel.number
            )
            if self.settings.remember_channel:
                self.settings.last_channel = channel.number
                self._persist_settings()
            self.channel_activated.emit(channel)
        else:
            self.logger.info("Channel %s resumed after reload/retry", channel.number)
        self._startup_fallbacks = []
        self._startup_tried = set()
        self.playback_state_changed.emit(STATE_PLAYING)
        self.status_message.emit("", 0)

    def _on_load_failed(self, request_id: int, detail: str) -> None:
        if self._shutdown or request_id != self._current_request_id:
            self.logger.debug("Ignoring stale load_failed req=%s", request_id)
            return
        self._cancel_timer("_load_timer")
        self.logger.warning(
            "Load failed channel=%s req=%s detail=%s",
            self.target_channel.number if self.target_channel else None,
            request_id,
            safe_text(detail),
        )
        try:
            self.player.stop()
        except Exception:
            pass
        if detail == "no audio output" and self.target_channel is not None:
            if (self._source_index + 1 < len(self.target_channel.sources)
                    or self.manager.official_url(self.target_channel)):
                self._attempt = self.settings.reconnect_attempts
        self._handle_source_failure("error")

    def _on_end_of_file(self, request_id: int) -> None:
        if self._shutdown or request_id != self._current_request_id:
            self.logger.debug("Ignoring stale end_of_file req=%s", request_id)
            return
        self._cancel_timer("_load_timer")
        self.logger.warning(
            "Stream ended channel=%s req=%s; reconnecting",
            self.target_channel.number if self.target_channel else None,
            request_id,
        )
        try:
            self.player.stop()
        except Exception:
            pass
        self._handle_source_failure("eof")

    def _on_buffering_changed(self, request_id: int, buffering: bool) -> None:
        if self._shutdown or request_id != self._current_request_id:
            return
        if bool(buffering) == self._buffering:
            return
        self._buffering = bool(buffering)
        playing = self.state in (STATE_PLAYING, STATE_WEB)
        # A native player's initial fill is expected. A web request marked
        # buffering here is a previously playing stream that lost its audio.
        if playing or request_id == self._web_request:
            self.preload.buffering(self.clock.now, self._buffering)
            self._schedule_neighbours(request_id, suspend=self._buffering)
            self._refresh_window()
        if playing:
            self.status_message.emit(STATUS_BUFFERING if buffering else "", 0)
            self._log_performance()

    def _schedule_neighbours(self, request: int, *, suspend: bool) -> None:
        self._cancel_timer("_neighbour_timer")
        if not suspend and not self._neighbours_suspended:
            return

        def apply(foreground_only=False):
            if self._shutdown or request != self._current_request_id or self._buffering != suspend:
                return
            self._neighbour_timer = None
            self._neighbours_suspended = suspend
            self._foreground_only = foreground_only
            self._prepare_window(web_fallback=request == self._web_request)
            self._log_performance()
            if suspend and not foreground_only:
                # First cancel cold starts. If playback still hasn't recovered
                # after six seconds, give it the whole connection.
                self._neighbour_timer = self.clock.schedule(3000, lambda: apply(True))

        self._neighbour_timer = self.clock.schedule(3000 if suspend else self.preload.RECOVER_MS, apply)

    def _format_delay(self, delay_ms: int) -> str:
        if delay_ms >= 1000:
            seconds = delay_ms / 1000
            if abs(seconds - round(seconds)) < 0.05:
                return f"{int(round(seconds))} 秒"
            return f"{seconds:.1f} 秒"
        return f"{delay_ms} 毫秒"

    def _handle_source_failure(self, reason: str) -> None:
        if self._shutdown or self.target_channel is None:
            return
        was_playing = self.state == STATE_PLAYING
        self.state = STATE_LOADING
        self.is_paused = False
        if was_playing:
            self.playback_state_changed.emit(STATE_LOADING)
        channel = self.target_channel
        attempts = max(0, int(self.settings.reconnect_attempts))
        delays = list(self.settings.retry_delays_ms or [2000, 5000, 10000])
        if self._attempt < attempts:
            index = min(self._attempt, len(delays) - 1)
            delay = max(0, int(delays[index]))
            self._attempt += 1
            self._invalidate_request()
            self._retry_token += 1
            token = self._retry_token
            self._cancel_timer("_retry_timer")
            prefix = "播放中断" if was_playing else "加载失败"
            self.logger.info(
                "Retrying channel=%s source=%d attempt=%d/%d in %dms (%s)",
                channel.number,
                self._source_index + 1,
                self._attempt,
                attempts,
                delay,
                reason,
            )
            self.status_message.emit(
                f"{prefix}，{self._format_delay(delay)}后重试"
                f"（{self._attempt}/{attempts}）…",
                0,
            )
            self._retry_timer = self.clock.schedule(  # type: ignore[union-attr]
                delay, lambda t=token: self._on_retry_timer(t)
            )
            return
        if self._source_index + 1 < len(channel.sources):
            self._source_index += 1
            self._attempt = 0
            self.logger.info(
                "Source failed for channel=%s; trying backup source %d",
                channel.number,
                self._source_index + 1,
            )
            self.status_message.emit("主源失败，正在尝试备用源…", 0)
            self._try_load_source()
            return
        if not self._open_official(channel):
            self._fail_target()

    def _on_retry_timer(self, token: int) -> None:
        if self._shutdown or token != self._retry_token:
            self.logger.debug("Ignoring stale retry timer token=%s", token)
            return
        self._retry_timer = None
        self._try_load_source()

    def _fail_target(self, message: str = STATUS_FAILED) -> None:
        if self.target_channel is not None:
            self.manager.temporarily_skip(self.target_channel.number)
        # During startup only, silently fall back to the next configured
        # candidate (last → default → first playable).
        while self._startup_fallbacks:
            next_number = self._startup_fallbacks.pop(0)
            if next_number in self._startup_tried:
                continue
            next_channel = self.manager.get(next_number)
            if next_channel is None or not self.manager.is_tunable(next_channel):
                continue
            remaining = list(self._startup_fallbacks)
            self.logger.info(
                "Startup channel failed; falling back to channel %s",
                next_number,
            )
            self._begin_switch(next_channel, startup_fallbacks=remaining)
            return
        self._cancel_all_channel_timers()
        self._invalidate_request()
        self.state = STATE_FAILED
        self.preload.buffering(self.clock.now, False)
        self.is_paused = False
        self._buffering = False
        self.logger.warning(
            "All sources failed for channel=%s",
            self.target_channel.number if self.target_channel else None,
        )
        try:
            self.player.stop()
        except Exception:
            pass
        self.playback_state_changed.emit(STATE_FAILED)
        self.status_message.emit(message, 0)

    # -- channel selection / cycling ------------------------------------
    def _switch_by_number(self, number: int) -> bool:
        channel = self.manager.get(number)
        if channel is None:
            self.logger.info("Channel number %s does not exist", number)
            self.status_message.emit(f"{number} 台不存在", self.settings.osd_timeout_ms)
            return False
        if not self.manager.is_tunable(channel):
            self.logger.info("Channel %s has no usable source", number)
            self.status_message.emit(f"{number} 台暂不可用", self.settings.osd_timeout_ms)
            return False
        if (
            self.state == STATE_PLAYING
            and self.current_channel is not None
            and self.current_channel.number == channel.number
        ):
            self._reset_direction()
            self.channel_info.emit(channel)
            return True
        if self.state == STATE_WEB and self.target_channel == channel:
            self._reset_direction()
            self.channel_info.emit(channel)
            return True
        self._begin_switch(channel)
        return True

    def switch_to_channel(self, number: int) -> bool:
        """Public helper used by tests and startup/import flows."""
        if self._shutdown:
            return False
        return self._switch_by_number(number)

    def _cycle_channel(self, direction: int) -> None:
        if not self.manager.has_playable_channels():
            self._show_no_channels_guide()
            return
        base_number: int | None = None
        if self.target_channel is not None:
            base_number = self.target_channel.number
        elif self.current_channel is not None:
            base_number = self.current_channel.number
        if direction > 0:
            target = self.manager.next_playable(base_number)
        else:
            target = self.manager.previous_playable(base_number)
        if target is None:
            self._show_no_channels_guide()
            return
        if (
            self.state in (STATE_PLAYING, STATE_WEB)
            and self.current_channel is not None
            and target.number == self.current_channel.number
        ):
            self.channel_info.emit(target)
            return
        self._begin_switch(target, direction=direction)

    def next_channel(self) -> None:
        if not self._shutdown:
            self._cycle_channel(+1)

    def prev_channel(self) -> None:
        if not self._shutdown:
            self._cycle_channel(-1)

    def _switch_previous(self) -> None:
        previous = self.manager.previous_number
        if previous is None:
            self.status_message.emit(STATUS_NO_PREVIOUS, self.settings.osd_timeout_ms)
            return
        channel = self.manager.get(previous)
        if channel is None or not self.manager.is_tunable(channel):
            self.status_message.emit(f"{previous} 台暂不可用", self.settings.osd_timeout_ms)
            return
        if (
            self.state == STATE_PLAYING
            and self.current_channel is not None
            and self.current_channel.number == channel.number
        ):
            self.channel_info.emit(channel)
            return
        self._begin_switch(channel)

    # -- reload / pause / volume ----------------------------------------
    def reload_current(self) -> None:
        if self._shutdown:
            return
        channel = self.target_channel or self.current_channel
        if channel is None:
            first = self.manager.first_playable()
            if first is not None:
                self._begin_switch(first)
            else:
                self._show_no_channels_guide()
            return
        if not self.manager.is_tunable(channel):
            self.status_message.emit(f"{channel.number} 台暂不可用", self.settings.osd_timeout_ms)
            return
        if self._web_request is not None or not channel.sources:
            if hasattr(self.browser, "invalidate"):
                self.browser.invalidate(self._web_url if self._web_request is not None
                                        else self.manager.official_url(channel))
            self._begin_switch(channel)
            return
        self._cancel_all_channel_timers()
        self._startup_fallbacks = []
        self._startup_tried = set()
        self.target_channel = channel
        self._source_index = 0
        self._attempt = 0
        self._had_success_for_target = bool(
            self.current_channel is not None
            and self.current_channel.number == channel.number
        )
        self.state = STATE_LOADING
        self.is_paused = False
        self._buffering = False
        self._set_hwdec(self.settings.hardware_decoding)
        self.logger.info("Manual reconnect channel %s", channel.number)
        try:
            self.player.stop()
        except Exception:
            pass
        self.playback_state_changed.emit(STATE_LOADING)
        self.channel_info.emit(channel)
        self.status_message.emit("正在重连…", 0)
        self._try_load_source()

    def toggle_pause(self) -> None:
        if self._shutdown:
            return
        if self.state != STATE_PLAYING:
            self.playback_notice.emit("当前未在播放", 1500)
            return
        result = self.player.toggle_pause()
        if result is None:
            self.playback_notice.emit(
                STATUS_PAUSE_UNSUPPORTED, self.settings.osd_timeout_ms
            )
            return
        self.is_paused = bool(result)
        self.playback_notice.emit(
            STATUS_PAUSED if self.is_paused else STATUS_RESUMED,
            self.settings.osd_timeout_ms,
        )

    def _adjust_volume(self, delta: int) -> None:
        old_volume = self.settings.volume
        old_muted = self.settings.muted
        new_volume = max(0, min(100, old_volume + delta))
        if new_volume == old_volume and not old_muted:
            self.volume_osd.emit(new_volume, False)
            return
        self.settings.volume = new_volume
        if delta != 0:
            self.settings.muted = False
        self.player.set_volume(new_volume)
        if old_muted != self.settings.muted:
            self.player.set_muted(self.settings.muted)
        if self.browser is not None:
            self.browser.set_volume(new_volume, self.settings.muted)
        if self.settings.remember_volume and (
            new_volume != old_volume or old_muted != self.settings.muted
        ):
            self._persist_settings()
        self.volume_osd.emit(new_volume, self.settings.muted)

    def toggle_mute(self) -> None:
        self.settings.muted = not self.settings.muted
        self.player.set_muted(self.settings.muted)
        if self.browser is not None:
            self.browser.set_volume(self.settings.volume, self.settings.muted)
        if self.settings.remember_volume:
            self._persist_settings()
        self.volume_osd.emit(self.settings.volume, self.settings.muted)

    # -- numeric input ---------------------------------------------------
    def _clear_numeric(self) -> None:
        had = bool(self.numeric_digits)
        self.numeric_digits = ""
        self._cancel_timer("_numeric_timer")
        self._numeric_token += 1
        if had:
            self.numeric_input_changed.emit("")

    def _schedule_numeric_timeout(self) -> None:
        self._cancel_timer("_numeric_timer")
        self._numeric_token += 1
        token = self._numeric_token
        delay = max(1, int(self.settings.numeric_input_timeout_ms))
        self._numeric_timer = self.clock.schedule(  # type: ignore[union-attr]
            delay, lambda t=token: self._on_numeric_timeout(t)
        )

    def _handle_digit(self, digit: int) -> None:
        if len(self.numeric_digits) >= 4:
            return
        self.numeric_digits += str(int(digit))
        self.numeric_input_changed.emit(self.numeric_digits)
        self._schedule_numeric_timeout()

    def _on_numeric_timeout(self, token: int) -> None:
        if self._shutdown or token != self._numeric_token:
            return
        self._numeric_timer = None
        if not self.numeric_digits:
            return
        self._commit_numeric()

    def _backspace_numeric(self) -> None:
        if not self.numeric_digits:
            return
        if len(self.numeric_digits) == 1:
            self._clear_numeric()
            return
        self.numeric_digits = self.numeric_digits[:-1]
        self.numeric_input_changed.emit(self.numeric_digits)
        self._schedule_numeric_timeout()

    def _commit_numeric(self) -> None:
        if not self.numeric_digits:
            return
        number = int(self.numeric_digits)
        self._clear_numeric()
        if self.menu_open:
            self._close_menu()
        self._switch_by_number(number)

    # -- channel menu ----------------------------------------------------
    def _touch_menu_timer(self) -> None:
        if not self.menu_open:
            return
        self._cancel_timer("_menu_timer")
        self._menu_token += 1
        token = self._menu_token
        delay = max(1, int(self.settings.channel_menu_timeout_ms))
        self._menu_timer = self.clock.schedule(  # type: ignore[union-attr]
            delay, lambda t=token: self._on_menu_timeout(t)
        )

    def _on_menu_timeout(self, token: int) -> None:
        if self._shutdown or token != self._menu_token or not self.menu_open:
            return
        self._menu_timer = None
        self.logger.debug("Channel menu timed out")
        self._close_menu()

    def _open_menu(self) -> None:
        if not self.manager.has_playable_channels():
            self._show_no_channels_guide()
            return
        channels = self.manager.playable_channels()
        self.menu_channels = channels
        focus_number = None
        if self.state == STATE_PLAYING and self.current_channel is not None:
            focus_number = self.current_channel.number
        elif self.target_channel is not None:
            focus_number = self.target_channel.number
        elif self.current_channel is not None:
            focus_number = self.current_channel.number
        index = 0
        if focus_number is not None:
            for i, channel in enumerate(channels):
                if channel.number == focus_number:
                    index = i
                    break
        self.menu_index = index
        self.menu_open = True
        self.menu_visibility_changed.emit(True)
        self.menu_selection_changed.emit(self.menu_index)
        self._touch_menu_timer()

    def _close_menu(self) -> None:
        if not self.menu_open:
            return
        self.menu_open = False
        self.menu_channels = []
        self.menu_index = 0
        self._cancel_timer("_menu_timer")
        self._menu_token += 1
        self.menu_visibility_changed.emit(False)

    def _move_menu(self, delta: int) -> None:
        if not self.menu_open or not self.menu_channels:
            return
        self.menu_index = (self.menu_index + delta) % len(self.menu_channels)
        self.menu_selection_changed.emit(self.menu_index)
        self._touch_menu_timer()

    def _confirm_menu(self) -> None:
        if not self.menu_open or not self.menu_channels:
            self._close_menu()
            return
        channel = self.menu_channels[self.menu_index]
        self._close_menu()
        if self.manager.is_tunable(channel):
            if (
                self.state == STATE_PLAYING
                and self.current_channel is not None
                and self.current_channel.number == channel.number
            ):
                self.channel_info.emit(channel)
            elif self.state == STATE_WEB and self.target_channel == channel:
                self.channel_info.emit(channel)
            else:
                self._begin_switch(channel)
        else:
            self.status_message.emit(f"{channel.number} 台暂不可用", self.settings.osd_timeout_ms)

    # -- input dispatch --------------------------------------------------
    def handle_action(self, action: Action) -> None:
        if self._shutdown:
            return
        kind = action.type
        if kind is ActionType.QUIT:
            self._persist_settings()
            self.quit_requested.emit()
            return
        if kind is ActionType.ESCAPE:
            # Dismiss transient input before letting the window handle Esc.
            if self.numeric_digits or self.menu_open:
                self._clear_numeric()
                self._close_menu()
            else:
                self.escape_requested.emit()
            return
        if kind is ActionType.DIGIT:
            if action.digit is not None:
                self._handle_digit(action.digit)
        elif kind in (ActionType.CHANNEL_NEXT, ActionType.CHANNEL_PREVIOUS):
            direction = 1 if kind is ActionType.CHANNEL_NEXT else -1
            if self.menu_open and not action.page:
                self._move_menu(direction)
            else:
                if self.menu_open:
                    self._close_menu()
                self._clear_numeric()
                self._cycle_channel(direction)
        elif kind is ActionType.VOLUME_UP:
            self._adjust_volume(self.settings.volume_step)
        elif kind is ActionType.VOLUME_DOWN:
            self._adjust_volume(-self.settings.volume_step)
        elif kind is ActionType.CONFIRM:
            if self.numeric_digits:
                self._commit_numeric()
            elif self.menu_open:
                self._confirm_menu()
            else:
                self._open_menu()
        elif kind is ActionType.LAST_CHANNEL:
            if self.numeric_digits:
                self._backspace_numeric()
            else:
                if self.menu_open:
                    self._close_menu()
                self._switch_previous()
        elif kind is ActionType.MUTE:
            self.toggle_mute()
        elif kind is ActionType.PAUSE:
            self.toggle_pause()
        elif kind is ActionType.SHOW_INFO:
            channel = self.target_channel or self.current_channel
            if channel is not None:
                self.channel_info.emit(channel)
            else:
                self.status_message.emit(
                    "暂无频道信息", self.settings.osd_timeout_ms
                )
        elif kind is ActionType.RELOAD:
            self.reload_current()
        elif kind is ActionType.BACK:
            if self.numeric_digits:
                self._clear_numeric()
            elif self.menu_open:
                self._close_menu()
            elif self._web_request is not None and not getattr(self.browser, "embedded", False):
                request = self._web_request
                self.browser.stop()
                self._official_closed(request)
        if self.menu_open and not self._shutdown:
            self._touch_menu_timer()

    # -- persistence / shutdown -----------------------------------------
    def _persist_settings(self) -> None:
        try:
            data = self.settings.to_dict()
            if not self.settings.remember_channel:
                data["last_channel"] = self._loaded_last_channel
            if not self.settings.remember_volume:
                data["volume"] = self._loaded_volume
                data["muted"] = self._loaded_muted
            if self._writer is None:
                self._write_settings(data)
            else:
                # to_dict() has already made an independent snapshot. Keep at
                # most the in-flight write and the latest queued revision.
                if self._pending_save is not None:
                    self._pending_save.cancel()
                self._pending_save = self._writer.submit(self._write_settings, data)
        except Exception as exc:
            self.logger.error("Could not schedule settings save: %s", safe_text(exc))

    def _write_settings(self, data: dict) -> None:
        try:
            self.store.save_settings_dict(data)
        except Exception as exc:
            self.logger.error("Could not save settings: %s", safe_text(exc))

    def reload_channels(self) -> None:
        """Reload channels from disk and refresh the playable list."""
        channels, errors = self.store.load_channels()
        self.manager.replace_channels(channels)
        self._prepare_window(web_fallback=self._web_request is not None)
        for message in errors:
            self.logger.warning("Channel load warning: %s", safe_text(message))
        self.channels_changed.emit()

    @Slot(object)
    def update_bundled_streams(self, updates: dict[int, str]) -> None:
        if self._shutdown:
            return
        from minttv.channels.bundled_streams import with_backups

        channels, errors = self.store.load_channels()
        if errors:
            return
        updated = with_backups(channels, updates)
        if updated != self.manager.channels:
            self.manager.replace_channels(updated)
            self._prepare_window(web_fallback=self._web_request is not None)
            self.channels_changed.emit()

    @Slot(object)
    def update_official_pages(self, pages: dict[int, str]) -> None:
        if self._shutdown or self.manager.official_pages == pages:
            return
        self.manager.official_pages = pages
        self._prepare_window(web_fallback=self._web_request is not None)
        if self.menu_open:
            self._open_menu()

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._resource_timer.stop()
        self._cancel_timer("_prediction_timer")
        self._log_performance()
        self._cancel_all_channel_timers()
        self._cancel_timer("_numeric_timer")
        self._cancel_timer("_menu_timer")
        self._invalidate_request()
        self._persist_settings()
        if self.browser is not None:
            self._stop_official()
            self.browser.release()
        try:
            self.player.stop()
        except Exception:
            pass
        try:
            self.player.release()
        except Exception as exc:
            self.logger.warning("Error while releasing player: %s", safe_text(exc))
        if self._writer is not None:
            self._writer.shutdown(wait=True)
        self.logger.info("Controller shut down")
