"""Opt-in A/B playback test on an isolated X server with real libmpv.

Ten generated MPEG-TS feeds, one shared loopback link. No changes to the
host network. The fixed policy override is confined to the control process.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
from threading import Lock, Thread
import time

from Xlib import X, XK
from Xlib.ext import xtest

from desktop_soak import ROOT, desktop, process, tree_rss
from desktop_switch import measure_output, silent_output

COLOURS = dict(enumerate(("d54040", "35c150", "304acc", "cc46b2",
                          "e89c22", "35c2d8", "888888", "bcdf48", "9944e1", "d6d3d0"), 71))
BPS = 64000  # 512 kbit/s including container overhead


def make_stream(colour):
    return subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        f"testsrc2=s=320x180:r=25,drawbox=x=0:y=0:w=320:h=124:color=0x{colour}:t=fill",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000",
        "-t", "45", "-c:v", "libx264", "-b:v", "220k", "-maxrate", "270k",
        "-bufsize", "340k", "-preset", "ultrafast", "-threads", "2", "-g", "12",
        "-c:a", "aac", "-b:a", "64k", "-muxrate", "512k", "-f", "mpegts", "pipe:1",
    ])


class Stream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path not in self.server.streams:
            self.send_error(404)
            return
        payload = self.server.streams[self.path]
        try:
            time.sleep(self.server.first_byte_delay)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            with self.server.lock:
                self.server.clients += 1
            try:
                burst = 2 * BPS
                self.wfile.write(payload[:burst])
                for pos in range(burst, len(payload), 16 * 188):
                    with self.server.lock:
                        rate = (1.35 / self.server.clients) if self.server.limited else 1.25
                    time.sleep(16 * 188 / (BPS * rate))
                    self.wfile.write(payload[pos:pos + 16 * 188])
            finally:
                with self.server.lock:
                    self.server.clients -= 1
        except (BrokenPipeError, ConnectionResetError):
            return


def child(config, mode):
    sys.path.insert(0, str(ROOT))
    from minttv import application
    from minttv.controller import AppController
    application._load_official_catalog = lambda store: ({}, {}, None)
    if mode == "fixed":
        def fixed(ctl):
            now = ctl.target_channel
            return now, ctl.manager.previous_playable(now.number), ctl.manager.next_playable(now.number)
        AppController._window_channels = fixed
        AppController._schedule_neighbours = lambda *args, **kwargs: None
    return application.main(["--config-dir", config])


def run(work, display, server, sink, mode, restricted):
    config = work / mode
    config.mkdir()
    base = f"http://127.0.0.1:{server.server_port}"
    (config / "channels.json").write_text(json.dumps({"channels": [
        dict(number=n, name=f"Local {n}", sources=[f"{base}/{n}.ts"]) for n in COLOURS
    ]}))
    (config / "settings.json").write_text(json.dumps(dict(
        last_channel=73, default_channel=73, hardware_decoding="no", muted=False)))
    log = work / f"{mode}-state/minttv.log"
    screen = display.screen().root
    server.limited = False
    server.first_byte_delay = 0.0 if mode == "fast" else .55

    def key(name):
        code = display.keysym_to_keycode(XK.string_to_keysym(name))
        xtest.fake_input(display, X.KeyPress, code)
        xtest.fake_input(display, X.KeyRelease, code)
        display.sync()

    def picture():
        data = screen.get_image(183, 335, 540, 4, X.ZPixmap, 0xffffffff).data
        rgb = [sum(data[k::40]) * 40 / len(data) for k in (2, 1, 0)]
        if max(rgb) < 12:
            return 0
        for n, colour in COLOURS.items():
            if max(abs(a - b) for a, b in zip(rgb, bytes.fromhex(colour))) < 22:
                return n
        return None

    command = [sys.executable, str(Path(__file__)), "--child", str(config), mode]
    with process(*command, log=work / f"{mode}.log") as app:
        deadline = time.monotonic() + 16
        while (not log.exists() or log.read_text().count("Native standby ready") < 2 or picture() != 73):
            assert app.poll() is None and time.monotonic() < deadline, "Warmup failed"
            time.sleep(.05)
        time.sleep(.4)
        results = []
        max_rss = 0
        for n, keys in [(n, ["Down"]) for n in (74, 75, 76, 77, 78, 79, 80, 71, 72, 73)] + [
                (72, ["Up"]), (77, ["7", "7", "Return"])]:
            start = time.monotonic()
            count = log.read_text().count(f"Tune ready channel={n} ")
            for name in keys:
                key(name)
                if name.isdigit():
                    time.sleep(.06)  # Distinct presses of the same digit on X11.
            while (shown := picture()) != n:
                assert shown != 0 and app.poll() is None and time.monotonic() - start < 5, (n, shown)
                time.sleep(.004)
            elapsed = round((time.monotonic() - start) * 1000, 1)
            lines = re.findall(rf"Tune ready channel={n} .*warm=(\d) predicted=(\d)", log.read_text())
            assert len(lines) > count
            hits, predicted = map(int, lines[-1])
            results.append((elapsed, hits, predicted))
            print(mode, n, elapsed, hits, predicted, flush=True)
            max_rss = max(max_rss, tree_rss(app.pid))
            time.sleep(max(0, start + .65 - time.monotonic()))
        assert measure_output(sink) > -85
        elapsed, hits, predicted = zip(*results[:10])
        result = dict(mode=mode, median_ms=round(statistics.median(elapsed), 1),
                      mean_ms=round(statistics.mean(elapsed), 1), hits=sum(hits),
                      predicted_hits=sum(predicted), max_rss_mib=max_rss,
                      back_ms=results[10][0], numeric_ms=results[11][0])
        stats = log.read_text()
        result["max_routes"] = max(map(int, re.findall(r"Playback stats streams=(\d+)", stats)))
        assert not re.search(r"buffer_events=[1-9]", stats), "Foreground stalled while surfing"
        if restricted:
            time.sleep(1.5)
            assert server.clients == 3
            server.limited = True
            counts, motion, previous = [], 0, None
            for _ in range(80):
                time.sleep(.25)
                assert app.poll() is None
                counts.append(server.clients)
                frame = screen.get_image(45, 534, 400, 100, X.ZPixmap, 0xffffffff).data[1::100]
                motion += int(previous is not None and frame != previous)
                previous = frame
            stats = log.read_text()
            result.update(limited_clients_min=min(counts), moving_samples=motion,
                          buffer_events=max(map(int, re.findall(r"buffer_events=(\d+)", stats))),
                          buffer_ms=max(map(int, re.findall(r"buffer_ms=(\d+)", stats))),
                          final_audio_db=measure_output(sink))
            server.limited = False
            time.sleep(1)
        assert "Traceback" not in (work / f"{mode}.log").read_text()
        print(result, flush=True)
    assert app.returncode == 0
    return result


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        raise SystemExit(child(*sys.argv[2:]))
    parser = argparse.ArgumentParser()
    parser.add_argument("--limited", action="store_true", help="also share 1.35 streams of total bandwidth")
    args = parser.parse_args()
    directory = Path(tempfile.mkdtemp(prefix="minttv-preload-"))
    print(directory, flush=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Stream) as link:
        link.lock = Lock()
        link.clients = 0
        link.streams = {f"/{n}.ts": make_stream(c) for n, c in COLOURS.items()}
        Thread(target=link.serve_forever, daemon=True).start()
        try:
            with desktop(directory) as connection, silent_output() as output:
                fixed, smart = [run(directory, connection, link, output, mode, args.limited)
                                for mode in ("fixed", "smart")]
                assert smart["hits"] > fixed["hits"] and smart["mean_ms"] < fixed["mean_ms"]
                assert fixed["max_routes"] == 3 and smart["max_routes"] == 4
                assert smart["predicted_hits"] > 0
                if args.limited:
                    assert smart["limited_clients_min"] == 1 and smart["final_audio_db"] > -85
                    assert smart["moving_samples"] > fixed["moving_samples"]
                # Same viewer and ample CPU, with sufficiently quick starts.
                # A fourth stream should have nothing to contribute here.
                fast = run(directory, connection, link, output, "fast", False)
                assert fast["hits"] == 10 and fast["max_routes"] == 3
        finally:
            link.shutdown()
