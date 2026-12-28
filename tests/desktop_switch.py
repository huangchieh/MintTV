"""Opt-in three-channel live test. Only the dedicated Xvfb receives events.

Use a temporary lineup so that 1, 13 and 21 (or 20, 21, 33 with --sichuan)
are adjacent. Confirm
the saved target, sampled screen changes and private PulseAudio routing.
Use --fixture --benchmark for 120 warm switches identified by picture colour.
"""

import argparse
from contextlib import contextmanager
from array import array
import json
import math
import os
from pathlib import Path
import secrets
import select
import statistics
import subprocess
import sys
import tempfile
import time

from Xlib import X, XK
from Xlib.ext import xtest

from desktop_soak import ROOT, desktop, process


def pulse(*args):
    return subprocess.check_output(["pactl", *args], text=True, stderr=subprocess.DEVNULL).strip()


def measure_output(sink, seconds=.45, *, inspect_samples=None):
    """Read only the private test sink. Optional tone checks use local test media."""
    assert sink.startswith("minttv-check-")
    with subprocess.Popen(["parec", "--raw", "--rate=8000", "--channels=2",
                           "--format=float32le", "--latency-msec=50",
                           f"--device={sink}.monitor"], stdout=subprocess.PIPE) as recorder:
        try:
            deadline = time.monotonic() + seconds + 3
            audio = bytearray()
            while len(audio) < 64000 * seconds:
                if not select.select([recorder.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                    raise RuntimeError("No output samples received")
                chunk = os.read(recorder.stdout.fileno(), 4096)
                if not chunk:
                    raise RuntimeError("Monitor closed")
                audio.extend(chunk)
        finally:
            recorder.terminate()
    samples = array("f", audio)
    if inspect_samples is not None:
        inspect_samples(samples)
    return round(10 * math.log10(max(1e-12, sum(x*x for x in samples) / len(samples))), 1)


def check_tone(samples, target, channels):
    # The fixture generates 400+15*n Hz. Check the selected tone against
    # every other channel, including muted mpv players sharing the sink.
    def power(number):
        factor = 2 * math.cos(math.tau * (400 + 15 * number) / 8000)
        a = b = 0
        for sample in samples[::2]:
            a, b = sample + factor * a - b, a
        return a*a + b*b - factor*a*b
    wanted = power(target)
    leak = max(power(n) for n in channels if n != target)
    assert wanted > 100 * leak, (target, wanted, leak)
    return round(10 * math.log10(wanted / max(leak, 1e-12)), 1)


@contextmanager
def silent_output():
    name = "minttv-check-" + secrets.token_hex(6)
    module = pulse("load-module", "module-null-sink", f"sink_name={name}")
    try:
        os.environ.update(PULSE_SINK=name, MINTTV_MPV_AO="pulse")
        yield name
    finally:
        pulse("unload-module", module)


def check_routes(app, sink, target):
    sinks = json.loads(pulse("-f", "json", "list", "sinks"))
    foreground = next(s["index"] for s in sinks if s["name"] == sink)
    standby = next(s["index"] for s in sinks if s["name"].startswith(f"minttv-standby-{app.pid}-"))
    inputs = json.loads(pulse("-f", "json", "list", "sink-inputs"))
    tv = [row for row in inputs if row["sink"] in (foreground, standby) and not row["corked"]]
    assert all(row["mute"] for row in tv if row["sink"] == standby), "Audible standby input"
    audible = [row for row in tv if row["sink"] == foreground and not row["mute"]]
    # Native libmpv mute is applied to samples before PulseAudio.
    browsers = [row for row in audible if row["properties"].get("application.name") == "Firefox"]
    browser_pids = {row["properties"]["application.process.id"] for row in browsers}
    assert len(browser_pids) == int(target != 21), (target, len(browser_pids))
    # A buffering neighbour may close its audio input. Every existing input
    # must remain muted on standby, even while temporarily corked.
    assert all(r["mute"] for r in inputs if r["sink"] == standby)
    assert audible, "Missing selected output"


def run(work, connection, sink, args, package_root=None):
    # Higher/lower in the circular three-station lineup relative to Hunan.
    higher, lower = (33, 20) if args.sichuan else (1, 13)
    command = [str(package_root / "usr/bin/minttv")] if package_root else ["bash", "run.sh"]
    command += ["--config-dir", str(work / "config")]
    subprocess.run([*command, "--init-config"], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    # Exercise the same station sequence with either release's default keys.
    keys = json.loads((work / "config" / "keybindings.json").read_text())
    decrease, increase = ("Up", "Down") if keys["Down"] == "channel_next" else ("Down", "Up")
    config = work / "config" / "settings.json"
    channels = work / "config" / "channels.json"
    settings = json.loads(config.read_text())
    settings.update(fullscreen=True, muted=False, default_channel=21, last_channel=21, hardware_decoding="no")
    config.write_text(json.dumps(settings))
    entries = [item for item in json.loads(channels.read_text())["channels"]
               if item["number"] in (higher, lower, 21)]
    channels.write_text(json.dumps({"channels": entries}))
    logfile = work / "config-state" / "minttv.log"
    screen = connection.screen().root

    def key(name):
        code = connection.keysym_to_keycode(XK.string_to_keysym(name))
        xtest.fake_input(connection, X.KeyPress, code)
        xtest.fake_input(connection, X.KeyRelease, code)
        connection.sync()

    def sample():
        return screen.get_image(0, 165, 1280, 320, X.ZPixmap, 0xffffffff).data[1::404]

    def benchmark(app, sequence):
        def picture():
            # Outside every OSD region and the cursor test patch.
            data = screen.get_image(240, 284, 720, 20, X.ZPixmap, 0xffffffff).data
            b, g, r = [sum(data[k::40]) / (len(data) // 40) for k in range(3)]
            if r > g + 80 and r > b + 80:
                return 1
            if g > r + 80 and g > b + 80:
                return 13
            if max(b, g, r) < 12:
                return 0
            return 21 if min(r, g, b) > 65 and max(r, g, b) - min(r, g, b) < 55 else None

        timings, margins = [], []
        assert picture() == 21
        with (work / "warm.csv").open("w") as report:
            print("key,target,picture_ms,blank_samples,audio_dbfs", file=report)
            for keys, target in sequence * 20:
                assert app.poll() is None
                start = time.monotonic()
                key(keys[0])
                blank = 0
                while (now := picture()) != target:
                    blank += int(now == 0)
                    assert time.monotonic() - start < 5, (target, now)
                    time.sleep(.002)
                elapsed = round(1000 * (time.monotonic() - start), 2)
                # Keep sampling across the native redraw window. A brief
                # preview followed by a blank frame is not a successful tune.
                until = time.monotonic() + .23
                while time.monotonic() < until:
                    shown = picture()
                    blank += int(shown == 0)
                    assert shown == target, ("picture lost after reveal", target, shown)
                    time.sleep(.012)
                sample_data = []
                level = measure_output(sink, .16, inspect_samples=sample_data.append)
                print(keys[0], target, elapsed, blank, level, sep=",", file=report, flush=True)
                if level <= -85:
                    print(f"Silent first sample on {target}, following 800 ms: "
                          f"{measure_output(sink, .8)} dBFS", flush=True)
                assert blank == 0 and level > -85
                margins.append(check_tone(sample_data[0], target, (1, 13, 21)))
                assert json.loads(config.read_text())["last_channel"] == target
                check_routes(app, sink, target)
                timings.append(elapsed)
        print(f"n={len(timings)} median={statistics.median(timings)} "
              f"p95={sorted(timings)[113]} max={max(timings)} "
              f"min_tone_margin_db={min(margins)}", flush=True)

    def switch(app, keys, target):
        previous = sample()
        count = logfile.read_text().count(f"Tune ready channel={target} ")
        start = time.monotonic()
        for name in keys:
            key(name)
            if name.isdigit():
                time.sleep(.06)
        blank = 0
        while time.monotonic() - start < 90:
            frame = sample()
            if max(frame) < 10:
                blank += 1
            if (logfile.read_text().count(f"Tune ready channel={target} ") > count
                    and max(frame) > 60
                    and sum(abs(a - b) > 20 for a, b in zip(frame, previous)) > len(frame) * .09):
                break
            time.sleep(.016 if time.monotonic() - start < 2 else .1)
        else:
            raise RuntimeError(f"No clear programme change to {target} within 90s")
        duration = round((time.monotonic() - start) * 1000)
        until = time.monotonic() + .35
        while time.monotonic() < until:
            # Check the handoff from a decoded preview to the native surface.
            blank += int(max(sample()) < 10)
            time.sleep(.012)
        level = measure_output(sink)
        if level < -85:
            print(f"target={target} initial silence", flush=True)
            level = measure_output(sink, 3)
        assert json.loads(config.read_text())["last_channel"] == target
        print(f"keys={keys} target={target} picture_ms={duration} blank={blank} motion={frame != sample()} rms_dbfs={level}",
              flush=True)
        check_routes(app, sink, target)
        assert level > -85
        assert not blank
        return duration

    if args.fixture:
        print("Generated local media only", flush=True)
        if package_root:
            command = ["/usr/bin/python3", "-IsB", "tests/desktop_fixture.py", str(work / "config"),
                       "--app-dir", str(package_root / "usr/lib/minttv")]
        else:
            command = [sys.executable, "tests/desktop_fixture.py", str(work / "config")]
        if args.pactl_delay_ms:
            command.extend(["--pactl-delay-ms", str(args.pactl_delay_ms)])
    else:
        command.append("--verbose")
    with process(*command, log=work / "console.log") as app:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            logs = logfile.read_text() if logfile.exists() else ""
            if ("Tune ready channel=21 " in logs and all(
                    f"Standby stream ready: channel {n}\n" in logs for n in (higher, lower))):
                break
            if app.poll() is not None:
                raise RuntimeError("App exited")
            time.sleep(.25)
        else:
            raise RuntimeError("All three live channels must be ready before measuring")
        time.sleep(1)
        check_routes(app, sink, 21)
        sequence = [([decrease], lower), ([decrease], higher), ([decrease], 21),
                    ([increase], higher), ([increase], lower), ([increase], 21)]
        if args.benchmark:
            return benchmark(app, sequence)
        results = [switch(app, keys, n) for keys, n in sequence * 5]
        print(f"arrow_ms min={min(results)} median={statistics.median(results)} max={max(results)}", flush=True)
        for n in (21, lower, higher):
            if n != 21:
                switch(app, [decrease], n)
            rms = measure_output(sink, 3)
            print(f"target={n} rms_dbfs={rms}", flush=True)
            assert rms > -85
            key("m")
            time.sleep(.6)
            assert measure_output(sink) < -85, f"Mute failed on channel {n}"
            key("m")
            time.sleep(.6)
            assert measure_output(sink, 2) > -85, f"Unmute failed on channel {n}"
        switch(app, [decrease], 21)
        for target in (lower, higher, 21):
            switch(app, [*str(target), "Return"], target)
        for _ in range(50):
            key(increase)
        time.sleep(2)
        assert json.loads(config.read_text())["last_channel"] == lower
        check_routes(app, sink, lower)
        level = measure_output(sink, 2)
        assert level > -85, f"No sound after burst on channel {lower}"
        print(f"50 rapid {increase} commands finished on channel {lower} rms_dbfs={level}", flush=True)
    assert app.returncode == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixture", action="store_true")
    mode.add_argument("--sichuan", action="store_true")
    parser.add_argument("--benchmark", action="store_true")
    parser.add_argument("--pactl-delay-ms", type=int, default=0,
                        help="add per-command audio latency to the local fixture only")
    parser.add_argument("--deb", type=Path, help="run an extracted package with the system interpreter")
    options = parser.parse_args()
    if options.benchmark and not options.fixture:
        parser.error("--benchmark needs --fixture")
    if options.pactl_delay_ms and (not options.fixture or not 0 < options.pactl_delay_ms <= 500):
        parser.error("--pactl-delay-ms needs --fixture and a value between 1 and 500")
    directory = Path(tempfile.mkdtemp(prefix="minttv-switch-"))
    print(directory, flush=True)
    with tempfile.TemporaryDirectory(prefix="minttv-test-build-") as tmp:
        root = None
        if options.deb:
            root = Path(tmp)
            subprocess.run(["dpkg-deb", "--extract", options.deb.resolve(), root], check=True)
            subprocess.run([root / "usr/bin/minttv", "--version"], check=True)
        with desktop(directory) as connection, silent_output() as sink:
            run(directory, connection, sink, options, root)
