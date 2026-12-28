"""Per-process mixing and an in-memory loudness meter for Firefox TV playback."""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
from array import array
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

# Match typical stereo speech after the native peak-limited normalizer.
# A modest +2.6 dB starting trim covers the first half second before metering.
_TARGET_RMS = 0.112
_INITIAL_GAIN = 1.35
_SAMPLE_RATE = 8000
_CHANNEL_TITLE = re.compile(r"CCTV-([0-9]{1,2})(?![0-9])")
_LOG = logging.getLogger("minttv.browser.audio")


def owned_streams(rows, pid: int):
    family = {str(pid)}
    pending = [pid]
    while pending:
        parent = pending.pop()
        try:
            children = (Path("/proc") / str(parent) / "task" / str(parent) / "children").read_text().split()
        except OSError:
            continue
        for child in children:
            if child.isdecimal() and child not in family:
                family.add(child)
                pending.append(int(child))
    return [
        row for row in rows
        if row.get("properties", {}).get("application.process.id") in family
        and isinstance(row.get("index"), int)
    ]


def smoothed_gain(rms: float, previous: float) -> float:
    if rms < 0.01:
        return previous
    target = max(0.4, min(3.0, _TARGET_RMS / rms))
    return previous + (0.55 if target < previous else 0.3) * (target - previous)


class BrowserAudio(QObject):
    playing = Signal()
    inactive = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pactl = shutil.which("pactl")
        self._parec = shutil.which("parec")
        self._query = QProcess(self)
        self._query.setStandardErrorFile(QProcess.nullDevice())
        self._query.finished.connect(self._queried)
        self._meter = QProcess(self)
        self._meter.setStandardErrorFile(QProcess.nullDevice())
        self._meter.readyReadStandardOutput.connect(self._meter_sample)
        self._timer = QTimer(self, interval=300)
        self._timer.timeout.connect(self._poll)
        self._verify = QTimer(self, interval=12, singleShot=True)
        self._verify.timeout.connect(self._poll)
        # Mute the outgoing input immediately. Briefly keep its route so a
        # quick return needs only unmuting, then park it on the private sink.
        self._park = QTimer(self, interval=2000, singleShot=True)
        self._park.timeout.connect(self._poll)
        self._pid = None
        self._query_pid = None
        self._command = ""
        self._commands: list[list[str]] = []
        self._refresh_pending = False
        self._mix_command = None
        self._stream = None
        self._monitor_stream = None
        self._gain = _INITIAL_GAIN
        self._volume = 50
        self._muted = False
        self._gated = False
        self._expected_channel = None
        self._old_stream = None
        self._sample_factor = 0.0
        self._meter_tail = b""
        self._samples = self._power = 0
        self._output = None
        self._output_name = None
        self._output_index = None
        self._sink_indices: dict[str, int] = {}
        self._last_route = None

    def start(self, pid: int, channel: int | None, *, switching=False):
        previous = self._stream["index"] if self._stream is not None and switching else None
        self.stop()
        self._pid = pid
        self._expected_channel = channel
        self._old_stream = previous
        self._gain = _INITIAL_GAIN
        self._timer.setInterval(300)
        if self._pactl:
            self._timer.start()
            self._poll()

    def stop(self):
        self._pid = None
        self._last_route = None
        self._refresh_pending = False
        self._mix_command = None
        self._commands.clear()
        self._stream = self._monitor_stream = None
        self._verify.stop()
        self._park.stop()
        self._sink_indices.clear()
        self._select_destination()
        self._timer.stop()
        self._sample_factor = 0.0
        self._meter_tail = b""
        self._samples = self._power = 0
        for process in (self._meter, self._query):
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()

    def release(self):
        self.stop()
        for process in (self._query, self._meter):
            if process.state() != QProcess.ProcessState.NotRunning:
                process.waitForFinished(500)

    def set_volume(self, volume: int, muted: bool):
        if (self._volume, self._muted) == (volume, muted):
            return
        self._volume = volume
        self._muted = muted
        # A standby is already silent. Its next promotion applies the latest
        # volume, without a redundant query on the old output first.
        if not self._gated:
            self._remix()

    def _set_gate(self, muted: bool):
        self._gated = muted
        if not muted:
            self._park.stop()
        if muted and self._meter.state() != QProcess.ProcessState.NotRunning:
            self._meter.kill()
            self._monitor_stream = None

    def gate(self, muted: bool):
        self._set_gate(muted)
        self._remix()

    def set_output(self, output: str, *, gated: bool | None = None):
        # Change the route and its mute policy in one pass. Separate polls
        # used to discard each other's results on every foreground switch.
        if gated is not None:
            if gated and not self._gated and self._stream:
                self._park.start()
            self._set_gate(gated)
        self._output = output
        self._select_destination()
        self._remix()

    def _select_destination(self):
        self._output_name = None if self._output == "@DEFAULT_SINK@" else self._output
        self._output_index = self._sink_indices.get(self._output_name)

    def _remix(self):
        # A pending unmute or move belongs to the previous foreground state.
        self._commands.clear()
        # An in-flight list of inputs is independent of the requested route.
        # Interpret it with the *current* gate, destination and volume.
        reuse = self._command == "streams" and (
            self._park.isActive() or not self._output or self._output_index is not None
        )
        self._refresh_pending = not reuse and self._query.state() != QProcess.ProcessState.NotRunning
        self._poll()

    def confirm_video(self):
        # The expected document is now fullscreen. Firefox may reuse its
        # previous audio stream ID across navigation.
        self._old_stream = None
        self._poll()

    def _run(self, kind, args):
        if self._query.state() != QProcess.ProcessState.NotRunning:
            return
        self._command = kind
        self._query_pid = self._pid
        self._query.start(self._pactl, args)

    def _poll(self):
        if not self._pactl or self._pid is None or self._query.state() != QProcess.ProcessState.NotRunning:
            return
        if self._park.isActive():
            # A missing standby sink must never postpone muting the old TV input.
            self._run("streams", ["--format=json", "list", "sink-inputs"])
        elif self._output and not self._output_name:
            self._run("default", ["get-default-sink"])
        elif self._output and self._output_index is None:
            self._run("resolve", ["--format=json", "list", "sinks"])
        else:
            self._run("streams", ["--format=json", "list", "sink-inputs"])

    def _queried(self, status, _exit_status):
        raw = bytes(self._query.readAllStandardOutput())
        if self._pid is None or self._pid != self._query_pid:
            return
        if self._refresh_pending:
            self._refresh_pending = False
            self._poll()
            return
        if self._command == "mix":
            command, self._mix_command = self._mix_command, None
            if status and command and command[0] == "set-sink-input-mute":
                # Do not keep a failed mute on the speaker for the grace period.
                if self._output_index is not None:
                    self._park.stop()
                self._commands.clear()
                self._verify.start()
                return
            if command and command[0] == "move-sink-input":
                if status:
                    self._sink_indices.clear()
                    self._select_destination()
                # PipeWire may acknowledge a move before the stream changes
                # sinks. Only a fresh sink-input snapshot can permit unmute.
                self._verify.start()
            self._apply_next()
            return
        if status:
            return
        if self._command == "default":
            self._output_name = raw.decode(errors="replace").strip()
            if self._output_name:
                self._output_index = self._sink_indices.get(self._output_name)
                self._poll()
            return
        try:
            rows = json.loads(raw)
        except ValueError:
            return
        if self._command in ("resolve", "sinks"):
            self._sink_indices = {s["name"]: s["index"] for s in rows if "name" in s and "index" in s}
        if self._command == "resolve":
            self._output_index = self._sink_indices.get(self._output_name)
            if self._output_index is not None:
                self._poll()
            else:
                self._select_destination()
        elif self._command == "sinks":
            self._start_meter(rows)
        else:
            self._adjust_streams(owned_streams(rows, self._pid))

    def _adjust_streams(self, rows):
        muted = self._muted or self._gated
        active = []
        paused = None
        for row in rows:
            title = row.get("properties", {}).get("media.name", "")
            match = _CHANNEL_TITLE.search(title)
            if match is not None and self._expected_channel is not None:
                if int(match[1]) != self._expected_channel:
                    continue
            elif row["index"] == self._old_stream:
                continue
            if row.get("corked") is False:
                active.append(row)
            elif (row.get("corked") is True and self._stream
                  and row["index"] == self._stream["index"]):
                # Preserve the latest mute choice on the very same input
                # while Firefox buffers. It is still ineligible for display.
                paused = row
        # Firefox sometimes keeps the outgoing input alive for a moment
        # when the player replaces a track. Monitor and unmute only the new
        # input. Never let both tracks through during that overlap.
        stream = max(active, key=lambda row: row["index"], default=paused)
        if _LOG.isEnabledFor(logging.DEBUG):
            route = (len(active), len(rows), muted, (stream or {}).get("mute"),
                     bool(stream and (not self._output or stream.get("sink") == self._output_index)))
            if route != self._last_route:
                _LOG.debug("Channel %s active=%d/%d want_mute=%s muted=%s destination_ok=%s",
                           self._expected_channel, *route)
                self._last_route = route
        if any((stream or {}).get(k) != (self._stream or {}).get(k) for k in ("index", "sink")):
            self._samples = self._power = 0
            if self._meter.state() != QProcess.ProcessState.NotRunning:
                self._meter.kill()
            self._monitor_stream = None
        self._stream = stream
        if not active:
            self._sample_factor = 0.0
        # mpv and PulseAudio both interpret their percentage volume on a cubic scale.
        target = round(min(100, self._volume * self._gain ** (1 / 3)), 1)
        raw_target = round(target * 65536 / 100)
        self._commands.clear()
        for row in sorted(rows, key=lambda item: item is stream):
            index = str(row["index"])
            levels = [item.get("value", 0) for item in row.get("volume", {}).values()]
            moving = self._output is not None and row.get("sink") != self._output_index
            silence = muted or moving or row is not stream
            if silence and not row.get("mute"):
                self._commands.append(["set-sink-input-mute", index, "1"])
            if levels and any(abs(level - raw_target) > 100 for level in levels):
                self._commands.append(["set-sink-input-volume", index, f"{target}%"])
            if moving and self._output_index is not None and not self._park.isActive():
                self._commands.append(["move-sink-input", index, str(self._output_index)])
            if not silence and row.get("mute"):
                self._commands.append(["set-sink-input-mute", index, "0"])
            if row is stream and active:
                factor = 0.0 if row.get("mute") or silence or not levels else (max(levels) / 65536) ** 3
                if abs(factor - self._sample_factor) > 0.005:
                    self._samples = self._power = 0
                self._sample_factor = factor
        self._apply_next()
        if active:
            self.playing.emit()
        else:
            self.inactive.emit()

    def _apply_next(self):
        if self._pid is None:
            return
        if self._commands:
            command = self._commands.pop(0)
            self._mix_command = command
            self._run("mix", command)
        elif (not self._gated and not self._muted and self._parec and self._stream
              and self._stream.get("corked") is False
              and (not self._output or self._stream.get("sink") == self._output_index)
              and self._monitor_stream != self._stream["index"]
              and self._meter.state() == QProcess.ProcessState.NotRunning):
            self._run("sinks", ["--format=json", "list", "sinks"])

    def _start_meter(self, sinks):
        if not self._stream:
            return
        self._monitor_stream = self._stream["index"]
        device = next((sink.get("monitor_source") for sink in sinks
                       if sink.get("index") == self._stream.get("sink")), None)
        if not isinstance(device, str) or not device.endswith(".monitor"):
            return
        self._meter.start(self._parec, [
            "--raw", "--format=float32le", "--channels=2", f"--rate={_SAMPLE_RATE}",
            "--latency-msec=150", f"--device={device}", f"--monitor-stream={self._monitor_stream}",
        ])

    def _meter_sample(self):
        data = self._meter_tail + bytes(self._meter.readAllStandardOutput())
        length = len(data) - len(data) % 4
        self._meter_tail = data[length:]
        if self._pid is None or self._sample_factor < 0.005:
            return
        samples = array("f", data[:length])
        self._samples += len(samples)
        self._power += sum(value * value for value in samples)
        if self._samples >= _SAMPLE_RATE:  # half a second of stereo
            rms = math.sqrt(self._power / self._samples) / self._sample_factor
            if math.isfinite(rms):
                self._gain = smoothed_gain(rms, self._gain)
            self._samples = self._power = 0
            self._timer.setInterval(400)
