"""Exercise real regional stations on a private desktop and audio sink."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import time

from Xlib import X, XK
from Xlib.ext import xtest

from desktop_soak import ROOT, desktop, process
from desktop_switch import measure_output, silent_output


def run(work, connection, sink, numbers, seconds, web_only=False, mute_cycles=0, launcher=None):
    config = work / "config"
    command = [str(launcher)] if launcher else ["bash", "run.sh"]
    command.extend(["--config-dir", str(config)])
    subprocess.run([*command, "--init-config"], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    settings_file = config / "settings.json"
    settings = json.loads(settings_file.read_text())
    first = numbers[0] if numbers else 21
    settings.update(fullscreen=True, muted=False, volume=50, default_channel=first,
                    last_channel=first, hardware_decoding="no")
    settings_file.write_text(json.dumps(settings))
    catalog = config / "channels.json"
    entries = [c for c in json.loads(catalog.read_text())["channels"]
               if c["enabled"] and (c["sources"] or (numbers and c["official_page"]))]
    if numbers:
        entries = [c for c in entries if c["number"] in numbers]
        if {c["number"] for c in entries} != set(numbers):
            raise ValueError("Choose a configured direct station or an official player")
    if web_only:
        for entry in entries:
            if not entry["official_page"]:
                raise ValueError("The requested station has no official player")
            entry["sources"] = []
    catalog.write_text(json.dumps({"channels": entries}))
    logfile = work / "config-state" / "minttv.log"
    screen = connection.screen().root

    def sample():
        return screen.get_image(0, 165, 1280, 320, X.ZPixmap, 0xffffffff).data[1::404]

    def key(name):
        code = connection.keysym_to_keycode(XK.string_to_keysym(name))
        xtest.fake_input(connection, X.KeyPress, code)
        xtest.fake_input(connection, X.KeyRelease, code)
        connection.sync()

    failures = []
    with process(*command, "--verbose", log=work / "console.log") as app:
        for channel in sorted(entries, key=lambda c: (c["number"] < first, c["number"])):
            n = channel["number"]
            start = time.monotonic()
            if n != first:
                for name in [*str(n), "Return"]:
                    key(name)
                    if name.isdigit():
                        time.sleep(.06)
            result = {"channel": n, "name": channel["name"], "ready": False}
            timeout = 42 if channel["sources"] else 85
            while time.monotonic() - start < timeout:
                if app.poll() is not None:
                    raise RuntimeError("Unexpected exit")
                if logfile.exists() and f"Tune ready channel={n} " in logfile.read_text():
                    result.update(ready=True, ms=round((time.monotonic()-start)*1000))
                    time.sleep(.8)
                    frame = sample()
                    result["rms_dbfs"] = measure_output(sink, seconds)
                    if result["rms_dbfs"] < -60 or frame == sample():
                        result["initial_dbfs"] = result["rms_dbfs"]
                        result["delayed"] = True
                        result["rms_dbfs"] = measure_output(sink, 6)
                    result["motion"] = frame != sample()
                    result["saved"] = json.loads(settings_file.read_text())["last_channel"] == n
                    break
                time.sleep(.04)
            if not (result["ready"] and result["rms_dbfs"] > -85 and result["motion"] and result["saved"]):
                failures.append(n)
            elif mute_cycles:
                result["mute_cycles"] = []
                for _ in range(mute_cycles):
                    key("m")
                    time.sleep(.6)
                    muted = measure_output(sink)
                    key("m")
                    unmuted_at = time.monotonic()
                    time.sleep(.6)
                    restored = measure_output(sink, 2)
                    if restored <= -85:
                        # Keep the two-second failure. Observe whether playback
                        # recovers on its own without sending another key.
                        recovery = None
                        while time.monotonic() - unmuted_at < 15:
                            if measure_output(sink, .45) > -85:
                                recovery = round(time.monotonic() - unmuted_at, 2)
                                break
                        result.setdefault("delayed_unmute_seconds", []).append(recovery)
                    result["mute_cycles"].append([muted, restored])
                    if muted >= -85 or restored <= -85:
                        failures.append(n)
            print(result, flush=True)
            with (work / "signals.jsonl").open("a") as report:
                print(json.dumps(result, ensure_ascii=False), file=report)
    assert app.returncode == 0
    assert not failures, failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--deb", type=Path, help="Test the extracted MintTV package")
    parser.add_argument("--channels", type=int, nargs="+")
    parser.add_argument("--web-only", action="store_true",
                        help="Test official fallback players without the native stream")
    parser.add_argument("--seconds", type=int, choices=range(1, 31), default=5)
    parser.add_argument("--mute-cycles", type=int, choices=range(21), default=0,
                        help="Check mute and unmute repeatedly on each selected station")
    args = parser.parse_args()
    if args.web_only and not args.channels:
        parser.error("--web-only requires --channels")
    directory = Path(tempfile.mkdtemp(prefix="minttv-regional-check-"))
    print(directory, flush=True)
    with tempfile.TemporaryDirectory(prefix="minttv-regional-package-") as temp:
        launcher = None
        if args.deb:
            subprocess.run(["dpkg-deb", "--extract", args.deb.resolve(), temp], check=True)
            launcher = Path(temp) / "usr/bin/minttv"
        with desktop(directory) as connection, silent_output() as sink:
            run(directory, connection, sink, args.channels, args.seconds,
                args.web_only, args.mute_cycles, launcher)
