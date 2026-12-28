"""Mixed-backend tuning, promotion, cancellation, and network isolation."""

import json

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget

from minttv.application import _configure_playback_network
from minttv.channels.bundled_streams import BundledStreams, candidates, with_backups
from minttv.channels.manager import ChannelManager
from minttv.channels.regional_pages import CCTV_PLAYERS, REGIONAL_PAGES
from minttv.controller import AppController, STATE_FAILED, STATE_LOADING, STATE_PLAYING, STATE_WEB
from minttv.core.preload import SystemLoad
from minttv.core.settings import ConfigStore, Settings
from minttv.input.actions import Action, ActionType
from minttv.player import preloaded_browser
from minttv.player.rolling_player import RollingPlayer
from tests.helpers import FakeClock, FakePlayer, channel


class Browser(QObject):
    ready = Signal(int)
    closed = Signal(int)
    failed = Signal(int)
    programme_unavailable = Signal(int)
    action = Signal(object)
    cover_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.loads = []

    def open(self, url, request):
        self.loads.append((url, request))

    def stop(self):
        pass

    def release(self):
        pass

    def set_volume(self, volume, mute):
        self.volume = (volume, mute)


class Screen(QObject):
    ready = Signal()
    unavailable = Signal(bool)
    action = Signal(object)
    buffering = Signal(bool)

    def __init__(self, host, url, *_):
        super().__init__(host)
        self.browser = Browser()
        self.dead = False
        self.retune(url)

    def retune(self, url):
        self.url = url
        self.video_ready = self.loaded = self.active = False

    def start(self):
        pass

    def finish(self):
        self.video_ready = self.loaded = True
        self.ready.emit()

    def prime(self):
        pass

    def ensure_fresh(self):
        return self.loaded

    def present(self, visible):
        self.active = visible

    def release(self):
        self.dead = True


def page(n):
    return f"https://tv.cctv.com/live/cctv{n}/"


def official(n):
    return channel(n, name=f"CCTV-{n}", sources=[])


@pytest.fixture
def setup_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(preloaded_browser, "StandbyScreen", Screen)
    host = QWidget()
    host.show()
    media = RollingPlayer(host, lambda wid: FakePlayer(), "no", 10000)
    web = preloaded_browser.PreloadedBrowser(Browser(), host, {})
    web.module = "fake"

    def start(channels, number, **kwargs):
        manager = ChannelManager(channels, official_pages={n: page(n) for n in range(1, 18)})
        store = ConfigStore(tmp_path / "test")
        store.save_channels(channels)
        controller = AppController(manager, store, Settings(last_channel=number, **kwargs),
                                   media, clock=FakeClock(), browser=web)
        controller.start()
        return controller

    yield start, media, web
    web.module = None
    media.release()
    web.release()
    host.close()


def warm(media, web, limit=3):
    for obj in (media, web):
        obj.warmup.stop()
        obj._warm()
    assert len(web.slots) + sum(s.number is not None for s in media.slots) <= limit


def native(media):
    return {s.number: s for s in media.slots if s.number is not None}


def prepare_directional(setup_pool, *, reverse=False, web_only=False):
    start, media, web = setup_pool
    ctl = start([(official if web_only else channel)(n) for n in range(1, 11)], 7 if reverse else 3)
    ctl.monitor.sample = lambda: SystemLoad(27, 6 * 1024**2, 12 * 1024**2)
    for step in range(3):
        warm(media, web, limit=4)
        for slot in native(media).values():
            if not slot.started:
                slot.player.start_playing()
        for slot in web.slots.values():
            if not slot.loaded:
                slot.finish()
        if step < 2:
            ctl.clock.advance(750)
            ctl._sample_resources()
            ctl.preload.observe_cost("official" if web_only else "mpv", 2600)
            (ctl.prev_channel if reverse else ctl.next_channel)()
            ctl.clock.advance(100)
    assert ctl.current_channel.number == 5
    return ctl, media, web


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("web_only", [False, True])
def test_window_adds_only_the_second_forward_station_and_keeps_back(setup_pool, reverse, web_only):
    ctl, media, web = prepare_directional(setup_pool, reverse=reverse, web_only=web_only)
    expected = (5, 4, 6, 3) if reverse else (5, 6, 4, 7)
    if web_only:
        assert set(web.slots) == set(map(page, expected)) and web.urls == tuple(map(page, expected))
        assert [s.url for s in web.slots.values() if s.active] == [page(5)]
    else:
        assert tuple(media.wanted) == expected
        assert [s.number for s in media.slots if not s.player.mutes[-1]] == [5]
    (ctl.next_channel if reverse else ctl.prev_channel)()
    ctl.clock.advance(100)
    warm(media, web)
    assert ctl.current_channel.number == expected[2]
    assert ctl.preload.interval is None and len(ctl._planned) == 3
    assert ctl.preload.hits == ctl.preload.switches == 3
    assert len(web.slots) + len(native(media)) == 3


def test_prediction_reaches_foreground_then_expires_after_twenty_seconds(setup_pool):
    ctl, media, web = prepare_directional(setup_pool)
    predicted = native(media)[7]
    ctl.next_channel()
    ctl.clock.advance(150)
    warm(media, web, limit=4)
    assert native(media)[7] is predicted
    ctl.next_channel()
    ctl.clock.advance(150)
    assert media.active is predicted and len(predicted.player.loads) == 1
    assert ctl.preload.predicted_hits == 1 and ctl.preload.hits == 4
    assert len(media.wanted) == 4
    ctl.clock.advance(19849)
    assert len(media.wanted) == 4
    ctl.clock.advance(1)
    assert set(media.wanted) == {6, 7, 8} and not ctl.preload.direction
    media._trim()
    assert len(media.slots) == 3


def test_numeric_jump_drops_the_direction_and_does_not_retain_fixed_cctv_slots(setup_pool):
    ctl, media, web = prepare_directional(setup_pool, web_only=True)
    ctl.switch_to_channel(9)
    ctl.clock.advance(100)
    warm(media, web)
    assert set(web.slots) == {page(8), page(9), page(10)}
    assert not ctl.preload.direction and ctl.preload.interval is None
    assert len(web.idle) == 1
    web._trim()
    assert not web.idle and len(web.slots) == 3


def test_mixed_window_load_shedding_prefers_direction_then_stops_all_standbys(setup_pool):
    ctl, media, web = prepare_directional(setup_pool, reverse=True)
    ctl.manager.replace_channels([channel(n) if n in (5, 6) else official(n) for n in range(1, 11)])
    ctl.preload.observe_cost("official", 2200)
    ctl._prepare_window()
    warm(media, web, limit=4)
    assert set(native(media)) == {5, 6} and set(web.slots) == {page(4), page(3)}
    ctl.monitor.sample = lambda: SystemLoad(74, 4 * 1024**2, 12 * 1024**2)
    ctl._sample_resources()
    assert set(web.slots) == {page(4)} and set(native(media)) == {5, 6}
    ctl.clock.advance(1000)
    ctl._sample_resources()
    assert set(web.slots) == {page(4)} and set(native(media)) == {5}
    ctl.clock.advance(3000)
    media.active.player.dropped_frames = 4
    ctl._sample_resources()
    assert ctl.preload.drops == 4 and not web.slots and list(native(media)) == [5]
    assert not media.active.player.mutes[-1]
    ctl.clock.advance(5000)
    ctl.monitor.sample = lambda: SystemLoad(25, 4 * 1024**2, 12 * 1024**2)
    ctl._sample_resources()
    warm(media, web)
    assert set(native(media)) == {5, 6} and set(web.slots) == {page(4)}


@pytest.mark.parametrize("web_only", [False, True])
def test_sustained_buffering_drops_even_ready_competitors_and_recovers(setup_pool, web_only):
    ctl, media, web = prepare_directional(setup_pool, web_only=web_only)
    notify = web.visible.buffering.emit if web_only else media.active.player.buffering
    notify(True)
    assert len(ctl._planned) == 3
    ctl.clock.advance(3000)
    assert len(native(media)) + len(web.slots) == 3
    notify(True)  # duplicate notification must not postpone suspension
    ctl.clock.advance(3000)
    assert ctl._planned == (5,) and len(native(media)) + len(web.slots) == 1
    notify(False)
    ctl.clock.advance(4999)
    assert len(ctl._planned) == 1
    ctl.clock.advance(1)
    warm(media, web)
    assert len(ctl._planned) == 3 and ctl.preload.buffer_ms(ctl.clock.now) == 6000


def test_cold_standby_connection_limit_and_foreground_bypass(setup_pool):
    _, media, web = setup_pool
    web.prepare(None, (page(1), page(2), page(3)))
    web._warm()
    assert set(web.slots) == {page(1), page(2)}
    web.slots[page(2)].finish()
    assert web.warmup.isActive()
    web._warm()
    assert page(3) in web.slots
    media.prepare(21, {n: (f"https://source.test/{n}",) for n in (22, 20, 23)})
    media._warm()
    assert set(native(media)) == {22, 20}
    media.prepare(23, media.wanted)
    media.load("https://source.test/23", 7)
    assert media.active.number == 23 and media.active.request == 7


def test_native_turnaround_reuses_both_surfaces_and_cancels_timeout(setup_pool):
    start, media, web = setup_pool
    ctl = start([channel(n) for n in range(1, 7)], 3)
    warm(media, web)
    slots = native(media)
    assert set(slots) == {2, 3, 4}
    for slot in slots.values():
        slot.player.start_playing()
    assert [n for n, slot in slots.items() if not slot.player.mutes[-1]] == [3]
    assert ctl.current_channel.number == 3
    ctl.next_channel()
    assert ctl.state == STATE_PLAYING and ctl.current_channel.number == 4
    assert slots[3].player.mutes[-1] and not slots[4].player.mutes[-1]
    warm(media, web)
    assert set(native(media)) == {3, 4, 5}
    assert native(media)[5] is slots[2]
    ctl.prev_channel()
    ctl.clock.advance(12000)
    assert ctl.state == STATE_PLAYING and ctl.current_channel.number == 3
    assert len(slots[3].player.loads) == len(slots[4].player.loads) == 1
    assert ctl.previous_channel.number == 4


def test_native_promotion_while_loading_and_stale_generation(setup_pool):
    start, media, web = setup_pool
    ctl = start([channel(n) for n in range(1, 10)], 2)
    warm(media, web)
    slot = native(media)[3]
    ctl.next_channel()
    assert ctl.state == STATE_LOADING
    slot.player.start_playing()
    old = slot.player.last_request
    assert ctl.current_channel.number == 3 and len(slot.player.loads) == 1
    ctl.switch_to_channel(8)
    ctl.clock.advance(90)
    warm(media, web)
    assert set(native(media)) == {7, 8, 9}
    slot.player.start_playing(old)
    slot.player.fail(request_id=old)
    assert ctl.current_channel.number == 3 and ctl.state == STATE_LOADING
    media.active.player.start_playing()
    assert ctl.current_channel.number == 8


@pytest.mark.parametrize(("number", "timeout"), [(1, False), (6, True), (8, True)])
def test_cctv_falls_back_once_in_the_same_slot_and_ignores_late_results(setup_pool, number, timeout):
    start, media, web = setup_pool
    ctl = start([official(number), official(13)], 13)
    web.slots[page(13)].finish()
    primary, backup = CCTV_PLAYERS[number].url, page(number)
    ctl.update_official_pages({number: primary, 13: page(13)})
    warm(media, web)
    # Failure in standby cannot remove a channel that has a second player.
    web.slots[primary].unavailable.emit(False)
    assert ctl.manager.next_playable(13).number == number
    ctl.next_channel()
    ctl.clock.advance(100)
    assert web.target == primary
    req = ctl.current_request_id
    if timeout:
        ctl.clock.advance(17899)
        assert web.target == primary
        ctl.clock.advance(200)
    else:
        web.slots[primary].unavailable.emit(False)
    assert web.target == backup and primary not in web.slots
    assert ctl.current_request_id != req and ctl.current_channel.number == 13
    web.ready.emit(req)
    web.failed.emit(req)
    assert ctl.state == STATE_LOADING and web.target == backup
    web.slots[backup].finish()
    assert ctl.state == STATE_WEB and ctl.current_channel.number == number
    assert ctl.settings.last_channel == number and ctl.previous_channel.number == 13
    ctl.update_official_pages({number: primary, 13: page(13), 2: page(2)})
    assert web.target == backup and web.visible is web.slots[backup]
    web.failed.emit(ctl.current_request_id)
    assert ctl.state == STATE_FAILED
    ctl.reload_current()
    ctl.clock.advance(100)
    assert web.target == primary
    web.slots[primary].finish()
    ctl.clock.advance(19000)
    assert ctl.state == STATE_WEB and web.target == primary


def test_cctv6_late_programme_notice_stops_buffering_without_reopening_same_page(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(6), official(13)], 13)
    messages = []
    ctl.status_message.connect(lambda text, timeout: messages.append(text))
    web.slots[page(13)].finish()
    primary = CCTV_PLAYERS[6].url
    ctl.update_official_pages({6: primary, 13: page(13)})
    ctl.switch_to_channel(6)
    ctl.clock.advance(100)
    web.slots[primary].unavailable.emit(False)
    assert web.target == page(6)
    backup = web.slots[page(6)]
    backup.finish()
    assert ctl.state == STATE_WEB and ctl.current_channel.number == 6
    backup.buffering.emit(True)
    assert "缓冲" in messages[-1]
    backup.unavailable.emit(True)
    assert ctl.state == STATE_FAILED and "本时段" in messages[-1] and "重试" in messages[-1]
    assert not web.waiting and not web.visible and page(6) not in web.slots
    ctl.clock.advance(30000)
    assert ctl.state == STATE_FAILED and "本时段" in messages[-1]
    ctl.reload_current()
    ctl.clock.advance(100)
    assert web.target == primary and web.waiting
    web.slots[primary].finish()
    assert ctl.state == STATE_WEB and ctl.current_channel.number == 6


def test_cctv_timeout_cannot_interrupt_a_new_station(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(13)], 13)
    web.slots[page(13)].finish()
    primary = CCTV_PLAYERS[1].url
    ctl.update_official_pages({1: primary, 13: page(13)})
    ctl.switch_to_channel(1)
    req = ctl.current_request_id
    ctl.switch_to_channel(13)
    ctl.clock.advance(20000)
    web.failed.emit(req)
    assert ctl.state == STATE_WEB and ctl.current_channel.number == 13
    assert web.target == page(13) and page(1) not in web.slots


def test_retired_last_station_uses_default_and_neighbours_cross_the_gap(setup_pool):
    start, media, web = setup_pool
    ctl = start([channel(n) for n in (24, 25, 27, 28)], 26, default_channel=25)
    def start_prepared():
        warm(media, web)
        for slot in native(media).values():
            if not slot.started:
                slot.player.start_playing()

    start_prepared()
    assert ctl.current_channel.number == 25 and set(ctl._planned) == {24, 25, 27}
    ctl.next_channel()
    ctl.clock.advance(100)
    start_prepared()
    assert ctl.current_channel.number == 27 and set(ctl._planned) == {25, 27, 28}
    ctl.prev_channel()
    ctl.clock.advance(100)
    start_prepared()
    assert ctl.current_channel.number == 25 and 26 not in media.wanted


def test_custom_back_action_leaves_embedded_video_running(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(13)], 1, fullscreen=True)
    warm(media, web)
    slot = web.slots[page(1)]
    slot.finish()
    assert web.visible is slot
    ctl.handle_action(Action(ActionType.CONFIRM))
    ctl.handle_action(Action(ActionType.BACK))
    assert not ctl.menu_open
    ctl.handle_action(Action(ActionType.BACK))
    assert ctl.settings.fullscreen and web.visible is slot
    assert ctl.state == STATE_WEB


def test_web_turnaround_never_starts_second_browser(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(n) for n in range(1, 18)], 5)
    warm(media, web)
    assert set(web.slots) == {page(n) for n in (4, 5, 6)}
    centre, next_slot = web.slots[page(5)], web.slots[page(6)]
    centre.finish()
    ctl.next_channel()
    ctl.clock.advance(23000)
    assert ctl.state == STATE_LOADING and not web.fallback.loads
    assert not centre.active
    next_slot.finish()
    assert ctl.state == STATE_WEB and ctl.current_channel.number == 6
    warm(media, web)
    assert set(web.slots) == {page(n) for n in (5, 6, 7)}
    ctl.prev_channel()
    assert web.visible is centre and not next_slot.active
    assert ctl.current_channel.number == 5 and not web.fallback.loads


def test_satellite_warmup_gives_foreground_priority_and_never_blocks_a_direct_tune(setup_pool):
    _, _, web = setup_pool
    one, two, three = (REGIONAL_PAGES[n].url for n in (20, 22, 23))
    web.prepare(one, (one, two, three))
    web.open(one, 1)
    web._warm()
    assert set(web.slots) == {one}
    web.slots[one].finish()
    web._warm()
    assert set(web.slots) == {one, two} and web.warmup.isActive()
    web.prepare(three, (three, one, two))
    web.open(three, 2)
    assert set(web.slots) == {one, two, three}
    web.slots[two].finish()
    assert not web.slots[two].active
    web.slots[three].finish()
    assert web.visible is web.slots[three]


def test_mixed_window_catalog_change_and_precedence(setup_pool):
    start, media, web = setup_pool
    channels = [official(1), official(13), official(17), channel(21), channel(31), channel(32)]
    ctl = start(channels, 21)
    ctl.update_official_pages({1: page(1), 13: page(13)})
    warm(media, web)
    assert set(native(media)) == {21, 31} and set(web.slots) == {page(13)}
    media.active.player.start_playing()
    ctl.update_official_pages({n: page(n) for n in (1, 13, 17)})
    warm(media, web)
    assert set(web.slots) == {page(17)} and len(media.active.player.loads) == 1
    web.slots[page(17)].finish()
    ctl.prev_channel()
    warm(media, web)
    assert set(native(media)) == {21} and set(web.slots) == {page(13), page(17)}
    assert native(media)[21].player.mutes[-1]
    ctl.toggle_mute()
    assert web.visible.browser.volume == (50, True)
    ctl.next_channel()
    assert media.active.player.mutes[-1] and ctl.current_channel.number == 21
    assert web.visible is None


def test_wrap_gaps_disabled_and_small_catalog(setup_pool):
    start, media, web = setup_pool
    ctl = start([channel(2), channel(8, enabled=False), channel(9, sources=[]), official(13)], 2)
    warm(media, web)
    assert set(web.slots) == {page(13)} and len(native(media)) == 1
    web.slots[page(13)].finish()
    ctl.prev_channel()
    assert ctl.current_channel.number == 13
    ctl.update_official_pages({13: page(13)})
    ctl.next_channel()
    media.active.player.start_playing()
    assert ctl.current_channel.number == 2


def test_thrash_only_loads_final_neighbours(setup_pool):
    start, media, web = setup_pool
    ctl = start([channel(n) for n in range(1, 16)], 1)
    for _ in range(50):
        ctl.next_channel()
    assert sum(len(s.player.loads) for s in media.slots) <= 2
    ctl.clock.advance(90)
    warm(media, web)
    assert set(native(media)) == {5, 6, 7}
    media.active.player.start_playing()
    assert ctl.current_channel.number == 6
    for slot in native(media).values():
        if slot is not media.active:
            slot.player.start_playing()
            assert slot.player.mutes[-1]
    assert ctl.current_channel.number == 6


def test_burst_across_already_warm_stations_promotes_only_last_audio(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(13), channel(21)], 21)
    warm(media, web)
    media.active.player.start_playing()
    for slot in web.slots.values():
        slot.finish()
    promoted = []
    ctl.channel_activated.connect(lambda c: promoted.append(c.number))
    for _ in range(50):
        ctl.next_channel()
    assert ctl.target_channel.number == 13
    assert not web.visible
    ctl.clock.advance(55)
    assert web.visible is web.slots[page(13)] and not web.slots[page(1)].active
    assert promoted == [1, 13, 13]
    assert native(media)[21].player.mutes[-1]


def test_standby_recovery_is_bounded_and_only_active_channel_reports_buffering(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(13), channel(21)], 1)
    warm(media, web)
    first, second = web.slots[page(1)], web.slots[page(13)]
    first.finish()
    second.finish()
    second.video_ready = True
    notices = []
    ctl.status_message.connect(lambda text, _: notices.append(text))
    second.buffering.emit(True)
    assert not notices
    first.buffering.emit(True)
    first.buffering.emit(False)
    assert len(notices) == 2 and notices[0] and not notices[1]
    second.unavailable.emit(False)
    assert web.visible is first and web.slots[page(13)] is second
    assert not second.loaded and not web.retries
    second.unavailable.emit(False)
    assert web.visible is first and page(13) in web.retries


def test_long_web_interruption_releases_bandwidth_then_restores_both_neighbours(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(13), channel(21)], 1)
    warm(media, web)
    first = web.slots[page(1)]
    first.finish()
    first.buffering.emit(True)
    ctl.clock.advance(2999)
    assert set(web.slots) == {page(1), page(13)} and 21 in native(media)
    first.buffering.emit(False)
    ctl.clock.advance(5000)
    assert 21 in native(media)
    first.buffering.emit(True)
    ctl.clock.advance(3000)
    warm(media, web)
    assert web.visible is first and web.slots == {page(1): first} and not native(media)
    first.buffering.emit(False)
    ctl.clock.advance(4500)
    first.buffering.emit(True)
    ctl.clock.advance(700)
    assert web.urls == (page(1),)
    first.buffering.emit(False)
    ctl.clock.advance(5000)
    warm(media, web)
    assert set(web.slots) == {page(1), page(13)} and 21 in native(media)
    assert web.visible is first and ctl.current_channel.number == 1


def test_return_to_interrupted_stream_and_channel_change_during_recovery(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(13), channel(21), channel(22)], 21)
    warm(media, web)
    media.active.player.start_playing()
    slot = web.slots[page(13)]
    slot.finish()
    slot.loaded = False
    ctl.prev_channel()
    ctl.clock.advance(3100)
    warm(media, web)
    assert web.waiting and web.urls == (page(13),) and set(native(media)) == {21}
    assert len(native(media)[21].player.loads) == 1
    slot.finish()
    assert web.visible is slot and ctl.state == STATE_WEB
    ctl.switch_to_channel(22)
    ctl.clock.advance(100)
    media.active.player.start_playing()
    ctl.clock.advance(6000)
    warm(media, web)
    assert ctl.current_channel.number == 22
    assert set(native(media)) == {21, 22} and set(web.slots) == {page(1)}


def test_recovery_keeps_ready_web_and_native_neighbours_available(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(13), channel(21)], 1)
    warm(media, web)
    for slot in web.slots.values():
        slot.finish()
    healthy = web.slots[page(13)]
    native(media)[21].player.start_playing()
    web.visible.buffering.emit(True)
    ctl.clock.advance(3100)
    warm(media, web)
    assert healthy.loaded and media.can_promote(21)
    ctl.next_channel()
    assert web.visible is healthy
    ctl.next_channel()
    assert media.active is native(media)[21] and ctl.current_channel.number == 21
    assert len(media.active.player.loads) == 1


def test_recovering_standby_does_not_promote_a_flash_of_audio(qt_app, monkeypatch):
    host = QWidget()
    screen = preloaded_browser.StandbyScreen(host, page(1), {}, "test-sink")
    monkeypatch.setattr(screen.screen, "has_picture", lambda: True)
    monkeypatch.setattr(screen.screen, "capture", screen.screen.captured.emit)
    now = [0.]
    monkeypatch.setattr(preloaded_browser, "monotonic", lambda: now[0])
    signals = []
    screen.ready.connect(lambda: signals.append(now[0]))
    try:
        screen._loaded(screen.generation)
        assert signals == [0.] and screen.loaded
        screen._audio_inactive()
        screen._audio_active()
        now[0] = .2
        screen._audio_active()
        screen._audio_inactive()
        now[0] = 1.
        screen._audio_active()
        assert not screen.loaded and signals == [0.]
        now[0] += .5
        screen._audio_active()
        assert screen.loaded and signals == [0., 1.5]
        screen._audio_inactive()
        screen._audio_active()
        screen.retune(page(2))
        screen._audio_active()
        assert not screen.loaded and signals == [0., 1.5]
    finally:
        screen.release()
        host.close()


def test_standby_failures_dont_change_channel_or_retry_evicted_slots(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(13), channel(21), channel(31), channel(32), channel(40)], 21)
    warm(media, web)
    media.active.player.start_playing()
    web.slots[page(13)].unavailable.emit(False)
    native(media)[31].player.fail()
    assert ctl.state == STATE_PLAYING and ctl.current_channel.number == 21
    assert page(13) in web.retries and 31 in media.retries
    ctl.switch_to_channel(32)
    warm(media, web)
    assert not web.retries and set(web.slots) == set()
    ctl.prev_channel()
    assert ctl.target_channel.number == 21
    ctl.switch_to_channel(31)
    assert 31 not in media.retries
    ctl.clock.advance(90)
    media.active.player.start_playing()
    assert ctl.current_channel.number == 31


def test_direct_source_falls_back_without_using_fourth_slot(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(4), channel(5, name="CCTV-5"), official(6)], 5, reconnect_attempts=0)
    warm(media, web)
    assert set(native(media)) == {5} and page(5) not in web.slots
    media.active.player.fail()
    warm(media, web)
    assert not native(media) and len(web.slots) == 3
    web.slots[page(5)].finish()
    assert ctl.state == STATE_WEB and ctl.current_channel.number == 5


def test_proxy_exclusions_are_scoped_and_optional():
    env = {"https_proxy": "http://localhost", "no_proxy": "localhost"}
    _configure_playback_network(env)
    assert env["no_proxy"] == env["NO_PROXY"]
    assert {"localhost", "mgtv.com", "cctv.com"} <= set(env["no_proxy"].split(","))
    assert "github.io" not in env["no_proxy"] and env["https_proxy"] == "http://localhost"
    env = {"MINTTV_USE_SYSTEM_PROXY": "1"}
    _configure_playback_network(env)
    assert env == {"MINTTV_USE_SYSTEM_PROXY": "1"}


def test_bundled_stream_filter_and_last_known_cache(tmp_path, monkeypatch):
    url = "https://tencentplaybusiness.gztv.com/live/zonghes.m3u8"
    text = '#EXTM3U\n#EXTINF:-1 tvg-id="GuangzhouTV.cn@SD",Test\n' + url
    assert candidates(text.replace("gztv.com", "gztv.com.fake.test")) == {}
    assert candidates(text.replace("GuangzhouTV", "CCTV1")) == {}
    assert candidates(text.replace("zonghes", "other")) == {}
    assert candidates(text) == {32: url}
    base = channel(32, sources=[url])
    custom = channel(32)
    assert with_backups([base], {32: url + "?new"})[0].sources == [url, url + "?new"]
    assert with_backups([custom], {32: url}) == [custom]
    updater = BundledStreams(tmp_path)
    updater.path.write_text(json.dumps({"sources": {"32": url}, "checked_at": 0}))
    def unavailable(*args, **kwargs):
        raise OSError()
    monkeypatch.setattr(updater.opener, "open", unavailable)
    with pytest.raises(OSError):
        updater.refresh()
    assert updater.refresh() == {32: url}


def test_regional_upgrade_respects_custom_stations_and_disabled_entries(tmp_path):
    store = ConfigStore(tmp_path / "old")
    store.initialize()
    entries = json.loads(store.channels_path.read_text())["channels"]
    original = [c for c in entries if c["number"] <= 32 and c["number"] != 27]
    original += [channel(40, name="家里自选").to_dict(),
                 channel(88, name="营山电视台", enabled=False).to_dict()]
    store.channels_path.write_text(json.dumps({"channels": original}))
    before = store.channels_path.read_bytes()
    channels, errors = store.load_channels()
    loaded = {c.number: c for c in channels}
    assert not errors and loaded[40].name == "家里自选"
    assert 42 not in loaded and not loaded[88].enabled
    assert 49 not in loaded and loaded[51].has_playable_source and loaded[27].has_playable_source
    assert store.channels_path.read_bytes() == before
    store.save_channels(original)
    assert len(store.load_channels()[0]) == len(original)


def test_regional_update_requires_matching_provider_and_station(tmp_path):
    store = ConfigStore(tmp_path / "region")
    store.initialize()
    channels, errors = store.load_channels()
    assert not errors
    stations = {c.number: c for c in channels}
    assert [c.number for c in channels if c.category == "四川"] == [20, 33, 34, 36, 37, 38]
    assert 67 not in stations and stations[66].name == "吉林影视"
    assert "JilinRuralChannel.cn" not in {c.tvg_id for c in channels}
    first = stations[51]
    url = first.sources[0]
    text = f'#EXTM3U\n#EXTINF:-1 tvg-id="{first.tvg_id}",{first.name}\n{url}?v=2'
    assert candidates(text) == {51: url + "?v=2"}
    assert not candidates(text.replace(first.tvg_id, stations[52].tvg_id))
    assert not candidates(text.replace(url, stations[52].sources[0]))
    assert not candidates(text.replace("liveplus.lzr.com.cn", "unapproved.example"))
    env = {}
    _configure_playback_network(env)
    hosts = env["no_proxy"].split(",")
    assert "liveplus.lzr.com.cn" in hosts and "live1.gatv.com.cn" not in hosts
    assert "githubusercontent.com" not in env["no_proxy"]


def test_missing_audio_skips_to_backup_and_late_audio_is_accepted(setup_pool):
    start, media, web = setup_pool
    urls = ["https://test.invalid/missing", "https://test.invalid/ok"]
    ctl = start([channel(3, sources=urls)], 3)
    slot = media.active
    slot.player.audio_ready = lambda: False
    slot.player.start_playing()
    assert ctl.state == STATE_LOADING and slot.audio_check.isActive()
    slot._check_audio()
    assert slot.url == urls[1] and ctl.state == STATE_LOADING
    slot.player.start_playing()
    slot.player.audio_ready = lambda: True
    slot._check_audio()
    assert ctl.current_channel.number == 3 and ctl.state == STATE_PLAYING


def test_inactive_official_audio_holds_promotion_and_reopens_once(setup_pool):
    start, media, web = setup_pool
    ctl = start([official(1), official(2)], 1)
    warm(media, web)
    slot = web.slots[page(1)]
    slot.video_ready = True
    slot.finish()
    slot.unavailable.emit(False)
    assert web.waiting and web.visible is None
    slot.finish()
    assert ctl.state == STATE_WEB
    slot.unavailable.emit(False)
    assert web.visible is None and web.waiting is None


def test_browser_distinguishes_muted_standby_from_corked_input(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio
    mixer = BrowserAudio()
    monkeypatch.setattr(mixer, "_apply_next", lambda: None)
    status = []
    mixer.playing.connect(lambda: status.append(True))
    mixer.inactive.connect(lambda: status.append(False))
    mixer.gate(True)
    stream = dict(index=5, sink=2, mute=True, corked=False, properties={})
    mixer._adjust_streams([stream])
    mixer._adjust_streams([{**stream, "corked": True}])
    mixer._adjust_streams([])
    assert status == [True, False, False]
    mixer.release()


def test_player_replaces_a_track_without_opening_two_audio_inputs(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio
    mixer = BrowserAudio()
    monkeypatch.setattr(mixer, "_apply_next", lambda: None)
    old = dict(index=21, sink=2, mute=False, corked=False, properties={})
    new = dict(index=25, sink=2, mute=True, corked=False, properties={})
    mixer._adjust_streams([new, old])
    assert mixer._stream is new
    assert mixer._commands == [
        ["set-sink-input-mute", "21", "1"],
        ["set-sink-input-mute", "25", "0"],
    ]
    mixer._adjust_streams([old, {**new, "corked": True}])
    assert mixer._stream is old and not mixer._commands
    mixer.release()


def test_preheated_backup_with_audio_is_reused_on_promotion(setup_pool):
    start, media, web = setup_pool
    urls = ["https://test.invalid/bad", "https://test.invalid/good"]
    ctl = start([channel(1), channel(2, sources=urls)], 1)
    media.active.player.start_playing()
    warm(media, web)
    slot = native(media)[2]
    slot.player.audio_ready = lambda: False
    slot.player.start_playing()
    slot._check_audio()
    assert slot.url == urls[1] and slot.request is None
    slot.player.audio_ready = lambda: True
    slot.player.start_playing()
    ctl.next_channel()
    assert ctl.current_channel.number == 2 and slot is media.active
    assert len(slot.player.loads) == 2 and not slot.player.mutes[-1]


def test_audio_drop_while_watching_rechecks_before_failing_over(setup_pool):
    start, media, web = setup_pool
    urls = ["https://test.invalid/main", "https://test.invalid/backup"]
    ctl = start([channel(1, sources=urls)], 1)
    slot = media.active
    slot.player.start_playing()
    slot.player.audio_ready = lambda: False
    slot._check_output()
    assert slot.url == urls[0] and slot.audio_check.isActive()
    slot.player.audio_ready = lambda: True
    slot._check_audio()
    assert slot.url == urls[0] and ctl.state == STATE_PLAYING
    slot.player.audio_ready = lambda: False
    slot._check_output()
    slot._check_audio()
    assert slot.url == urls[1] and ctl.state == STATE_LOADING


def test_refresh_does_not_restore_deleted_station_from_cache_or_feed(tmp_path, monkeypatch):
    from io import BytesIO

    updater = BundledStreams(tmp_path)
    old = "https://tencentplaybusiness.gztv.com/live/zonghes.m3u8"
    retired = "http://live1.gatv.com.cn:85/live/XWZH.m3u8?new=2"
    new = "https://liveplus.lzr.com.cn/xwzh/HD/live.m3u8?v=2"
    updater.path.write_text(json.dumps({"sources": {"32": old, "40": retired}}))
    assert updater.cached() == {32: old}

    def fetch(url, **kwargs):
        assert url == "https://iptv-org.github.io/iptv/countries/cn.m3u"
        return BytesIO((
            f'#EXTM3U\n#EXTINF:-1 group-title="四川",广安新闻综合\n{retired}\n'
            f'#EXTINF:-1 tvg-id="LanzhouComprehensiveNewsChannel.cn",兰州新闻综合\n{new}'
        ).encode())

    monkeypatch.setattr(updater.opener, "open", fetch)
    assert updater.refresh() == {32: old, 51: new}
    assert json.loads(updater.path.read_text())["ok"]
    assert updater.cached() == {32: old, 51: new}


def test_buffering_watchdog_recovers_and_respects_pause(setup_pool):
    start, media, web = setup_pool
    ctl = start([channel(1)], 1)
    slot = media.active
    slot.player.start_playing()
    slot.player.buffering(True)
    assert slot.timer.isActive()
    slot.player.buffering(False)
    assert not slot.timer.isActive() and ctl.state == STATE_PLAYING
    slot.player.paused = True
    slot.player.buffering(True)
    slot._timeout()
    assert ctl.state == STATE_PLAYING
    slot.player.paused = False
    slot._timeout()
    assert ctl.state == STATE_LOADING
    ctl.clock.advance(2000)
    assert len(slot.player.loads) == 2
