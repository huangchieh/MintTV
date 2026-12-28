"""Playback budgets are derived from the viewer's own recent observations."""

import pytest

from minttv.core.preload import PreloadPolicy, SystemLoad, SystemMonitor

GIB = 1024**2
OK = SystemLoad(26, 5 * GIB, 16 * GIB)


def test_proc_counters_use_delta_reclaimable_memory_and_exclude_double_counted_guest(tmp_path):
    monitor = SystemMonitor(tmp_path)
    (tmp_path / "meminfo").write_text("MemFree: 1 kB\nMemTotal: 500 kB\nMemAvailable: 200 kB\n")
    (tmp_path / "stat").write_text("cpu  11 1 2 10 5 1 0 0 2 2\ncpu0  1 2 3 4 5 6 7 8")
    assert monitor.sample() == SystemLoad(None, 200, 500)
    (tmp_path / "stat").write_text("cpu  21 1 7 70 15 6 10 0 20 10")
    load = monitor.sample()
    assert load.cpu_percent == pytest.approx(30)
    assert load.memory_percent == 40
    assert monitor.sample().cpu_percent is None  # no time elapsed
    (tmp_path / "stat").write_text("bad")
    (tmp_path / "meminfo").write_text("MemTotal: bad")
    assert monitor.sample() == SystemLoad()
    assert not SystemMonitor(tmp_path / "unavailable").sample().spare


def directional_policy():
    policy = PreloadPolicy()
    policy.step(1, 0, warm=True)
    policy.step(1, 900, warm=False)
    return policy


@pytest.mark.parametrize("load,expected", [
    (SystemLoad(69.99, 3 * GIB, 15 * GIB), 4),  # exactly 20 percent
    (SystemLoad(70, 4 * GIB, 12 * GIB), 3),
    (SystemLoad(15, 2 * GIB, 8 * GIB), 3),
    (SystemLoad(15, 3 * GIB - 1, 15 * GIB), 3),
    (SystemLoad(None, 4 * GIB, 10 * GIB), 3),
    (SystemLoad(10, None, None), 3),
])
def test_optional_slot_requires_all_thresholds(load, expected):
    policy = directional_policy()
    policy.sample(1000, load)
    assert policy.budget(1000, "mpv") == expected
    assert policy.budget(4001, "mpv") <= 3  # an old reading proves nothing
    assert policy.budget(1000, None) <= 3


def test_step_window_expiry_reverse_and_slow_surfing():
    policy = PreloadPolicy()
    policy.step(-1, 0, warm=True)
    policy.sample(500, OK)
    assert policy.budget(500, "official") == 3
    policy.step(-1, 10001, warm=False)
    policy.sample(10001, OK)
    assert policy.budget(10001, "official") == 3
    policy.step(-1, 20001, warm=False)
    policy.sample(20001, OK)
    assert policy.budget(20001, "official") == 4
    policy.observe_cost("official", 10000)
    policy.sample(40000, OK)
    assert policy.budget(40000, "official") == 4
    assert policy.budget(40001, "official") == 3
    policy.step(1, 40002, warm=True)
    policy.step(1, 42102, warm=True)
    policy.sample(42102, OK)
    policy.observe_cost("mpv", 500)
    assert policy.budget(42102, "mpv") == 3  # the adjacent tuner already keeps up
    assert policy.budget(42102, "official") == 4
    policy.step(-1, 42103, warm=True)
    assert policy.budget(42103, "official") == 3
    policy.step(0, 42105, warm=True)
    assert policy.direction == 0 and policy.interval is None


def test_repeated_short_interruptions_restore_one_neighbour_at_a_time():
    policy = directional_policy()
    policy.sample(1000, OK)
    policy.buffering(1000, True)
    policy.buffering(3300, False)
    policy.buffering(4800, True)
    assert policy.budget(4800, "mpv") == 1
    policy.buffering(5600, False)
    assert policy.budget(24799, "mpv") == 1
    assert policy.budget(24800, "mpv") == 2
    assert policy.budget(34800, "mpv") == 3
    assert policy.buffer_events == 2 and policy.buffer_ms(35000) == 3100


def test_pressure_and_dropped_frames_have_hysteresis():
    policy = directional_policy()
    policy.observe_cost("mpv", 1300)
    policy.sample(1000, OK)
    assert policy.budget(1000, "mpv") == 4
    policy.sample(2000, OK, 1)
    assert policy.budget(2000, "mpv") == 3
    policy.sample(3000, OK, 2)
    assert policy.budget(3000, "mpv") == 2
    policy.sample(6000, SystemLoad(94, 4 * GIB, 8 * GIB))
    assert policy.budget(6000, "mpv") == 1
    assert policy.drops == 3
    policy.sample(10000, OK)
    assert policy.budget(10000, "mpv") == 1
    policy.sample(11000, OK)
    assert policy.budget(11000, "mpv") == 3
    policy.sample(16000, OK)
    assert policy.budget(16000, "mpv") == 4


def test_buffer_accounting_and_cooldown_are_independent_of_cpu():
    policy = directional_policy()
    policy.observe_cost("official", 2500)
    policy.sample(1000, OK)
    policy.buffering(1001, True)
    policy.buffering(1150, True)
    assert policy.budget(1200, "official") == 3
    assert policy.buffer_events == 1 and policy.buffer_ms(1400) == 399
    policy.buffering(1801, False)
    policy.buffering(2001, False)
    assert policy.buffer_ms(4200) == 800
    policy.sample(11700, OK)
    assert policy.budget(11700, "official") == 3
    assert policy.budget(11801, "official") == 4
