import logging
import sys
import types

import pytest

from minttv.player.mpv_player import MPVPlayer


class FakeEvent:
    def __init__(self, data=None):
        self.data = data


class FakeData:
    def __init__(self, reason=0, error=0, playlist_entry_id=0):
        self.reason = reason
        self.error = error
        self.playlist_entry_id = playlist_entry_id


def install_fake_mpv(monkeypatch):
    instances = []

    class FakeMPV:
        def __init__(self, **kwargs):
            self.init_kwargs = kwargs
            self.commands = []
            self.handlers = {}
            self.observers = {}
            self.pause = kwargs.get("pause", False)
            self.volume = 100
            self.mute = False
            self.hwdec = kwargs.get("hwdec")
            self.fail_load = False
            self.terminated = 0
            instances.append(self)

        def event_callback(self, name):
            def decorator(func):
                self.handlers[name] = func
                return func

            return decorator

        def observe_property(self, name, callback):
            self.observers[name] = callback

        def command(self, *args):
            if args and args[0] == "loadfile" and self.fail_load:
                raise RuntimeError("load failed for https://x.test?token=SECRET")
            self.commands.append(args)

        def terminate(self):
            self.terminated += 1

    class FakeEndFile:
        EOF = 0
        RESTARTED = 1
        ABORTED = 2
        QUIT = 3
        ERROR = 4
        REDIRECT = 5

    module = types.ModuleType("mpv")
    module.MPV = FakeMPV
    module.MpvEventEndFile = FakeEndFile
    module.MPV_VERSION = "fake"
    module._mpv_error_string = lambda code: {
        -4: "Failed to open https://x.test/live?token=SECRET"
    }.get(code, f"error {code}")
    monkeypatch.setitem(sys.modules, "mpv", module)
    return FakeMPV, FakeEndFile, instances


def make_player(monkeypatch, logger=None, **kwargs):
    FakeMPV, EndFile, instances = install_fake_mpv(monkeypatch)
    player = MPVPlayer(12345, hardware_decoding="auto-safe", logger=logger, **kwargs)
    return player, instances[0], EndFile


def test_active_drop_telemetry_and_native_preview_lifetime(monkeypatch):
    player, mpv, _ = make_player(monkeypatch)
    for name, count in (("frame-drop-count", 3), ("decoder-frame-drop-count", 1)):
        mpv.observers[name](name, count)
    assert player.dropped_frames == 4
    mpv.observers["frame-drop-count"]("frame-drop-count", None)
    assert player.dropped_frames == 1
    pending = []
    mpv.command_async = lambda *args, callback: pending.append(callback)
    received = []
    player.preview.connect(lambda request, frame: received.append((request, frame)))
    player.request_preview(24)
    pending[0](None, {"format": "bgr0"})
    assert received == [(24, {"format": "bgr0"})]
    player.release()
    pending[0](None, {})
    assert len(received) == 1


def start_file(fake, entry=1):
    fake.handlers["start-file"](FakeEvent(FakeData(playlist_entry_id=entry)))


def playback_restart(fake):
    fake.handlers["playback-restart"](FakeEvent())


def end_file(fake, reason, entry=1, error=0):
    fake.handlers["end-file"](FakeEvent(FakeData(reason, error, entry)))


def test_init_options_and_callbacks(monkeypatch):
    player, fake, end = make_player(monkeypatch)
    opts = fake.init_kwargs
    assert opts["wid"] == 12345
    assert opts["vo"] == "gpu"
    assert opts["hwdec"] == "auto-safe"
    assert opts["input_default_bindings"] is False
    assert opts["input_vo_keyboard"] is False
    assert opts["osc"] is False
    assert opts["osd_level"] == 0
    assert opts["terminal"] is False
    assert set(fake.handlers) == {"start-file", "end-file", "playback-restart"}
    assert "paused-for-cache" in fake.observers


def test_load_start_and_playback_signal_once(monkeypatch):
    player, fake, end = make_player(monkeypatch)
    started = []
    failed = []
    player.playback_started.connect(started.append)
    player.load_failed.connect(lambda req, msg: failed.append((req, msg)))
    player.load("https://cdn.test/live.m3u8", 7)
    assert ("loadfile", "https://cdn.test/live.m3u8", "replace") in fake.commands
    assert fake.pause is False
    assert started == []  # waiting for mpv's start-file + playback-restart
    start_file(fake, entry=11)
    playback_restart(fake)
    assert started == [7]
    # Repeated playback-restart (e.g. after pause/unpause) is not re-emitted.
    playback_restart(fake)
    assert started == [7]
    end_file(fake, end.ERROR, entry=11, error=-4)
    assert failed == [(7, "Failed to open https://x.test")]
    assert started == [7]


def test_end_file_error_eof_and_stale_events(monkeypatch):
    player, fake, end = make_player(monkeypatch)
    failed, eofs = [], []
    player.load_failed.connect(lambda r, m: failed.append((r, m)))
    player.end_of_file.connect(eofs.append)
    player.load("https://cdn.test/a.m3u8", 1)
    player.load("https://cdn.test/b.m3u8", 2)
    # Old stream's error arriving before the new file starts is ignored.
    end_file(fake, end.ERROR, entry=10, error=-4)
    assert failed == []
    start_file(fake, entry=20)
    playback_restart(fake)
    # Mismatched entry id is ignored.
    end_file(fake, end.ERROR, entry=10, error=-4)
    assert failed == []
    # EOF for the active entry is reported as end_of_file.
    end_file(fake, end.EOF, entry=20)
    assert eofs == [2]
    assert failed == []
    # No further events for the finished request are emitted.
    end_file(fake, end.EOF, entry=20)
    assert eofs == [2]

    # Aborted/redirect reasons are ignored.
    player.load("https://cdn.test/c.m3u8", 3)
    start_file(fake, entry=30)
    end_file(fake, end.ABORTED, entry=30)
    end_file(fake, end.REDIRECT, entry=30)
    assert failed == [] and eofs == [2]
    end_file(fake, end.ERROR, entry=30, error=-4)
    assert len(failed) == 1 and failed[0][0] == 3


def test_stop_clears_active_request_and_ignores_late_callbacks(monkeypatch):
    player, fake, end = make_player(monkeypatch)
    started, failed = [], []
    player.playback_started.connect(started.append)
    player.load_failed.connect(lambda r, m: failed.append(r))
    player.load("https://cdn.test/a.m3u8", 1)
    start_file(fake, entry=5)
    player.stop()
    assert fake.commands[-1] == ("stop",)
    playback_restart(fake)
    end_file(fake, end.ERROR, entry=5, error=-4)
    assert started == [] and failed == []
    # A new load works after stop.
    player.load("https://cdn.test/b.m3u8", 2)
    start_file(fake, entry=6)
    playback_restart(fake)
    assert started == [2]
    end_file(fake, end.ERROR, entry=6, error=-4)
    assert failed == [2]


def test_buffering_observer_dedupes_and_respects_request(monkeypatch):
    player, fake, end = make_player(monkeypatch)
    events = []
    player.buffering_changed.connect(lambda r, b: events.append((r, b)))
    observer = fake.observers["paused-for-cache"]
    observer("paused-for-cache", True)  # no active request yet
    assert events == []
    player.load("https://cdn.test/a.m3u8", 4)
    observer("paused-for-cache", None)
    observer("paused-for-cache", True)
    observer("paused-for-cache", True)
    observer("paused-for-cache", False)
    assert events == [(4, True), (4, False)]
    player.stop()
    observer("paused-for-cache", True)
    assert events == [(4, True), (4, False)]


def test_volume_mute_hwdec_and_pause_controls(monkeypatch):
    player, fake, end = make_player(monkeypatch)
    player.set_volume(55)
    assert fake.volume == 55
    player.set_volume(999)
    assert fake.volume == 100
    player.set_volume(-5)
    assert fake.volume == 0
    player.set_muted(True)
    assert fake.mute is True
    player.set_muted(False)
    assert fake.mute is False
    player.set_hardware_decoding("no")
    assert fake.hwdec == "no"

    assert player.toggle_pause() is True
    assert fake.pause is True and player.is_paused() is True
    assert player.toggle_pause() is False
    assert fake.pause is False and player.is_paused() is False
    assert player.set_paused(True) is True
    assert player.is_paused() is True
    # Loading a new stream resets pause.
    player.load("https://cdn.test/a.m3u8", 1)
    assert fake.pause is False
    assert player.is_paused() is False


def test_load_failure_and_release(monkeypatch):
    player, fake, end = make_player(monkeypatch)
    failed = []
    player.load_failed.connect(lambda r, m: failed.append((r, m)))
    fake.fail_load = True
    player.load("https://cdn.test/a.m3u8", 9)
    assert len(failed) == 1
    assert failed[0][0] == 9
    # Backend detail is already sanitised: no token in logs or error strings.
    assert "SECRET" not in failed[0][1]
    assert "x.test" in failed[0][1]
    fake.fail_load = False
    player.load("https://cdn.test/b.m3u8", 10)
    player.release()
    assert fake.commands[-1] == ("stop",)
    assert fake.terminated == 1
    player.release()
    assert fake.terminated == 1  # idempotent
    # All controls are ignored after release.
    player.load("https://cdn.test/c.m3u8", 11)
    player.set_volume(10)
    player.set_muted(True)
    player.set_hardware_decoding("auto")
    assert player.set_paused(True) is None
    assert player.toggle_pause() is None
    assert fake.volume == 100  # unchanged after release


def test_player_redacts_tokens_in_logs(monkeypatch):
    logger = logging.getLogger("minttv.test.player")
    logger.handlers.clear()
    records = []

    class ListHandler(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = ListHandler()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    player, fake, end = make_player(monkeypatch, logger=logger)
    player.load("https://cdn.test/live.m3u8?token=TOPSECRET&auth_key=ALSOSECRET", 1)
    fake.init_kwargs["log_handler"](
        "warn", "ffmpeg", "failed https://cdn.test/live?token=LEAKED"
    )
    text = "\n".join(records)
    assert "TOPSECRET" not in text
    assert "ALSOSECRET" not in text
    assert "LEAKED" not in text
    assert "cdn.test" in text
    assert "live.m3u8" not in text
    logger.removeHandler(handler)


def test_cctv_notice_recheck_requires_same_silent_request():
    from types import SimpleNamespace
    from minttv.player.official_browser import OfficialBrowser

    probes = []
    browser = SimpleNamespace(_request=12, _audio_playing=False,
                              fullscreen_video=lambda verify_only: probes.append(verify_only))
    OfficialBrowser._check_programme(browser, 11)
    browser._audio_playing = True
    OfficialBrowser._check_programme(browser, 12)
    assert not probes
    browser._audio_playing = False
    OfficialBrowser._check_programme(browser, 12)
    assert probes == [True]


def test_cctv_fullscreen_uses_video_control_and_recognizes_an_expanded_player():
    from types import SimpleNamespace

    from minttv.player.cctv_fullscreen import find_click_point

    class Accessible:
        def __init__(self, element_id, dimensions, children=()):
            self.element_id = element_id
            self.dimensions = dimensions
            self.children = children

        def get_role_name(self):
            return "section"

        def get_child_count(self):
            return len(self.children)

        def get_child_at_index(self, index):
            return self.children[index]

        def get_attributes(self):
            return {"id": self.element_id}

        def get_component_iface(self):
            return self

        def get_extents(self, _coordinates):
            x, y, width, height = self.dimensions
            return SimpleNamespace(x=x, y=y, width=width, height=height)

    page_button = Accessible("player_pagefullscreen_player", (800, 650, 35, 32))
    video_button = Accessible("player_fullscreen_player", (840, 650, 35, 32))
    player = Accessible("player", (100, 150, 780, 540), (page_button, video_button))
    assert find_click_point(player, (1920, 1080), 0) == (857, 666)

    video_button.dimensions = (-1, -1, -1, -1)
    assert find_click_point(player, (1920, 1080), 0) is None

    player.dimensions = (0, 0, 1920, 1080)
    assert find_click_point(player, (1920, 1080), 0) == "fullscreen"


def test_official_browser_does_not_poll_x11_after_a_key_closes_the_window():
    from types import SimpleNamespace

    from Xlib import X

    from minttv.input.actions import Action, ActionType
    from minttv.input.volume_keys import VolumeKeys
    from minttv.player.official_browser import OfficialBrowser

    window = object()
    browser = SimpleNamespace(_window=window, _released=False, _volume_keys=VolumeKeys(None),
                              _keys={(24, 4): Action(ActionType.QUIT)})

    def pending_events():
        assert browser._window is not None
        return 1

    def close_window(action):
        assert action == Action(ActionType.QUIT)
        browser._window = None
        browser._released = True

    browser._display = SimpleNamespace(
        pending_events=pending_events,
        next_event=lambda: SimpleNamespace(type=X.KeyPress, window=window, detail=24, state=4),
    )
    browser.action = SimpleNamespace(emit=close_window)
    OfficialBrowser._poll(browser)
    assert browser._released


def test_browser_mixer_scopes_gain_to_the_minttv_process():
    from minttv.player.browser_audio import owned_streams, smoothed_gain

    ours = {"index": 2, "properties": {"application.process.id": "42"}}
    other = {"index": 3, "properties": {"application.process.id": "420"}}
    assert owned_streams([ours, other], 42) == [ours]
    assert smoothed_gain(0.0, 1.0) == 1.0
    assert 1 < smoothed_gain(0.06, 1.0) < 2
    assert 0.4 < smoothed_gain(0.8, 1.0) < 1


def test_decoded_audio_readiness_is_independent_of_user_mute(monkeypatch):
    player, fake, _ = make_player(monkeypatch)
    fake.audio_out_params = None
    assert not player.audio_ready()
    fake.audio_out_params = {"samplerate": 48000}
    player.set_muted(True)
    assert player.audio_ready()


def test_normalization_limits_quiet_to_loud_spread():
    import re
    import shutil
    import subprocess
    from minttv.player.mpv_player import AUDIO_FILTER

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg CLI is optional")
    levels = []
    for db in (-45, -35, -25, -18, -12):
        # ffmpeg's default sine is -21.07 dBFS RMS.
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-hide_banner", "-f", "lavfi", "-i",
            f"sine=f=440:d=4,volume={db+21.07}dB", "-af", AUDIO_FILTER + ",astats",
            "-f", "null", "-",
        ], capture_output=True, text=True, check=True, timeout=8)
        levels.append(float(re.findall(r"RMS level dB: (-?[.0-9]+)", result.stderr)[-1]))
    assert max(levels) - min(levels) < 4, levels


def test_browser_waits_for_observed_sink_before_unmute(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio

    mixer = BrowserAudio()
    monkeypatch.setattr(mixer, "_apply_next", lambda: None)
    mixer.set_output("speakers")
    mixer._output_index = 9
    stream = {"index": 42, "sink": 2, "mute": True, "corked": False}
    for _ in range(2):
        mixer._adjust_streams([stream])
        assert mixer._commands == [["move-sink-input", "42", "9"]]
    mixer._adjust_streams([{**stream, "sink": 9}])
    assert mixer._commands == [["set-sink-input-mute", "42", "0"]]
    mixer.gate(True)
    mixer.set_output("standby")
    mixer._output_index = 2
    mixer._adjust_streams([{**stream, "mute": False, "sink": 9}])
    assert mixer._commands == [["set-sink-input-mute", "42", "1"], ["move-sink-input", "42", "2"]]
    mixer.release()


def test_browser_never_unmutes_previous_station_during_navigation(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio

    mixer = BrowserAudio()
    monkeypatch.setattr(mixer, "_apply_next", lambda: None)
    mixer._expected_channel = 1
    mixer._adjust_streams([dict(index=5, sink=3, mute=False, corked=False,
                                properties={"media.name": "CCTV-13 新闻"})])
    assert mixer._commands == [["set-sink-input-mute", "5", "1"]]
    mixer.release()


def test_unmute_during_buffering_only_restores_the_known_foreground_track(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio

    mixer = BrowserAudio()
    monkeypatch.setattr(mixer, "_apply_next", lambda: None)
    mixer.set_output("speakers")
    mixer._output_index = 7
    heard = []
    mixer.playing.connect(lambda: heard.append(True))
    mixer.inactive.connect(lambda: heard.append(False))
    track = dict(index=42, sink=7, mute=True, corked=True)
    mixer._adjust_streams([track])
    assert not mixer._commands
    mixer.set_volume(50, True)
    mixer._adjust_streams([{**track, "corked": False}])
    mixer.set_volume(50, False)
    mixer._adjust_streams([track, {**track, "index": 43}])
    assert mixer._commands == [["set-sink-input-mute", "42", "0"]]
    assert heard == [False, True, False] and mixer._sample_factor == 0
    mixer.gate(True)
    mixer._adjust_streams([{**track, "mute": False}])
    assert mixer._commands == [["set-sink-input-mute", "42", "1"]]
    mixer.release()


def test_standby_mutes_before_parking_and_quick_return_cancels_park(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio

    mixer = BrowserAudio()
    monkeypatch.setattr(mixer, "_apply_next", lambda: None)
    mixer._sink_indices = {"speakers": 9, "private": 2}
    row = dict(index=42, sink=9, mute=False, corked=False)
    mixer.set_output("speakers", gated=False)
    mixer._adjust_streams([row])
    mixer.set_output("private", gated=True)
    mixer._adjust_streams([row])
    assert mixer._park.isActive()
    assert mixer._commands == [["set-sink-input-mute", "42", "1"]]
    mixer._adjust_streams([{**row, "mute": True}])
    assert not mixer._commands
    mixer.set_output("speakers", gated=False)
    assert not mixer._park.isActive()
    mixer._adjust_streams([{**row, "mute": True}])
    assert mixer._commands == [["set-sink-input-mute", "42", "0"]]
    mixer.set_output("private", gated=True)
    mixer._park.stop()  # simulate expiration
    mixer._adjust_streams([{**row, "mute": True}])
    assert mixer._commands == [["move-sink-input", "42", "2"]]
    mixer.release()
    assert not mixer._sink_indices and not mixer._park.isActive()


def test_mixer_rechecks_default_and_forgets_disconnected_sinks(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio

    mixer = BrowserAudio()
    mixer._pid = mixer._query_pid = 12345
    mixer._pactl = "pactl"
    started = []
    monkeypatch.setattr(mixer, "_run", lambda kind, args: started.append(kind))
    monkeypatch.setattr(mixer._query, "readAllStandardOutput", lambda: b"speakers\n")
    mixer._sink_indices = {"speakers": 9, "private": 2}
    mixer.set_output("private", gated=True)
    mixer.set_volume(45, False)
    assert started == ["streams"]
    mixer.set_output("@DEFAULT_SINK@", gated=False)
    assert started[-1] == "default" and mixer._output_index is None
    mixer._command = "default"
    mixer._queried(0, None)
    assert mixer._output_index == 9 and started[-1] == "streams"
    mixer._command = "mix"
    mixer._mix_command = ["move-sink-input", "42", "9"]
    mixer._queried(1, None)
    assert not mixer._sink_indices and mixer._output_index is None
    mixer._poll()
    assert started[-1] == "default"
    mixer.release()


def test_failed_mute_rechecks_owned_streams_before_more_commands(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio

    mixer = BrowserAudio()
    mixer._pid = mixer._query_pid = 12345
    mixer._pactl = "pactl"
    started = []
    monkeypatch.setattr(mixer, "_run", lambda kind, args: started.append(kind))
    mixer._stream = dict(index=42, sink=9, mute=False, corked=False)
    # Start muting even if the private sink needs to be resolved again.
    mixer.set_output("private", gated=True)
    assert started == ["streams"] and mixer._park.isActive()
    mixer._output_index = 2
    mixer._command = "mix"
    mixer._mix_command = ["set-sink-input-mute", "42", "1"]
    mixer._commands = [["set-sink-input-mute", "41", "0"]]
    mixer._queried(1, None)
    assert not mixer._commands and not mixer._park.isActive()
    assert mixer._verify.isActive()
    mixer.release()


def test_inflight_input_list_obeys_latest_route(monkeypatch):
    from minttv.player.browser_audio import BrowserAudio, QProcess

    mixer = BrowserAudio()
    mixer._sink_indices = {"speakers": 9, "private": 2}
    mixer._command = "streams"
    mixer._commands = [["set-sink-input-mute", "42", "0"]]
    with monkeypatch.context() as patch:
        patch.setattr(mixer._query, "state", lambda: QProcess.ProcessState.Running)
        mixer.set_output("private", gated=True)
        assert not mixer._refresh_pending and not mixer._commands
        assert mixer._output_index == 2 and mixer._gated
        mixer.set_output("@DEFAULT_SINK@", gated=False)
        assert mixer._refresh_pending and mixer._output_index is None
    mixer.release()
