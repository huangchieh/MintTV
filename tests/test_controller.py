import json

import pytest

from minttv.controller import (
    STATE_FAILED,
    STATE_LOADING,
    STATE_PLAYING,
    STATUS_BUFFERING,
    STATUS_FAILED,
    STATUS_PAUSED,
    STATUS_PAUSE_UNSUPPORTED,
    STATUS_RESUMED,
)
from minttv.core.settings import Settings
from minttv.input.actions import Action, ActionType
from tests.helpers import build_controller, channel, start_and_play


def press(controller, action_type, **kwargs):
    controller.handle_action(Action(action_type, **kwargs))


def digit(controller, value):
    press(controller, ActionType.DIGIT, digit=value)


def type_number(controller, number_text):
    for ch in str(number_text):
        digit(controller, int(ch))


def saved_settings(store):
    return json.loads(store.settings_path.read_text(encoding="utf-8"))


# -- startup ---------------------------------------------------------------


def test_startup_prefers_default_channel_on_first_run(tmp_path):
    channels = [channel(1), channel(13), channel(20)]
    controller, player, clock, store, rec = build_controller(tmp_path, channels)
    controller.start()
    assert player.loads == [("https://streams.example.test/1.m3u8", 1)]
    assert player.volumes == [50]
    assert player.mutes == [False]
    assert player.hwdecs == ["auto-safe"]
    assert rec.channel_info[0].number == 1
    assert any(text.startswith("正在加载") for text, _ in rec.status)
    player.start_playing()
    assert controller.state == STATE_PLAYING
    assert controller.current_channel.number == 1
    assert [c.number for c in rec.channel_activated] == [1]
    assert rec.last_status == ""
    assert saved_settings(store)["last_channel"] == 1


def test_startup_prefers_last_successful_channel(tmp_path):
    channels = [channel(1), channel(13), channel(20)]
    settings = Settings(last_channel=20, default_channel=1)
    controller, player, clock, store, rec = build_controller(
        tmp_path, channels, settings=settings
    )
    controller.start()
    assert player.loads[-1][0].endswith("/20.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 20


def test_startup_ignores_last_channel_when_remember_disabled(tmp_path):
    channels = [channel(1), channel(13), channel(20)]
    settings = Settings(last_channel=20, default_channel=1, remember_channel=False)
    controller, player, _, store, _ = build_controller(
        tmp_path, channels, settings=settings
    )
    controller.start()
    assert player.loads[-1][0].endswith("/1.m3u8")


def test_startup_falls_back_to_default_when_last_channel_missing_or_unavailable(tmp_path):
    channels = [channel(1), channel(13), channel(20, sources=[])]
    settings = Settings(last_channel=20, default_channel=13)
    controller, player, _, _, _ = build_controller(
        tmp_path, channels, settings=settings
    )
    controller.start()
    assert player.loads[-1][0].endswith("/13.m3u8")

    # Missing number falls back to default too.
    controller2, player2, _, _, _ = build_controller(
        tmp_path / "b", channels, settings=Settings(last_channel=99, default_channel=1)
    )
    controller2.start()
    assert player2.loads[-1][0].endswith("/1.m3u8")


def test_startup_falls_back_when_preferred_channel_fails_all_sources(tmp_path):
    channels = [channel(1), channel(13)]
    settings = Settings(last_channel=13, default_channel=1)
    controller, player, clock, _, rec = build_controller(
        tmp_path, channels, settings=settings
    )
    controller.start()
    assert player.loads[-1][0].endswith("/13.m3u8")
    # Exhaust initial load + 3 retries (2s, 5s, 10s).
    player.fail()
    clock.advance(2000)
    player.fail()
    clock.advance(5000)
    player.fail()
    clock.advance(10000)
    player.fail()
    # No backup sources, so startup fallback starts channel 1 automatically.
    assert player.loads[-1][0].endswith("/1.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 1
    assert controller.state == STATE_PLAYING


def test_startup_all_channels_fail_shows_message(tmp_path):
    channels = [channel(1), channel(2)]
    controller, player, clock, store, rec = build_controller(tmp_path, channels)
    controller.start()
    # Exhaust channel 1 and fallback channel 2: 4 attempts each.
    for _ in range(2):
        player.fail()
        clock.advance(2000)
        player.fail()
        clock.advance(5000)
        player.fail()
        clock.advance(10000)
        player.fail()
    assert controller.state == STATE_FAILED
    assert rec.last_status == STATUS_FAILED
    assert controller.current_channel is None
    assert rec.channel_activated == []
    assert saved_settings(store)["last_channel"] == 1
    assert player.released is False


def test_no_playable_sources_shows_guide_and_keeps_input_alive(tmp_path):
    channels = [
        channel(1, sources=[]),
        channel(2, sources=["https://e.test/2.m3u8"], enabled=False),
    ]
    controller, player, clock, store, rec = build_controller(tmp_path, channels)
    controller.start()
    assert player.loads == []
    assert len(rec.guide) == 1
    guide = rec.guide[0]
    assert str(store.channels_path) in guide
    assert "bash run.sh --import-playlist" in guide
    assert "Ctrl+Q" in guide
    # Cycling with no playable channels must not loop forever or crash.
    press(controller, ActionType.CHANNEL_NEXT)
    press(controller, ActionType.CHANNEL_PREVIOUS)
    assert player.loads == []
    assert len(rec.guide) >= 2
    # Numeric selection still reports unavailable/nonexistent.
    type_number(controller, 1)
    press(controller, ActionType.CONFIRM)
    assert rec.last_status == "1 台暂不可用"
    type_number(controller, 9)
    press(controller, ActionType.CONFIRM)
    assert rec.last_status == "9 台不存在"
    # The guide keeps the quit shortcut even with no working channels.
    assert "Esc" in guide
    press(controller, ActionType.QUIT)
    assert rec.quit == 1
    controller.shutdown()
    assert player.released is True


def test_empty_channel_list_shows_guide(tmp_path):
    controller, player, _, _, rec = build_controller(tmp_path, [])
    controller.start()
    assert rec.guide
    assert player.loads == []
    controller.shutdown()


# -- cycling and menu ------------------------------------------------------


def test_cycle_skips_disabled_and_unavailable_and_wraps(tmp_path):
    channels = [
        channel(1),
        channel(2, enabled=False),
        channel(3, sources=[]),
        channel(5),
        channel(8),
    ]
    controller, player, _, _, _ = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    assert controller.current_channel.number == 1
    press(controller, ActionType.CHANNEL_NEXT)
    assert player.loads[-1][0].endswith("/5.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 5
    press(controller, ActionType.CHANNEL_NEXT)
    player.start_playing()
    assert controller.current_channel.number == 8
    press(controller, ActionType.CHANNEL_NEXT)  # wrap to 1
    player.start_playing()
    assert controller.current_channel.number == 1
    press(controller, ActionType.CHANNEL_PREVIOUS)  # wrap to 8
    player.start_playing()
    assert controller.current_channel.number == 8
    press(controller, ActionType.CHANNEL_PREVIOUS)
    player.start_playing()
    assert controller.current_channel.number == 5


def test_single_playable_channel_cycle_does_not_reload(tmp_path):
    controller, player, _, _, rec = build_controller(tmp_path, [channel(7)])
    start_and_play(controller, player)
    loads = len(player.loads)
    info_count = len(rec.channel_info)
    press(controller, ActionType.CHANNEL_NEXT)
    press(controller, ActionType.CHANNEL_PREVIOUS)
    assert len(player.loads) == loads
    assert len(rec.channel_info) == info_count + 2
    assert controller.state == STATE_PLAYING


def test_menu_open_current_highlight_navigation_and_timeout(tmp_path):
    channels = [channel(1), channel(5), channel(8)]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    press(controller, ActionType.CONFIRM)
    assert controller.menu_open is True
    assert [c.number for c in controller.menu_channels] == [1, 5, 8]
    assert controller.menu_index == 0
    assert rec.menu_visibility == [True]
    loads_before = len(player.loads)
    press(controller, ActionType.CHANNEL_PREVIOUS)  # Up wraps to the last row
    assert controller.menu_index == 2
    assert len(player.loads) == loads_before  # does not switch immediately
    press(controller, ActionType.CHANNEL_NEXT)  # Down wraps to the first row
    assert controller.menu_index == 0
    press(controller, ActionType.CHANNEL_NEXT)
    assert controller.menu_index == 1
    # Any menu action restarts the 10s timer.
    clock.advance(9000)
    assert controller.menu_open is True
    press(controller, ActionType.CHANNEL_PREVIOUS)
    assert controller.menu_index == 0
    clock.advance(9999)
    assert controller.menu_open is True
    clock.advance(1)
    assert controller.menu_open is False
    assert rec.menu_visibility == [True, False]
    assert controller.state == STATE_PLAYING
    assert len(player.loads) == loads_before
    # Menu timeout must not stop or reload underlying playback.
    assert player.stops == 1  # only the initial switch stop


def test_menu_enter_plays_highlighted_channel(tmp_path):
    channels = [channel(1), channel(5), channel(8)]
    controller, player, _, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    press(controller, ActionType.CONFIRM)
    press(controller, ActionType.CHANNEL_NEXT)  # Down highlights 5
    press(controller, ActionType.CONFIRM)
    assert controller.menu_open is False
    assert player.loads[-1][0].endswith("/5.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 5
    # Reopening positions highlight at current channel (index 1).
    press(controller, ActionType.CONFIRM)
    assert controller.menu_index == 1


def test_menu_shows_only_playable_channels(tmp_path):
    channels = [
        channel(1),
        channel(2, enabled=False),
        channel(3, sources=[]),
        channel(5),
    ]
    controller, player, _, _, _ = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    press(controller, ActionType.CONFIRM)
    assert [c.number for c in controller.menu_channels] == [1, 5]
    press(controller, ActionType.BACK)
    assert controller.menu_open is False


def test_pageup_in_menu_clears_digits_closes_menu_and_switches(tmp_path):
    channels = [channel(1), channel(5), channel(8)]
    controller, player, _, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    press(controller, ActionType.CONFIRM)
    digit(controller, 5)
    assert controller.numeric_digits == "5"
    press(controller, ActionType.CHANNEL_NEXT, page=True)
    assert controller.menu_open is False
    assert controller.numeric_digits == ""
    assert rec.numeric[-1] == ""
    assert player.loads[-1][0].endswith("/5.m3u8")


def test_digits_in_menu_append_and_enter_confirms_number_first(tmp_path):
    channels = [channel(1), channel(5), channel(20)]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    press(controller, ActionType.CONFIRM)  # highlight stays on 1
    digit(controller, 2)
    digit(controller, 0)
    assert controller.numeric_digits == "20"
    assert controller.menu_open is True
    clock.advance(500)  # digit timer reset by second digit; menu stays open
    press(controller, ActionType.CONFIRM)
    assert controller.menu_open is False
    assert controller.numeric_digits == ""
    assert player.loads[-1][0].endswith("/20.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 20


# -- numeric input ---------------------------------------------------------


def test_numeric_input_timeout_commits_1_13_and_enter_commits_20(tmp_path):
    channels = [channel(1), channel(13), channel(20)]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    assert controller.current_channel.number == 1
    # Move away first to observe real switches.
    controller.switch_to_channel(20)
    player.start_playing()
    assert controller.current_channel.number == 20

    digit(controller, 1)
    assert controller.numeric_digits == "1"
    assert rec.numeric[-1] == "1"
    clock.advance(1499)
    assert player.loads[-1][0].endswith("/20.m3u8")
    clock.advance(1)
    assert controller.numeric_digits == ""
    assert rec.numeric[-1] == ""
    assert player.loads[-1][0].endswith("/1.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 1

    digit(controller, 1)
    clock.advance(700)
    digit(controller, 3)  # restarts 1.5s timer
    clock.advance(1499)
    assert player.loads[-1][0].endswith("/1.m3u8")
    clock.advance(1)
    assert player.loads[-1][0].endswith("/13.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 13

    digit(controller, 2)
    clock.advance(300)
    digit(controller, 0)
    press(controller, ActionType.CONFIRM)  # immediate, no wait
    assert player.loads[-1][0].endswith("/20.m3u8")
    assert controller.numeric_digits == ""
    player.start_playing()
    assert controller.current_channel.number == 20
    # Pending numeric timer was cancelled: no extra load later.
    loads = len(player.loads)
    clock.advance(5000)
    assert len(player.loads) == loads


def test_numeric_invalid_nonexistent_unavailable_disabled_keep_playing(tmp_path):
    channels = [
        channel(1),
        channel(3, sources=[]),
        channel(4, enabled=False),
    ]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    loads = len(player.loads)

    type_number(controller, 9)
    press(controller, ActionType.CONFIRM)
    assert rec.last_status == "9 台不存在"
    assert rec.status[-1][1] == controller.settings.osd_timeout_ms
    assert controller.current_channel.number == 1
    assert controller.state == STATE_PLAYING
    assert len(player.loads) == loads

    type_number(controller, 3)
    press(controller, ActionType.CONFIRM)
    assert rec.last_status == "3 台暂不可用"
    assert controller.current_channel.number == 1

    type_number(controller, 4)
    press(controller, ActionType.CONFIRM)
    assert rec.last_status == "4 台暂不可用"
    assert controller.current_channel.number == 1

    # Auto-timeout with a nonexistent channel shows the same message.
    digit(controller, 9)
    clock.advance(1500)
    assert rec.last_status == "9 台不存在"
    assert controller.current_channel.number == 1
    assert controller.state == STATE_PLAYING


def test_numeric_backspace_deletes_digits_before_channel_history(tmp_path):
    channels = [channel(1), channel(2), channel(20)]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    controller.switch_to_channel(2)
    player.start_playing()
    assert controller.previous_channel.number == 1

    digit(controller, 2)
    digit(controller, 0)
    assert controller.numeric_digits == "20"
    press(controller, ActionType.LAST_CHANNEL)  # Backspace deletes last digit
    assert controller.numeric_digits == "2"
    assert controller.current_channel.number == 2
    press(controller, ActionType.LAST_CHANNEL)
    assert controller.numeric_digits == ""
    assert rec.numeric[-1] == ""
    # With no digits, Backspace switches to the previous successful channel.
    press(controller, ActionType.LAST_CHANNEL)
    assert player.loads[-1][0].endswith("/1.m3u8")


def test_digits_limited_to_four(tmp_path):
    controller, player, _, _, rec = build_controller(tmp_path, [channel(1)])
    start_and_play(controller, player)
    for d in "12345":
        digit(controller, int(d))
    assert controller.numeric_digits == "1234"


# -- history / Backspace ----------------------------------------------------


def test_history_updates_only_after_successful_play(tmp_path):
    channels = [channel(1), channel(2), channel(3)]
    controller, player, clock, store, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    assert controller.current_channel.number == 1
    assert controller.previous_channel is None
    # Back with no previous channel gives a hint.
    press(controller, ActionType.LAST_CHANNEL)
    assert rec.last_status == "暂无上一频道"

    # Start switching to 2, but it has not played yet.
    controller.switch_to_channel(2)
    assert controller.current_channel.number == 1
    assert controller.previous_channel is None
    assert saved_settings(store)["last_channel"] == 1
    # Backspace while 2 is pending still uses last successful history (none).
    press(controller, ActionType.LAST_CHANNEL)
    assert rec.last_status == "暂无上一频道"

    # Switch to 2 and make it succeed -> history updates now.
    controller.switch_to_channel(2)
    player.start_playing()
    assert controller.current_channel.number == 2
    assert controller.previous_channel.number == 1
    assert saved_settings(store)["last_channel"] == 2
    assert [c.number for c in rec.channel_activated] == [1, 2]

    # Backspace toggles between 2 and 1 only after each success.
    press(controller, ActionType.LAST_CHANNEL)
    assert player.loads[-1][0].endswith("/1.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 1
    assert controller.previous_channel.number == 2
    press(controller, ActionType.LAST_CHANNEL)
    assert player.loads[-1][0].endswith("/2.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 2
    assert controller.previous_channel.number == 1


def test_failed_switch_does_not_change_current_or_previous(tmp_path):
    channels = [channel(1), channel(2)]
    controller, player, clock, store, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    controller.switch_to_channel(2)
    for _ in range(4):
        player.fail()
        if _ < 3:
            clock.advance([2000, 5000, 10000][_])
    assert controller.state == STATE_FAILED
    assert controller.target_channel.number == 2
    assert controller.current_channel.number == 1
    assert controller.previous_channel is None
    assert saved_settings(store)["last_channel"] == 1
    assert [c.number for c in rec.channel_activated] == [1]
    assert rec.last_status == STATUS_FAILED


# -- volume / mute / pause --------------------------------------------------


def test_volume_steps_clamp_mute_and_persist(tmp_path):
    controller, player, _, store, rec = build_controller(
        tmp_path, [channel(1)], settings=Settings(volume=50)
    )
    start_and_play(controller, player)
    press(controller, ActionType.VOLUME_UP)
    assert controller.settings.volume == 51
    assert player.volumes[-1] == 51
    assert rec.volume[-1] == (51, False)
    assert saved_settings(store)["volume"] == 51

    press(controller, ActionType.MUTE)
    assert controller.settings.muted is True
    assert player.mutes[-1] is True
    assert rec.volume[-1] == (51, True)
    assert saved_settings(store)["muted"] is True

    # Adjusting volume while muted unmutes.
    press(controller, ActionType.VOLUME_DOWN)
    assert controller.settings.volume == 50
    assert controller.settings.muted is False
    assert player.mutes[-1] is False
    assert rec.volume[-1] == (50, False)

    for _ in range(52):
        press(controller, ActionType.VOLUME_UP)
    assert controller.settings.volume == 100
    for _ in range(102):
        press(controller, ActionType.VOLUME_DOWN)
    assert controller.settings.volume == 0
    assert saved_settings(store)["volume"] == 0

    press(controller, ActionType.MUTE)
    assert controller.settings.muted is True
    controller.shutdown()
    assert saved_settings(store)["muted"] is True
    assert saved_settings(store)["volume"] == 0


def test_remember_volume_false_preserves_persisted_volume_and_mute(tmp_path):
    settings = Settings(volume=30, muted=False, remember_volume=False)
    controller, player, _, store, _ = build_controller(
        tmp_path, [channel(1)], settings=settings
    )
    start_and_play(controller, player)
    press(controller, ActionType.VOLUME_UP)
    press(controller, ActionType.MUTE)
    assert controller.settings.volume == 31
    assert controller.settings.muted is True
    assert saved_settings(store)["volume"] == 30
    assert saved_settings(store)["muted"] is False
    controller.shutdown()
    assert saved_settings(store)["volume"] == 30
    assert saved_settings(store)["muted"] is False


def test_remember_channel_false_preserves_last_channel(tmp_path):
    settings = Settings(last_channel=1, default_channel=1, remember_channel=False)
    controller, player, _, store, _ = build_controller(
        tmp_path, [channel(1), channel(2)], settings=settings
    )
    start_and_play(controller, player)
    controller.switch_to_channel(2)
    player.start_playing()
    assert controller.current_channel.number == 2
    assert saved_settings(store)["last_channel"] == 1
    controller.shutdown()
    assert saved_settings(store)["last_channel"] == 1


def test_pause_supported_unsupported_and_not_playing(tmp_path):
    controller, player, _, _, rec = build_controller(tmp_path, [channel(1)])
    # Before start, state is idle.
    press(controller, ActionType.PAUSE)
    assert rec.last_status == "当前未在播放"
    start_and_play(controller, player)
    press(controller, ActionType.PAUSE)
    assert controller.is_paused is True
    assert player.paused is True
    assert rec.last_status == STATUS_PAUSED
    press(controller, ActionType.PAUSE)
    assert controller.is_paused is False
    assert rec.last_status == STATUS_RESUMED
    player.pause_supported = False
    press(controller, ActionType.PAUSE)
    assert rec.last_status == STATUS_PAUSE_UNSUPPORTED
    assert controller.is_paused is False


# -- retries / timeouts / stale callbacks ---------------------------------


def test_retry_schedule_backup_source_and_failure_message(tmp_path):
    channels = [
        channel(
            1,
            sources=["https://e.test/main.m3u8", "https://e.test/backup.m3u8"],
        )
    ]
    controller, player, clock, _, rec = build_controller(
        tmp_path, channels, settings=Settings(retry_delays_ms=[2000, 5000, 10000])
    )
    controller.start()
    assert player.loads[0] == ("https://e.test/main.m3u8", 1)
    # Load timeout 10s -> first retry after 2s.
    clock.advance(10000)
    assert rec.last_status == "加载失败，2 秒后重试（1/3）…"
    assert len(player.loads) == 1
    clock.advance(1999)
    assert len(player.loads) == 1
    clock.advance(1)
    assert len(player.loads) == 2
    assert player.loads[-1][0] == "https://e.test/main.m3u8"
    # Retry uses software decoding fallback.
    assert player.hwdecs[-1] == "no"
    # Second failure -> 5s delay.
    player.fail("bad stream")
    assert rec.last_status == "加载失败，5 秒后重试（2/3）…"
    clock.advance(5000)
    assert len(player.loads) == 3
    assert player.hwdecs[-1] == "no"
    # Third failure -> 10s delay.
    clock.advance(10000)
    assert rec.last_status == "加载失败，10 秒后重试（3/3）…"
    clock.advance(10000)
    assert len(player.loads) == 4
    assert player.loads[-1][0] == "https://e.test/main.m3u8"
    # Fourth failure exhausts source and tries backup immediately.
    player.fail("still bad")
    assert len(player.loads) == 5
    assert player.loads[-1][0] == "https://e.test/backup.m3u8"
    assert player.hwdecs[-1] == "auto-safe"
    # Backup source retries 3 times (2s/5s/10s) then gives final failure.
    for delay in (2000, 5000, 10000):
        player.fail()
        clock.advance(delay)
        assert player.loads[-1][0] == "https://e.test/backup.m3u8"
    assert len(player.loads) == 8  # 4 main + 4 backup attempts
    player.fail()
    assert controller.state == STATE_FAILED
    assert rec.last_status == STATUS_FAILED
    assert rec.status[-1][1] == 0  # persistent
    assert rec.channel_activated == []


def test_success_after_retry_commits_history_once(tmp_path):
    controller, player, clock, store, rec = build_controller(
        tmp_path, [channel(1), channel(2)]
    )
    start_and_play(controller, player)
    controller.switch_to_channel(2)
    player.fail()
    clock.advance(2000)
    assert controller.state == STATE_LOADING
    player.start_playing()
    assert controller.state == STATE_PLAYING
    assert controller.current_channel.number == 2
    assert controller.previous_channel.number == 1
    assert saved_settings(store)["last_channel"] == 2
    assert [c.number for c in rec.channel_activated] == [1, 2]
    # Timers are cleared on success.
    assert clock.pending() == 0


def test_switch_during_retry_wait_cancels_old_timer(tmp_path):
    channels = [channel(1), channel(2)]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    controller.start()
    player.fail()
    assert rec.last_status == "加载失败，2 秒后重试（1/3）…"
    clock.advance(1000)
    assert clock.pending() == 1
    press(controller, ActionType.CHANNEL_NEXT)  # immediately switch to 2
    assert player.loads[-1][0].endswith("/2.m3u8")
    loads_after_switch = len(player.loads)
    # Old retry timer must not fire after the delay.
    clock.advance(5000)
    assert len(player.loads) == loads_after_switch
    player.start_playing()
    assert controller.current_channel.number == 2


def test_end_of_file_reconnects_and_buffering_status(tmp_path):
    controller, player, clock, _, rec = build_controller(tmp_path, [channel(1)])
    start_and_play(controller, player)
    req = player.last_request
    player.buffering(True, req)
    assert rec.last_status == STATUS_BUFFERING
    player.buffering(False, req)
    assert rec.last_status == ""
    # Stale buffering request is ignored.
    player.buffering(True, req + 99)
    assert rec.last_status == ""

    player.eof(req)
    assert controller.state == STATE_LOADING
    assert rec.last_status == "播放中断，2 秒后重试（1/3）…"
    assert clock.pending() == 1
    clock.advance(2000)
    assert player.loads[-1][0].endswith("/1.m3u8")
    player.start_playing()
    assert controller.state == STATE_PLAYING
    assert controller.current_channel.number == 1
    assert [c.number for c in rec.channel_activated] == [1]


def test_stale_callbacks_cannot_steal_playback_or_osd(tmp_path):
    channels = [channel(1), channel(2), channel(3)]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    first_req = player.last_request
    controller.switch_to_channel(2)
    second_req = player.last_request
    controller.switch_to_channel(3)
    third_req = player.last_request
    assert len({first_req, second_req, third_req}) == 3
    # Old stream callbacks arrive late and must be ignored.
    osd_before = len(rec.channel_info)
    player.start_playing(first_req)
    player.start_playing(second_req)
    player.fail("stale", request_id=second_req)
    player.eof(first_req)
    player.buffering(True, first_req)
    assert controller.current_channel.number == 1
    assert controller.target_channel.number == 3
    assert controller.state == STATE_LOADING
    assert len(rec.channel_info) == osd_before
    assert [c.number for c in rec.channel_activated] == [1]
    # Let the clock advance, but stay below the final 10s load timeout:
    # stale timers never fire for earlier requests.
    clock.advance(5000)
    assert len(player.loads) == 3
    player.start_playing(third_req)
    assert controller.current_channel.number == 3
    assert controller.state == STATE_PLAYING


def test_rapid_switching_50_times_final_channel_wins(tmp_path):
    channels = [channel(n) for n in range(1, 11)]
    controller, player, clock, _, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    final_number = None
    old_requests = []
    for i in range(50):
        target = (i % 9) + 2  # channels 2..10, never the already-playing 1
        if i % 2 == 0:
            type_number(controller, target)
            press(controller, ActionType.CONFIRM)
        else:
            controller.switch_to_channel(target)
        old_requests.append(player.last_request)
        final_number = target
    final_req = player.last_request
    assert final_number == 6  # i=49 -> 49 % 9 + 2
    assert player.loads[-1][0].endswith("/6.m3u8")
    assert len(old_requests) == 50
    assert len(set(old_requests)) == len(old_requests)  # monotonic unique ids
    assert len(player.loads) == 51
    assert clock.pending() == 1  # only the final load timeout remains
    # Late callbacks from previous channels are all ignored.
    for req in old_requests[:-1]:
        player.start_playing(req)
    assert controller.state == STATE_LOADING
    player.start_playing(final_req)
    assert controller.current_channel.number == final_number
    assert controller.state == STATE_PLAYING
    assert controller.target_channel.number == final_number
    assert clock.pending() == 0
    assert rec.channel_activated[-1].number == final_number


def test_reload_cancels_pending_retry_and_reconnects_same_channel(tmp_path):
    controller, player, clock, _, rec = build_controller(
        tmp_path, [channel(1), channel(2)]
    )
    start_and_play(controller, player)
    controller.switch_to_channel(2)
    player.start_playing()
    requests_before = len(player.loads)
    player.eof()
    assert rec.last_status.startswith("播放中断")
    clock.advance(1000)
    press(controller, ActionType.RELOAD)
    assert rec.last_status == "正在重连…"
    assert len(player.loads) == requests_before + 1
    assert player.loads[-1][0].endswith("/2.m3u8")
    assert clock.pending() == 1  # load timeout only; old retry timer cancelled
    clock.advance(1500)  # old 2s retry would have fired by now
    assert len(player.loads) == requests_before + 1
    player.start_playing()
    assert controller.state == STATE_PLAYING
    assert controller.current_channel.number == 2
    assert controller.previous_channel.number == 1
    # Reloading does not duplicate channel_activated history entries.
    assert [c.number for c in rec.channel_activated] == [1, 2]


def test_reload_from_failed_state_retries_target(tmp_path):
    channels = [channel(1), channel(2)]
    controller, player, clock, _, _ = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    controller.switch_to_channel(2)
    for idx in range(4):
        player.fail()
        if idx < 3:
            clock.advance([2000, 5000, 10000][idx])
    assert controller.state == STATE_FAILED
    press(controller, ActionType.RELOAD)
    assert controller.state == STATE_LOADING
    assert player.loads[-1][0].endswith("/2.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 2


# -- modes: Esc / fullscreen / info / quit ---------------------------------


def test_custom_back_can_still_cancel_input_and_menu(tmp_path):
    settings = Settings(fullscreen=True)
    channels = [channel(1), channel(2)]
    controller, player, clock, store, rec = build_controller(
        tmp_path, channels, settings=settings
    )
    start_and_play(controller, player)
    press(controller, ActionType.CONFIRM)  # menu open
    digit(controller, 1)
    assert controller.menu_open and controller.numeric_digits == "1"
    press(controller, ActionType.BACK)  # cancel numeric only
    assert controller.numeric_digits == ""
    assert controller.menu_open is True
    press(controller, ActionType.BACK)  # close menu
    assert controller.menu_open is False
    press(controller, ActionType.BACK)  # nothing left to cancel
    assert not rec.quit
    assert saved_settings(store)["fullscreen"] is True


def test_show_info_and_channels_changed_and_quit(tmp_path):
    channels = [channel(1), channel(2)]
    controller, player, _, store, rec = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    rec.channel_info.clear()
    press(controller, ActionType.SHOW_INFO)
    assert [c.number for c in rec.channel_info] == [1]
    # I while menu/numeric open still shows info and keeps menu timer reset.
    press(controller, ActionType.CONFIRM)
    digit(controller, 2)
    press(controller, ActionType.SHOW_INFO)
    assert controller.menu_open and controller.numeric_digits == "2"
    # Quit always works even with menu and numeric input active.
    press(controller, ActionType.QUIT)
    assert rec.quit == 1
    assert saved_settings(store)["volume"] == 50
    controller.shutdown()
    controller.shutdown()
    assert player.released is True
    controller.handle_action(Action(ActionType.CHANNEL_NEXT))
    assert len(player.loads) == 1  # ignored after shutdown


def test_slow_disk_does_not_block_tuning_and_exit_flushes_latest_snapshot(tmp_path, monkeypatch):
    from threading import Event, get_ident

    controller, player, _, store, rec = build_controller(
        tmp_path, [channel(1), channel(2), channel(3)], background_saves=True
    )
    original = store.save_settings_dict
    started, release = Event(), Event()
    writes = []

    def slow_save(data):
        writes.append((get_ident(), data))
        started.set()
        if not release.wait(3):
            raise RuntimeError("Write blocked the GUI")
        original(data)

    monkeypatch.setattr(store, "save_settings_dict", slow_save)
    try:
        start_and_play(controller, player)
        assert started.wait(1) and writes[0][0] != get_ident()
        controller.switch_to_channel(2)
        player.start_playing()
        press(controller, ActionType.VOLUME_UP)
        press(controller, ActionType.MUTE)
        controller.switch_to_channel(3)  # no picture yet, must not be saved
        assert [c.number for c in rec.channel_activated] == [1, 2]
        assert len(writes) == 1
        assert writes[0][1]["last_channel"] == 1 and writes[0][1]["volume"] == 50
    finally:
        release.set()
        controller.shutdown()
    assert [data["last_channel"] for _, data in writes] in ([1, 2], [1, 2, 2])
    assert len({thread for thread, _ in writes}) == 1
    data = saved_settings(store)
    assert (data["last_channel"], data["volume"], data["muted"]) == (2, 51, True)
    assert not list(store.user_dir.glob("*.tmp"))


def test_background_writer_recovers_after_a_failed_save(tmp_path, monkeypatch):
    from threading import Event

    controller, player, _, store, _ = build_controller(
        tmp_path, [channel(1), channel(2)], background_saves=True
    )
    original = store.save_settings_dict
    failed = Event()

    def fail_once(data):
        if not failed.is_set():
            failed.set()
            raise OSError("disk busy")
        original(data)

    monkeypatch.setattr(store, "save_settings_dict", fail_once)
    try:
        start_and_play(controller, player)
        assert failed.wait(1)
        controller.switch_to_channel(2)
        player.start_playing()
    finally:
        controller.shutdown()
    assert saved_settings(store)["last_channel"] == 2


def test_shutdown_saves_last_successful_channel(tmp_path):
    channels = [channel(1), channel(2)]
    controller, player, _, store, _ = build_controller(tmp_path, channels)
    start_and_play(controller, player)
    controller.switch_to_channel(2)
    player.start_playing()
    press(controller, ActionType.VOLUME_UP)
    controller.shutdown()
    data = saved_settings(store)
    assert data["last_channel"] == 2
    assert data["volume"] == 51
    assert data["muted"] is False
    assert player.released is True
    # Atomic write leaves no temporary files behind.
    assert list(store.user_dir.glob("*.tmp")) == []


def test_official_browser_changes_channels_without_passing_webpage_to_mpv(tmp_path):
    from PySide6.QtCore import QObject, Signal
    from minttv.channels.manager import ChannelManager
    from minttv.controller import STATE_WEB, AppController

    class FakeBrowser(QObject):
        ready = Signal(int)
        failed = Signal(int)
        closed = Signal(int)
        action = Signal(object)

        def __init__(self):
            super().__init__()
            self.loads = []
            self.released = False
            self.volume = None

        def open(self, url, request):
            self.loads.append((url, request))

        def set_volume(self, volume, muted):
            self.volume = (volume, muted)

        def stop(self):
            pass

        def release(self):
            self.released = True

    pages = {n: f"https://tv.cctv.com/live/cctv{n}/" for n in (1, 13)}
    channels = [
        channel(1, name="CCTV-1 综合", sources=[]),
        channel(13, name="CCTV-13 新闻", sources=[]),
        channel(21),
    ]
    base, player, clock, store, _ = build_controller(tmp_path, channels)
    browser = FakeBrowser()
    manager = ChannelManager(channels, official_pages=pages)
    controller = AppController(
        manager, store, base.settings, player, clock=clock, browser=browser
    )

    controller.start()
    assert browser.loads[0][0] == pages[1] and not player.loads
    first_request = browser.loads[-1][1]
    type_number(controller, 13)
    press(controller, ActionType.CONFIRM)
    assert browser.loads[-1][0] == pages[13]
    browser.ready.emit(first_request)
    assert controller.state == STATE_LOADING
    browser.ready.emit(browser.loads[-1][1])
    assert controller.state == STATE_WEB and controller.current_channel.number == 13
    press(controller, ActionType.VOLUME_UP)
    assert browser.volume == (51, False)
    press(controller, ActionType.MUTE)
    assert browser.volume == (51, True)
    assert saved_settings(store)["last_channel"] == 13
    browser.action.emit(Action(ActionType.CHANNEL_NEXT))
    assert player.loads[-1][0].endswith("/21.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 21
    assert controller.previous_channel.number == 13
    controller.shutdown()
    assert browser.released
