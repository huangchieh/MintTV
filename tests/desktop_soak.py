"""Opt-in Linux live TV check. Run with .venv/bin/python tests/desktop_soak.py.

Use an authenticated, private X display and temporary config. Never send keys
to the desktop or record the programme. Sample motion and process-tree RSS.
"""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time

from Xlib import X, display

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def process(*command, log):
    with log.open("w") as output:
        child = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, cwd=ROOT)
        try:
            yield child
        finally:
            child.terminate()
            try:
                child.wait(timeout=20)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


@contextmanager
def desktop(work, resolution='1280x720', *xvfb_options):
    auth = work / "auth"
    auth.touch(mode=0o600)
    name = f":{1000 + secrets.randbelow(20000)}"
    if Path(f"/tmp/.X11-unix/X{name[1:]}").exists():
        raise RuntimeError("Display busy")
    os.environ.update(DISPLAY=name, XAUTHORITY=str(auth), XDG_SESSION_TYPE="x11",
                      QT_QPA_PLATFORM="xcb", MINTTV_MPV_VO="x11",
                      PATH=f"{ROOT}/.venv/bin:{os.environ['PATH']}")
    # Loopback fixtures must stay local, even when the parent uses a proxy.
    exceptions = os.environ.get("no_proxy") or os.environ.get("NO_PROXY", "")
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = f"127.0.0.1,localhost,{exceptions}".rstrip(",")
    os.environ.pop("XDG_STATE_HOME", None)
    subprocess.run(["xauth", "-f", str(auth), "add", name, ".", secrets.token_hex(16)], check=True)
    with process("Xvfb", name, "-screen", "0", f"{resolution}x24", "-nolisten", "tcp", *xvfb_options,
                 "-auth", str(auth), log=work / "x.log") as server:
        for _ in range(50):
            if server.poll() is not None:
                raise RuntimeError("Xvfb exited")
            if Path(f"/tmp/.X11-unix/X{name[1:]}").exists():
                break
            time.sleep(.1)
        with process("xfwm4", "--compositor=on", "--sm-client-disable", log=work / "wm.log") as wm:
            time.sleep(1)
            if wm.poll() is not None:
                raise RuntimeError("xfwm4 exited")
            connection = display.Display(name)
            try:
                yield connection
            finally:
                connection.close()


def process_tree(pid):
    pending = {str(pid)}
    seen = set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        root = Path("/proc") / pid
        try:
            yield root
            for task in (root / "task").glob("*/children"):
                pending.update(task.read_text().split())
        except OSError:
            continue


def tree_rss(pid):
    total = 0
    for root in process_tree(pid):
        try:
            total += int((root / "statm").read_text().split()[1])
        except OSError:
            continue
    return total * os.sysconf("SC_PAGE_SIZE") // 1048576


def run(args, work, connection):
    config = work / "config"
    command = ["bash", "run.sh", "--config-dir", str(config)]
    subprocess.run([*command, "--init-config"], check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    settings_path = config / "settings.json"
    settings = json.loads(settings_path.read_text())
    settings.update(muted=True, fullscreen=True, default_channel=args.channel,
                    last_channel=args.channel, hardware_decoding="no")
    settings_path.write_text(json.dumps(settings))
    cache = Path.home() / ".local/state/minttv/official-pages-cache.json"
    if cache.is_file():
        shutil.copyfile(cache, work / "config-state" / cache.name)
    screen = connection.screen().root

    def sample():
        return screen.get_image(100, 180, 1024, 300, X.ZPixmap, 0xffffffff).data[1::404]

    def report(**data):
        with (work / "samples.jsonl").open("a") as stream:
            print(json.dumps(data), file=stream)
        print(data, flush=True)

    with process(*command, log=work / "console.log") as app:
        logfile = work / "config-state" / "minttv.log"
        deadline = time.monotonic() + 110
        while not logfile.exists() or f"Tune ready channel={args.channel} " not in logfile.read_text():
            if app.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("Requested channel failed to start")
            time.sleep(.25)
        start = time.monotonic()
        stalls = 0
        while True:
            if app.poll() is not None:
                raise RuntimeError("Application terminated early")
            before = sample()
            time.sleep(1)
            after = sample()
            elapsed = time.monotonic() - start
            moving = before != after
            stalls += int(not moving)
            report(seconds=round(elapsed, 1), tree_rss_MiB=tree_rss(app.pid), moving=moving,
                   channel=json.loads(settings_path.read_text())["last_channel"])
            if elapsed >= args.seconds:
                break
            time.sleep(min(29, args.seconds - elapsed))
        logs = logfile.read_text()
        report(completed=True, seconds=round(elapsed, 1), static_samples=stalls,
               retries=logs.count("Retrying channel="), failures=logs.count("All sources failed"))
    if app.returncode:
        raise RuntimeError(f"Unclean shutdown: {app.returncode}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", type=int, default=21)
    parser.add_argument("--seconds", type=int, default=7200)
    args = parser.parse_args()
    directory = Path(tempfile.mkdtemp(prefix="minttv-soak-"))
    print(directory, flush=True)
    with desktop(directory) as connection:
        run(args, directory, connection)
