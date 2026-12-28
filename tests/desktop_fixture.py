"""Private generated test patterns for desktop_switch.py --fixture.

All test media lives on a loopback server with a temporary working directory.
The catalog override exists only in this test process.
"""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]


def generate(root, number, colour):
    folder = root / "live" / f"cctv{number}"
    folder.mkdir(parents=True)
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
        f"testsrc2=s=320x180:r=12,drawbox=color={colour}@0.8:t=fill",
        "-f", "lavfi", "-i", f"sine=frequency={400 + 15 * number}:sample_rate=48000",
        "-t", "100", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2",
        "-movflags", "faststart", "-c:a", "aac", str(folder / "pattern.mp4"),
    ], check=True)
    (folder / "index.html").write_text(f"""
    <meta charset="utf-8"><title>CCTV-{number} 本地测试_CCTV节目官网_央视网</title>
    <style>#player{{width:900px;height:506px;position:relative}}
    #player:fullscreen{{width:100vw;height:100vh}} video{{width:100%;height:100%}}
    #player:fullscreen::after{{content:"";position:absolute;left:45%;top:45%;
      width:10%;height:10%;background:#307050;pointer-events:none}}
    button{{position:absolute;bottom:20px;right:20px}}</style>
    <div id="player"><video autoplay loop src="pattern.mp4"></video>
    <button id="player_fullscreen_player" onclick="this.parentElement.requestFullscreen()">全屏</button></div>
    """, encoding="utf-8")


def run(root, config, app_dir, options, *, single_browser=False):
    # The identical generator can exercise a release extracted by desktop_switch.
    sys.path.insert(0, str(app_dir))
    from minttv import application

    if single_browser:
        # Exercise the real single-window path without disabling Xvfb or
        # changing any of the host's dependencies.
        from minttv.player.preloaded_browser import PreloadedBrowser
        PreloadedBrowser.wrap = staticmethod(lambda fallback, host, keys: fallback)

    for number, colour in [(1, "red"), (13, "lime"), (21, "gray")]:
        generate(root, number, colour)
    handler = partial(SimpleHTTPRequestHandler, directory=root)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}/live"
        urls = {n: f"{base}/cctv{n}/" for n in (1, 13)}
        application._load_official_catalog = lambda store: (urls, urls, None)
        path = config / "channels.json"
        payload = json.loads(path.read_text())
        for row in payload["channels"]:
            if row["number"] == 21:
                row.update(name="本地测试图", sources=[f"{base}/cctv21/pattern.mp4"])
        path.write_text(json.dumps(payload))
        try:
            return application.main(["--config-dir", str(config), "--verbose", *options])
        finally:
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("--app-dir", type=Path, default=ROOT)
    parser.add_argument("--single-browser", action="store_true")
    parser.add_argument("--pactl-delay-ms", type=int, default=0)
    args, options = parser.parse_known_args()
    with TemporaryDirectory(prefix="minttv-test-patterns-") as directory:
        work = Path(directory)
        if args.pactl_delay_ms:
            # Only the child player sees this delay. The independent monitor
            # and the actual audio server run at normal speed.
            wrapper = work / "pactl"
            wrapper.write_text(f'#!/bin/sh\nsleep {args.pactl_delay_ms / 1000:.3f}\nexec /usr/bin/pactl "$@"\n')
            wrapper.chmod(0o700)
            os.environ["PATH"] = str(work) + os.pathsep + os.environ["PATH"]
        raise SystemExit(run(work / "media", args.config, args.app_dir, options,
                             single_browser=args.single_browser))
