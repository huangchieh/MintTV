"""Exercise real Firefox video -> private Xvfb -> MintTV -> scaled Qt image.

Run separately from pytest. No network, recording or user profile needed.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from desktop_soak import ROOT, desktop, process

THRESHOLD = bytes([0] * 128 + [1] * 128)


def offsets(image):
    """Compare the first dark-to-light transition on 109 horizontal scanlines."""
    data = image.constBits().cast("B")
    pitch = image.bytesPerLine()
    result = []
    for y in range(150, 1450, 12):
        start = y * pitch + 4 * 320
        scan = data[start:start + 4 * 680:4].tobytes()
        result.append(scan.translate(THRESHOLD).find(b"\x00\x01"))
    return result


def fixture(work):
    from minttv.player.official_browser import _PREFS

    subprocess.run([
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "nullsrc=s=640x360:r=25",
        "-vf", "geq=lum='if(lt(mod(X+N*6,80),40),205,38)':cb=128:cr=128", "-t", "8",
        "-threads", "2", "-c:v", "libx264", "-crf", "8", "-preset", "ultrafast",
        "-movflags", "+faststart", str(work / "bar.mp4")
    ], check=True)
    page = work / "bar.html"
    page.write_text('<body style="margin:0;overflow:hidden;background:black">'
                    '<video style="width:100%;height:100%;object-fit:fill" autoplay muted loop '
                    'playsinline src="bar.mp4"></video></body>')
    profile = work / "profile"
    profile.mkdir()
    (profile / "user.js").write_text(_PREFS + 'user_pref("network.captive-portal-service.enabled", false);\n'
                                     'user_pref("network.connectivity-service.enabled", false);\n')
    return ["firefox", "--no-remote", "--profile", str(profile), "--kiosk", page.as_uri()]


def run(args, work):
    if args.deb:
        package = work / "package"
        subprocess.run(["dpkg-deb", "--extract", args.deb.resolve(), package], check=True)
        sys.path.insert(0, str(package / "usr/lib/minttv"))
    else:
        sys.path.insert(0, str(ROOT))
    from PySide6.QtWidgets import QApplication
    from minttv import __version__
    from minttv.player.preloaded_browser import FramebufferView, _open_display

    legacy = args.deb and __version__ == "0.1.0"
    print(f"MintTV {__version__}", flush=True)
    command = fixture(work)
    os.environ.update(MOZ_ENABLE_WAYLAND="0", NO_AT_BRIDGE="1", XDG_CONFIG_HOME=str(work / "config"),
                      XDG_CACHE_HOME=str(work / "cache"), XDG_DATA_HOME=str(work / "data"))
    # Offscreen for the Qt output so only the browser paints into the test source.
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication([])
    options = ["-extension", "MIT-SHM"] if args.no_server_shm else []
    expected = "XGetImage" if args.fallback or args.no_server_shm else "MIT-SHM"
    if legacy:
        options.extend(["-fbdir", str(work)])
        expected = "mmap"
    with desktop(work, "1920x1080", "-nocursor", *options), process(*command, log=work / "firefox.log") as ff:
        view = FramebufferView(None)
        view.resize(2560, 1600)
        edges = []

        def sample():
            edges.append(offsets(view.grab().toImage()))

        if legacy:
            view.open_framebuffer(work / "Xvfb_screen0")
            view.refresh.timeout.connect(sample)
        else:
            view.open_display(_open_display(os.environ["DISPLAY"], os.environ["XAUTHORITY"]),
                              use_shm=not args.fallback)
            view.captured.connect(sample)
        try:
            view.refresh.start()
            start = time.monotonic()
            while start is not None or len(edges) < args.frames:
                app.processEvents()
                assert ff.poll() is None
                assert legacy or view.worker.isRunning()
                if start is not None:
                    if len({row[0] for row in edges if min(row) >= 0 and max(row) < 325}) >= 6:
                        assert legacy or view.worker.backend == expected, view.worker.backend
                        edges.clear()
                        begin = time.monotonic()
                        start = None
                    elif time.monotonic() - start > 18:
                        raise RuntimeError("Moving video did not start")
                elif time.monotonic() - begin > 10 + args.frames * .2:
                    raise RuntimeError("Capture timeout")
                time.sleep(.001)
            assert start is None and (legacy or view.worker.backend == expected)
            elapsed = time.monotonic() - begin
            if not legacy:
                view.pause()
                # Paused standbys must not update their front frame, including in-flight replies.
                last = view.captured_at
                for _ in range(24):
                    app.processEvents()
                    time.sleep(.01)
                assert view.captured_at == last and not view.fresh()
                view.capture()
                deadline = time.monotonic() + 1
                while view.captured_at == last and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.001)
                assert view.captured_at > last and view.fresh()
        finally:
            view.release()
    invalid = mixed = moving = 0
    previous = None
    for row in edges[:args.frames]:
        invalid += int(min(row) < 0)
        # The original period of 80px is 320px after scaling. Compare modulo
        # that period, including edges that move past the start of the scan.
        if max(abs((x - row[0] + 160) % 320 - 160) for x in row) > 4:
            if mixed < 2:
                print("Misaligned sample", row[::4], flush=True)
            mixed += 1
        moving += int(previous is not None and abs(previous - row[0]) > 2)
        previous = row[0]
    print(dict(backend=expected, frames=args.frames, moving=moving, invalid=invalid, mixed=mixed,
               fps=round(args.frames / elapsed, 2), missed_ticks=getattr(view, "missed", None)), flush=True)
    assert invalid == 0 and moving > args.frames * .65
    if not legacy:
        assert mixed == 0, "Mixed frames on the new capture path"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--deb", type=Path, help="use an unpacked release, including the 0.1.0 control")
    parser.add_argument("--frames", type=int, default=1000)
    parser.add_argument("--fallback", action="store_true", help="force the XGetImage reader")
    parser.add_argument("--no-server-shm", action="store_true", help="also disable MIT-SHM for Firefox")
    with tempfile.TemporaryDirectory(prefix="minttv-tearing-") as temp:
        run(parser.parse_args(), Path(temp))
