"""Stress four real Firefox players, then a mixed browser/mpv rolling window.

Run on a machine with at least 20% and more than 2 GiB of available memory
and below 70% CPU. All media and browser profiles are temporary.
"""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Thread
import time

from Xlib import X, XK
from Xlib.ext import xtest

from desktop_fixture import generate
from desktop_soak import ROOT, desktop, process, process_tree, tree_rss
from desktop_switch import check_routes, check_tone, measure_output, pulse, silent_output


def child(config, root, *, app_dir=ROOT, soak=False):
    sys.path.insert(0, str(app_dir))
    from minttv import application
    colours = ["cyan", "orange", "red", "purple", "yellow", "lime", "magenta", "gray", "green"]
    numbers = range(2, 5) if soak else range(1, 10)
    for n in numbers:
        generate(root, n, colours[n - 1])
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            # Make second-ahead preparations useful even after the initial
            # miss falls out of the ten-second history.
            if self.path in {"/live/cctv8/pattern.mp4", "/live/cctv9/pattern.mp4"}:
                time.sleep(.55)
            super().do_GET()

    handler = partial(Handler, directory=root)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}/live"
        pages = {n: f"{base}/cctv{n}/" for n in numbers if n <= 7}
        application._load_official_catalog = lambda store: (pages, pages, None)
        rows = [dict(number=n, name=f"CCTV-{n}", sources=(
            [] if n in pages else [f"{base}/cctv{n}/pattern.mp4"])) for n in numbers]
        config.mkdir()
        (config / "channels.json").write_text(json.dumps({"channels": rows}))
        (config / "settings.json").write_text(json.dumps(dict(last_channel=3, default_channel=3,
                                                               hardware_decoding="no", muted=False)))
        try:
            return application.main(["--config-dir", str(config), "--verbose"])
        finally:
            server.shutdown()


def tree_pss(pid):
    """Proportional memory avoids counting shared Firefox libraries repeatedly."""
    total = 0
    for root in process_tree(pid):
        try:
            lines = (root / "smaps_rollup").read_text().splitlines()
            total += next(int(row.split()[1]) for row in lines if row.startswith("Pss:"))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, StopIteration):
            return None
    return total // 1024


def run(work, connection, sink):
    path = work / "config-state/minttv.log"

    def key(name):
        code = connection.keysym_to_keycode(XK.string_to_keysym(name))
        xtest.fake_input(connection, X.KeyPress, code)
        xtest.fake_input(connection, X.KeyRelease, code)
        connection.sync()

    def wait_for(condition, description, timeout=15):
        limit = time.monotonic() + timeout
        while not path.exists() or not condition(path.read_text()):
            assert app.poll() is None and time.monotonic() < limit, description
            time.sleep(.04)

    def wait_ready(n, before=0):
        label = f"Tune ready channel={n} "
        wait_for(lambda log: log.count(label) > before, f"foreground {n}")
        print([line.split("Tune ready ")[1] for line in path.read_text().splitlines()
               if label in line][-1], flush=True)

    def routes(n, standby_count):
        time.sleep(.4)
        differences = []
        level = measure_output(sink, .8, inspect_samples=lambda data: differences.append(
            check_tone(data, n, range(1, 10))))
        assert level > -85, f"silent foreground {n}"
        check_routes(app, sink, n)
        standby = next(s["index"] for s in json.loads(pulse("-f", "json", "list", "sinks"))
                       if s["name"].startswith(f"minttv-standby-{app.pid}-"))
        # The old track must already be silent above. A muted track may keep
        # its old route for a quick return before moving to the private sink.
        deadline = time.monotonic() + 2
        while True:
            rows = json.loads(pulse("-f", "json", "list", "sink-inputs"))
            active = [s for s in rows if s["sink"] == standby and not s["corked"]]
            assert all(s["mute"] for s in active)
            count = len({s["properties"]["application.process.id"] for s in active})
            if count == standby_count:
                break
            assert time.monotonic() < deadline, (n, count, standby_count)
            check_routes(app, sink, n)
            time.sleep(.08)
        print(dict(selected=n, muted_browsers=count, tone_margin_db=differences[0],
                   tree_rss_mib=tree_rss(app.pid), tree_pss_mib=tree_pss(app.pid)), flush=True)

    with process(sys.executable, str(Path(__file__)), "--child", str(work / "config"),
                 log=work / "console.log") as app:
        wait_for(lambda log: all(f"Standby stream ready: channel {n}\n" in log for n in (2, 3, 4)),
                 "three warm players", 55)
        routes(3, 2)
        key("Down")
        wait_ready(4)
        time.sleep(.45)
        key("Down")
        wait_ready(5)
        wait_for(lambda log: all(f"Standby stream ready: channel {n}\n" in log for n in (6, 7)),
                 "three mute neighbours")
        routes(5, 3)
        key("Down")
        wait_ready(6)
        time.sleep(.4)
        key("Down")
        last_key = time.monotonic()
        wait_ready(7)
        assert re.search(r"Tune ready channel=7 .*warm=1 predicted=1", path.read_text())
        wait_for(lambda log: "target=7 native=[8, 9] web=[7, 6]" in log, "mixed four-way window")
        wait_for(lambda log: "Native standby ready: channel 9" in log, "both direct players ready")
        routes(7, 1)
        split = "target=7 native=[8, 9] web=[7, 6]"
        normal = "target=7 native=[8] web=[7, 6]"
        wait_for(lambda log: normal in log.split(split)[-1], "idle prediction eviction", 23)
        elapsed = time.monotonic() - last_key
        if elapsed < 19.8:
            # A drop can validly evict a prediction before idle. Check for
            # that reason and require a separate normal-order plan at 20 s.
            history = path.read_text().split(split)[-1]
            wait_for(lambda log: "Playback stats streams=3 " in log.split(normal)[-1],
                     "reason for early trim")
            stats = path.read_text().split(split)[-1]
            drops = [int(value) for value in re.findall(r"drops=(\d+)", stats)]
            assert len(drops) > 1 and drops[-1] > drops[0], stats[-600:]
            print(f"pressure trim after {elapsed:.2f}s, missed refresh detected", flush=True)
            before = history.count(normal)
            wait_for(lambda log: log.split(split, 1)[-1].count(normal) > before,
                     "normal neighbour order after idle", 23 - elapsed)
            elapsed = time.monotonic() - last_key
        print(f"mixed window in normal order after {elapsed:.2f}s", flush=True)
        assert 19.8 <= elapsed < 22
        key("Up")
        wait_ready(6, 1)
        back = path.read_text().rsplit("Tune ready channel=7", 1)[-1]
        assert re.search(r"Tune ready channel=6 .*warm=1 predicted=0", back)
        time.sleep(.35)
        key("2")
        time.sleep(.06)
        key("Return")
        wait_ready(2)
        wait_for(lambda log: "target=2 native=[] web=[2, 1, 3]" in log, "numeric jump")
        wait_for(lambda log: "Standby stream ready: channel 1\n" in log, "numeric neighbours")
        wait_for(lambda log: log.count("Standby stream ready: channel 3\n") >= 2, "numeric neighbours")
        routes(2, 2)
    assert app.returncode == 0
    assert "Traceback" not in (work / "console.log").read_text()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        with tempfile.TemporaryDirectory(prefix="minttv-generated-") as directory:
            raise SystemExit(child(Path(sys.argv[2]), Path(directory)))
    directory = Path(tempfile.mkdtemp(prefix="minttv-directions-"))
    print(directory, flush=True)
    with desktop(directory) as screen, silent_output() as output:
        run(directory, screen, output)
