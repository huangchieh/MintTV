"""Run three loopback Firefox players on an isolated 1080p display for two hours.

Collect counters, never raw media. This exercises the official-player rendering
path without using a broadcaster's network or changing the desktop audio route.
"""
import argparse
import csv
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from Xlib import X

from desktop_browser_preload import child, tree_pss
from desktop_soak import ROOT, desktop, process, tree_rss
from desktop_switch import check_routes, measure_output, silent_output


def run(work, connection, sink, app_dir, duration):
    config = work / "config"
    logger = work / "config-state/minttv.log"
    screen = connection.screen().root
    interpreter = "/usr/bin/python3" if app_dir != ROOT else sys.executable
    command = [interpreter, "-EsB", str(Path(__file__).resolve()), "--child", str(config), str(app_dir)]

    def sample():
        # Inside the moving test pattern. Avoid labels, the cursor test zone
        # and any central loading text. The selected player has a red tint.
        data = screen.get_image(160, 280, 670, 480, X.ZPixmap, 0xffffffff).data
        red = data[2::404]
        return data[1::404], sum(red) > len(red) * 160

    with process(*command, log=work / "console.log") as app:
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            log = logger.read_text() if logger.exists() else ""
            if ("Tune ready channel=3 " in log and all(
                    f"Standby stream ready: channel {n}\n" in log for n in (2, 4)) and sample()[1]):
                break
            assert app.poll() is None, "player closed during startup"
            time.sleep(.2)
        else:
            raise RuntimeError("Did not see three healthy browser players")
        assert "Capture 1920x1080 via MIT-SHM" in log
        check_routes(app, sink, 3)
        begin = time.monotonic()
        previous, _ = sample()
        last = static = lost = silent = wrong = checked = route_errors = 0
        with (work / "soak.csv").open("w", newline="") as output:
            fields = ["seconds", "checks", "static", "wrong_picture", "audio_dbfs", "routes_ok", "rss_mib", "pss_mib",
                      "buffer_events", "buffer_ms", "missed_ticks"]
            writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            for tick in range(1, duration + 1):
                time.sleep(max(0, begin + tick - time.monotonic()))
                assert app.poll() is None, "player closed during soak"
                after, selected = sample()
                static += int(previous == after)
                lost += int(not selected)
                previous = after
                if tick not in (1, duration) and tick % 30:
                    continue
                level = measure_output(sink, .35)
                routes_ok = True
                try:
                    check_routes(app, sink, 3)
                except (AssertionError, StopIteration):
                    # Keep monitoring a temporary interruption through recovery.
                    routes_ok = False
                    route_errors += 1
                silent += int(level <= -85)
                assert json.loads((config / "settings.json").read_text())["last_channel"] == 3
                stats = re.findall(r"buffer_events=(\d+) buffer_ms=(\d+) drops=(\d+)", logger.read_text())
                buffers, ms, drops = stats[-1] if stats else ("", "", "")
                row = dict(seconds=round(time.monotonic() - begin, 1), checks=tick - last,
                           static=static, wrong_picture=lost, audio_dbfs=level, routes_ok=routes_ok,
                           rss_mib=tree_rss(app.pid), pss_mib=tree_pss(app.pid),
                           buffer_events=buffers, buffer_ms=ms, missed_ticks=drops)
                writer.writerow(row)
                output.flush()
                print(row, flush=True)
                wrong += lost
                checked += tick - last - static
                last, lost, static = tick, 0, 0
        print(dict(seconds=duration, moving=checked, wrong_picture=wrong, silent=silent,
                   route_errors=route_errors), flush=True)
        assert wrong == 0 and silent == 0 and route_errors == 0 and checked >= duration * .99
    assert app.returncode == 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        with tempfile.TemporaryDirectory(prefix="minttv-loop-") as temp:
            raise SystemExit(child(Path(sys.argv[2]), Path(temp), app_dir=Path(sys.argv[3]), soak=True))
    parser = argparse.ArgumentParser()
    parser.add_argument("--deb", type=Path)
    parser.add_argument("--seconds", type=int, default=7200)
    options = parser.parse_args()
    if options.seconds <= 0:
        parser.error("--seconds must be positive")
    directory = Path(tempfile.mkdtemp(prefix="minttv-browser-soak-"))
    print(directory, flush=True)
    with tempfile.TemporaryDirectory(prefix="minttv-soak-deb-") as temp:
        source = ROOT
        if options.deb:
            subprocess.run(["dpkg-deb", "--extract", options.deb.resolve(), temp], check=True)
            source = Path(temp) / "usr/lib/minttv"
        with desktop(directory, "1920x1080") as display, silent_output() as output:
            run(directory, display, output, source, options.seconds)
