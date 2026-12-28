"""Play local HLS and FLV fixtures through the Mac adapter on the Linux build host.

Only test media and a private audio sink are used. This is not a Cocoa test.
"""

from functools import partial
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from desktop_switch import measure_output, silent_output


def generate(folder, name, colour, hz):
    out = ["-f", "hls", "-hls_time", "1", "-hls_list_size", "0"] if name.endswith("m3u8") else []
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=" + colour + ":s=320x180:r=15", "-f", "lavfi", "-i",
                    f"sine=frequency={hz}:sample_rate=48000", "-t", "60", "-threads", "2",
                    "-c:v", "libx264", "-g", "15", "-preset", "ultrafast", "-c:a", "aac",
                    *out, str(folder / name)], check=True)


class LocalMedia(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass


def check(sink, base):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
    os.environ["QT_AUDIO_BACKEND"] = "pulseaudio"
    from PySide6.QtMultimedia import QAudioOutput, QMediaDevices
    from PySide6.QtWidgets import QApplication, QWidget
    from minttv.player import mac_media
    from minttv.player.rolling_player import RollingPlayer

    app = QApplication([])
    device = next(d for d in QMediaDevices.audioOutputs() if bytes(d.id()).decode() == sink)
    # Qt can prefer the desktop's default even when PULSE_SINK has been set.
    mac_media.QAudioOutput = lambda owner: QAudioOutput(device, owner)
    host = QWidget()
    host.resize(800, 550)
    host.show()
    pool = RollingPlayer(host, lambda _: mac_media.MacMediaPlayer(), "auto", 10000)
    started, errors = [], []
    pool.playback_started.connect(started.append)
    pool.load_failed.connect(lambda *args: errors.append(args))
    urls = {n: (base + suffix,) for n, suffix in enumerate(["red.m3u8", "blue.flv"], 1)}

    def wait(check):
        until = time.monotonic() + 15
        while time.monotonic() < until:
            app.processEvents()
            if errors:
                raise AssertionError(errors)
            if check():
                return
            time.sleep(.008)
        raise AssertionError((started, errors, [(s.url, s.started, s.buffering) for s in pool.slots]))

    def level():
        with ThreadPoolExecutor(1) as worker:
            future = worker.submit(measure_output, sink, .55)
            wait(future.done)
            print("isolated audio level", future.result(), flush=True)
            return future.result()

    def select(number, request):
        pool.prepare(number, urls)
        pool.load(urls[number][0], request)
        wait(lambda: started and started[-1] == request)
        assert pool.active.player.audio_ready()
        image = pool.display.frame.image
        pixel = image.pixelColor(image.width() // 2, image.height() // 2)
        assert (pixel.red() if number == 1 else pixel.blue()) > 185, pixel
        assert all(s.player._audio.isMuted() for s in pool.slots if s is not pool.active and s.number)
        print(f"request {request}, channel {number}, picture {pixel.name()}, audio track present", flush=True)

    try:
        pool.set_volume(50)
        select(1, 1)
        wait(lambda: pool.can_promote(2))
        assert level() > -85, "foreground silent"
        pool.set_muted(True)
        time.sleep(.45)
        assert level() < -85, "standby leaking audio"
        pool.set_muted(False)
        assert pool.toggle_pause()
        assert not pool.toggle_pause()
        for request, number in enumerate([2, 1, 2, 1], 2):
            frozen = pool.display.frame
            assert pool.hold_picture() and pool.can_promote(number)
            pool.leave()
            assert pool.display.frame is frozen
            select(number, request)
            assert level() > -85, "switch lost audio"
        assert started == [1, 2, 3, 4, 5]
        print("Mac media adapter: HLS, FLV, muted standby, retained frame and 4 warm switches OK")
    finally:
        pool.release()
        mac_media.QAudioOutput = QAudioOutput
        host.close()
        app.processEvents()


if __name__ == "__main__":
    source = Path(__file__).resolve().parents[1]
    if len(sys.argv) > 1:
        source = Path(sys.argv[1]).resolve() / "Contents/Resources/app"
    sys.path.insert(0, str(source))
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        generate(root, "red.m3u8", "red", 640)
        generate(root, "blue.flv", "blue", 960)
        with ThreadingHTTPServer(("127.0.0.1", 0), partial(LocalMedia, directory=str(root))) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with silent_output() as output:
                check(output, f"http://127.0.0.1:{server.server_port}/")
            server.shutdown()
