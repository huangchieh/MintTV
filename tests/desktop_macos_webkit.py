"""Check Mac player scripts with real WebKitGTK media on a private Linux desktop.

Run through xvfb-run and dbus-run-session. The browser also has a native mute
to avoid playing the test tone. No real broadcaster or login is involved.
"""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2 as WK  # noqa: E402


class Media(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError):
            pass


def check(folder, source, base):
    browser = WK.WebView.new_with_user_content_manager(WK.UserContentManager())
    browser.get_settings().set_media_playback_requires_user_gesture(False)
    browser.set_is_muted(True)
    gate = (source / "webkit_audio.js").read_text()
    browser.get_user_content_manager().add_script(WK.UserScript.new(
        gate, WK.UserContentInjectedFrames.ALL_FRAMES, WK.UserScriptInjectionTime.START, None, None))
    poll = (source / "webview2.js").read_text()
    page = base + "/tv/home/?pid=1234"
    station = dict(provider="yangshipin", name="CCTV1", url=page)
    window = Gtk.Window()
    window.set_default_size(960, 540)
    window.add(browser)
    window.show_all()
    context = GLib.MainContext.default()

    def pump(duration):
        end = time.monotonic() + duration
        while time.monotonic() < end:
            while context.pending():
                context.iteration(False)
            time.sleep(.005)

    def js(expression):
        out = []

        def done(view, result, *_):
            try:
                out.append(json.loads(view.evaluate_javascript_finish(result).to_string()))
            except Exception as exc:
                out.append(exc)
        browser.evaluate_javascript("JSON.stringify((\n" + expression + "\n))", -1,
                                    None, None, None, done, None)
        until = time.monotonic() + 6
        while not out and time.monotonic() < until:
            pump(.01)
        if not out:
            raise RuntimeError("no WebKit script result")
        if isinstance(out[0], Exception):
            raise out[0]
        return out[0]

    def observe(request, hidden=True):
        descriptor = json.dumps(dict(station, presentation=request))
        return js(poll.replace("__STATION__", descriptor).replace("__VOLUME__", "0.37")
                  .replace("__CURSOR__", '"none"' if hidden else '"default"'))

    def wait_presented(request, hidden=True):
        limit = time.monotonic() + 14
        while time.monotonic() < limit:
            sample = observe(request, hidden)
            if sample and sample.get("presented") == request:
                return sample
            pump(.09)
        raise AssertionError(("no submitted frame", sample, js(
            "(() => {const v=document.querySelector('video');return [v?.paused,v?.readyState,"
            "v?.error?.code,v?.currentTime,v?.videoWidth,document.title];})()")))

    try:
        browser.load_uri(page)
        pump(.6)
        first = wait_presented(1)
        print("WebKit first frame", first, flush=True)
        assert first.get("audio") is not False
        assert js("document.querySelector('video').muted")
        assert js("(() => {const v=document.querySelector('video');v.muted=false;return v.muted})()")
        assert js("document.documentElement.scrollWidth === innerWidth && "
                  "document.documentElement.scrollHeight === innerHeight")
        assert js("getComputedStyle(document.querySelector('video')).cursor") == "none"
        assert js("(() => {window[Symbol.for('minttv.audio')](true);"
                  "const v=document.querySelector('video');return !v.muted && Math.abs(v.volume-.37)<.01})()")
        assert js("(() => {const v=document.querySelector('video');const p=v.parentNode;"
                  "v.remove();window[Symbol.for('minttv.audio')](false);"
                  "p.appendChild(v);return v.muted;})()")
        assert js("(() => {window[Symbol.for('minttv.audio')](false); "
                  "const v=document.querySelector('video');v[Symbol.for('minttv.hold')]();"
                  "return v.paused && v.muted;})()")
        window.resize(730, 465)
        pump(.15)
        second = wait_presented(2, False)
        assert second["time"] > first["time"]
        assert js("getComputedStyle(document.querySelector('video')).cursor") == "default"
        assert js("(() => {const v=document.querySelector('video');const n=document.createElement('video');"
                  "n.src=v.src;n.autoplay=true;v.replaceWith(n);return true;})()")
        pump(.25)
        third = wait_presented(3)
        assert js("document.querySelector('video').muted")
        print("WebKit replacement", third, "audio gate, cursor, resize, freeze and resume OK")
    finally:
        window.destroy()
        pump(.05)


if __name__ == "__main__":
    source = Path(__file__).resolve().parents[1]
    if len(sys.argv) > 1:
        source = Path(sys.argv[1]).resolve() / "Contents/Resources/app"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tv/home").mkdir(parents=True)
        (root / "tv/home/index.html").write_text(
            "<title>MintTV local</title><div class='tvSelect'>CCTV1</div>"
            "<div style='width:2200px;height:1800px;transform:translateX(10px)'>"
            "<video src='/pattern.mp4' autoplay loop controls></video></div>")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
                        "testsrc2=s=320x180:r=15", "-f", "lavfi", "-i", "sine=frequency=660",
                        "-t", "30", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2",
                        "-c:a", "aac", "-movflags", "faststart", str(root / "pattern.mp4")], check=True)
        with ThreadingHTTPServer(("127.0.0.1", 0), partial(Media, directory=str(root))) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            check(root, source / "minttv/player", f"http://127.0.0.1:{server.server_port}")
            server.shutdown()
