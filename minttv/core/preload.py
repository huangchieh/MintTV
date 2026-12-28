"""Decide how much work is safe and useful while a live channel is playing."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SystemLoad:
    cpu_percent: float | None = None
    available_kib: int | None = None
    total_kib: int | None = None

    @property
    def memory_percent(self) -> float | None:
        if self.available_kib is None or not self.total_kib:
            return None
        return self.available_kib * 100 / self.total_kib

    @property
    def pressure(self) -> bool:
        return (self.cpu_percent is not None and self.cpu_percent >= 70
                or self.available_kib is not None and self.available_kib <= 2 * 1024**2
                or self.memory_percent is not None and self.memory_percent < 20)

    @property
    def spare(self) -> bool:
        return self.cpu_percent is not None and self.memory_percent is not None and not self.pressure


class SystemMonitor:
    """Read system-wide CPU deltas and reclaimable memory once per second."""

    def __init__(self, proc: Path | None = None):
        self._windows = proc is None and sys.platform == "win32"
        self._darwin = proc is None and sys.platform == "darwin"
        self.proc = proc if proc is not None else Path("/proc")
        self._previous = None

    def _cpu_percent(self, total: int, idle: int) -> float | None:
        previous, self._previous = self._previous, (total, idle)
        if previous is not None:
            before, previous_idle = previous
            if total > before and idle >= previous_idle:
                return max(0., 100 * (1 - (idle - previous_idle) / (total - before)))
        return None

    def _windows_sample(self) -> SystemLoad:
        import ctypes as ct

        # FILETIME is a pair of adjacent 32-bit integers. Kernel time
        # includes idle time, so total CPU time is kernel + user.
        idle, kernel, user = (ct.c_uint64() for _ in range(3))
        api = ct.windll.kernel32
        if api.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user)):
            cpu = self._cpu_percent(kernel.value + user.value, idle.value)
        else:
            self._previous = cpu = None

        class MemoryStatus(ct.Structure):
            _fields_ = (("length", ct.c_uint32), ("load", ct.c_uint32),
                        ("total", ct.c_uint64), ("available", ct.c_uint64),
                        ("pagefile_and_virtual", ct.c_uint64 * 5))

        memory = MemoryStatus(ct.sizeof(MemoryStatus))
        if not api.GlobalMemoryStatusEx(ct.byref(memory)):
            return SystemLoad(cpu)
        return SystemLoad(cpu, memory.available // 1024, memory.total // 1024)

    def sample(self) -> SystemLoad:
        if self._windows:
            return self._windows_sample()
        if self._darwin:
            try:
                import psutil

                ticks = psutil.cpu_times()
                memory = psutil.virtual_memory()
                cpu = self._cpu_percent(round(1000 * sum(ticks)), round(1000 * ticks.idle))
                return SystemLoad(cpu, memory.available // 1024, memory.total // 1024)
            except (ImportError, OSError, RuntimeError):
                return SystemLoad()
        cpu = None
        try:
            with (self.proc / "stat").open() as stream:
                # guest and guest_nice are already in user and nice.
                ticks = [int(v) for v in stream.readline().split()[1:9]]
            cpu = self._cpu_percent(sum(ticks), ticks[3] + ticks[4])
        except (OSError, ValueError, IndexError):
            self._previous = None
        try:
            memory = {key: int(value.split()[0])
                      for line in (self.proc / "meminfo").read_text().splitlines()
                      for key, _, value in [line.partition(":")] if key in {"MemAvailable", "MemTotal"}}
        except (OSError, ValueError, IndexError):
            memory = {}
        return SystemLoad(cpu, memory.get("MemAvailable"), memory.get("MemTotal"))


class PreloadPolicy:
    """A budget including the foreground. Times use the controller's monotonic ms."""

    PREDICT_MS = 10_000
    IDLE_MS = 20_000
    RECOVER_MS = 5_000

    def __init__(self):
        self.load = SystemLoad()
        self.direction = 0
        self.last_step = None
        self.interval = None
        self._last_miss = None
        self._sample_at = None
        self._last_pressure = None
        self._pressure_since = None
        self._stable_after = 0
        self._budget = 3
        self._cost = {}
        self._buffer_start = self._last_recovery = None
        self._network_hold_until = None
        self.buffer_events = self._buffer_ms = self.drops = 0
        self.switches = self.hits = self.predicted_hits = 0

    def step(self, direction: int, now: int, *, warm: bool) -> None:
        if direction and direction == self.direction and now - self.last_step <= self.PREDICT_MS:
            self.interval = now - self.last_step
            if not warm:
                self._last_miss = now
        else:
            self.interval = self._last_miss = None
        self.last_step = now if direction else None
        self.direction = direction

    def observe_cost(self, backend: str, elapsed_ms: float) -> None:
        # Prefer recent load times on this machine, never a universal bandwidth
        # estimate. A timeout or a retry must not inflate the estimate forever.
        cost = min(10_000, max(0, elapsed_ms))
        self._cost[backend] = .6 * self._cost.get(backend, cost) + .4 * cost

    def sample(self, now: int, load: SystemLoad, drops: int = 0) -> None:
        self.load = load
        self._sample_at = now
        self.drops += drops
        if load.pressure or drops:
            self._stable_after = now + self.PREDICT_MS
            if self._pressure_since is None:
                self._pressure_since = now
            self._last_pressure = now
            # Shed prediction on the first signal, the less useful neighbour
            # after another sample and all background work on severe overload.
            duration = now - self._pressure_since
            if duration >= 1000:
                self._budget = min(2, self._budget)
            severe = (drops >= 3 or (load.cpu_percent or 0) >= 90
                      or load.available_kib is not None and load.available_kib <= 512 * 1024)
            if duration >= 4000 and severe:
                self._budget = 1
        else:
            self._pressure_since = None
            if self._last_pressure is None or now - self._last_pressure >= self.RECOVER_MS:
                self._budget = 3

    def buffering(self, now: int, active: bool) -> None:
        if active and self._buffer_start is None:
            self.buffer_events += 1
            self._buffer_start = now
            # A constrained link often stalls for two seconds at a time.
            # A series of short stalls would otherwise evade the 3/6 s timers.
            if self._last_recovery is not None and now - self._last_recovery < 4000:
                self._network_hold_until = now + self.IDLE_MS
        elif not active and self._buffer_start is not None:
            if now - self._buffer_start >= 800:
                self._last_recovery = now
            self._buffer_ms += now - self._buffer_start
            self._buffer_start = None
            self._stable_after = now + self.PREDICT_MS

    def buffer_ms(self, now: int) -> int:
        return self._buffer_ms + (now - self._buffer_start if self._buffer_start is not None else 0)

    def budget(self, now: int, extra_backend: str | None) -> int:
        if self._network_hold_until is not None:
            if now < self._network_hold_until:
                return 1
            if now < self._network_hold_until + self.PREDICT_MS:
                return min(2, self._budget)
        if (self._budget < 3 or self._buffer_start is not None or now < self._stable_after
                or self.interval is None or now - self.last_step >= self.IDLE_MS
                or not self.load.spare or now - self._sample_at > 3000 or not extra_backend):
            return self._budget
        # If the next station is routinely ready before the next key, a
        # fourth stream wastes bandwidth. A recent adjacent miss overrides
        # the average for a short time. Include the standby launch delay.
        needed = self._last_miss is not None and now - self._last_miss <= self.PREDICT_MS
        if needed or (extra_backend in self._cost and self._cost[extra_backend] + 160 >= self.interval):
            return 4
        return 3
