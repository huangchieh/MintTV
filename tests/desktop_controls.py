"""Check startup, pointers and keyboard on a private X display with local media.

Run with .venv/bin/python tests/desktop_controls.py. Use --live to check
the full upgraded lineup on the network. Both modes use temporary settings
and an isolated desktop and sound device.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from Xlib import X, XK, Xutil
from Xlib.ext import xtest
from Xlib.protocol.event import ClientMessage

from desktop_soak import ROOT, desktop, process
from desktop_switch import measure_output, silent_output


def run(work, display, sink, *, live=False, launcher=None, timed_osd=False, single_browser=False):
    config = work / "config"
    command = [launcher] if launcher else ["bash", "run.sh"]
    command.extend(["--config-dir", str(config)])
    subprocess.run([*command, "--init-config"],
                   cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    settings = config / "settings.json"
    channels = config / "channels.json"
    bindings = config / "keybindings.json"
    legacy = json.loads(bindings.read_text())
    legacy.pop("keybindings_version", None)
    legacy.update(Up="channel_next", Down="channel_previous", K="mute",
                  PageUp="channel_next", PageDown="channel_previous",
                  Escape="quit", F="fullscreen")
    bindings.write_text(json.dumps(legacy))
    items = json.loads(channels.read_text())["channels"]
    if live:
        # Simulate the installed v2 catalogue, with empty regional placeholders.
        items = [v for v in items if v["number"] not in {28, *range(33, 40)}]
        for item in items:
            if item["number"] >= 20:
                item["official_page"] = None
        channels.write_text(json.dumps({"catalog_version": 2, "channels": items}))
        cmd = [*command, "--verbose"]
    else:
        channels.write_text(json.dumps({"channels": [v for v in items if v["number"] in (1, 13, 21)]}))
        cmd = [sys.executable, "tests/desktop_fixture.py", str(config)]
        if launcher:
            cmd.extend(["--app-dir", str(launcher.resolve().parent)])
        if single_browser:
            # Start AT-SPI on the private X display, never the user's bus.
            cmd = ["env", "-u", "AT_SPI_BUS_ADDRESS", "GNOME_ACCESSIBILITY=1",
                   "dbus-run-session", "--", *cmd, "--single-browser"]
    original = channels.read_bytes()
    prefs = json.loads(settings.read_text())
    first = 20 if live else 1
    prefs.update(fullscreen=False, muted=False, last_channel=first, default_channel=first,
                 hardware_decoding="no", volume_step=5, settings_version=2)
    if live:
        prefs.pop("settings_version", None)
        prefs.pop("channel_info_timeout_ms", None)
        prefs.update(osd_timeout_ms=4250, volume_osd_timeout_ms=2030)
    elif timed_osd:
        prefs.pop("settings_version", None)
        prefs["channel_info_timeout_ms"] = 30000  # emulate the earlier 0.1.1 build
    settings.write_text(json.dumps(prefs))
    log = work / "config-state" / "minttv.log"
    screen = display.screen().root
    display.xfixes_query_version()
    active = display.intern_atom("_NET_ACTIVE_WINDOW")
    state = display.intern_atom("_NET_WM_STATE")
    full = display.intern_atom("_NET_WM_STATE_FULLSCREEN")

    def press(*names):
        for name in names:
            code = display.keysym_to_keycode(XK.string_to_keysym(name))
            xtest.fake_input(display, X.KeyPress, code)
            xtest.fake_input(display, X.KeyRelease, code)
            display.sync()
            time.sleep(.06)

    def quit_from_keyboard():
        ctrl = display.keysym_to_keycode(XK.string_to_keysym("Control_L"))
        xtest.fake_input(display, X.KeyPress, ctrl)
        try:
            press("q")
        finally:
            xtest.fake_input(display, X.KeyRelease, ctrl)
            display.sync()
        assert app.wait(timeout=15) == 0

    def wait_for(check, label, timeout=6):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            assert app.poll() is None, f"Exited waiting for {label}"
            if check():
                return
            time.sleep(.05)
        raise AssertionError(f"Timed out waiting for {label}")

    def fullscreen():
        prop = screen.get_full_property(active, X.AnyPropertyType)
        if not prop or not prop.value[0]:
            return False
        w = display.create_resource_object("window", prop.value[0])
        flags = w.get_full_property(state, X.AnyPropertyType)
        rect = w.get_geometry()
        return (w.get_wm_name() == "MintTV" and flags and full in flags.value
                and (rect.width, rect.height) == (1280, 720))

    def check_window_modes(number):
        before = log_count(number)
        press("f")
        time.sleep(.2)
        assert fullscreen()
        check_pointer(True)
        minimize_and_restore(fullscreen)
        check_pointer(True)
        for double in (False, True):
            press("Escape")
            wait_for(window_bounds, "native title bar and normal bounds")
            check_pointer(False)
            if not double:
                bounds = window_bounds()
                # A pending number in window mode consumes Esc without closing.
                press("1", "Escape")
                minimize_and_restore(lambda: window_bounds() == bounds)
                check_pointer(False)
            assert window_bounds() == bounds
            if not live and number in (1, 13):
                wait_for(centre_clean, "embedded video after restoring")
            assert measure_output(sink) > -85
            click_title("double" if double else "maximize")
            wait_for(fullscreen, "true fullscreen from native title bar")
            check_pointer(True)
            assert measure_output(sink) > -85 and log_count(number) == before
        print(f"Channel {number}: window bounds {bounds}, pointer, audio, maximize and double-click OK",
              flush=True)

    def minimize_and_restore(restored):
        wid = screen.get_full_property(active, X.AnyPropertyType).value[0]
        player = display.create_resource_object("window", int(wid))
        assert player.get_wm_name() == "MintTV"

        def send(atom, value):
            message = ClientMessage(window=player, client_type=atom, data=(32, [value, 0, 0, 0, 0]))
            screen.send_event(message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            display.sync()

        send(display.intern_atom("WM_CHANGE_STATE"), Xutil.IconicState)
        wait_for(lambda: player.get_attributes().map_state != X.IsViewable, "minimized")
        send(active, 2)
        wait_for(restored, "restore same mode after minimize")
        time.sleep(.2)
        assert restored(), "mode changed after activation"

    def window_bounds():
        prop = screen.get_full_property(active, X.AnyPropertyType)
        if not prop or not prop.value[0]:
            return None
        w = display.create_resource_object("window", prop.value[0])
        if w.get_wm_name() != "MintTV":
            return None
        flags = w.get_full_property(state, X.AnyPropertyType)
        if flags and full in flags.value:
            return None
        size = w.get_geometry()
        origin = screen.translate_coords(w, 0, 0)
        frame = w.get_full_property(display.intern_atom("_NET_FRAME_EXTENTS"), X.AnyPropertyType)
        if not frame or frame.value[2] < 10 or size.width >= 1280 or size.height >= 720:
            return None
        return origin.x, origin.y, size.width, size.height, int(frame.value[2])

    def click_title(button):
        # The private xfwm4 session uses its stock right-hand title buttons.
        x, y, width, _, top = window_bounds()
        left = x + width // 2 if button == "double" else x + width - (30 if button == "maximize" else 10)
        xtest.fake_input(display, X.MotionNotify, x=left, y=y - top // 2)
        for _ in range(2 if button == "double" else 1):
            xtest.fake_input(display, X.ButtonPress, 1)
            xtest.fake_input(display, X.ButtonRelease, 1)
            display.sync()
            time.sleep(.08)

    def hold_escape():
        code = display.keysym_to_keycode(XK.string_to_keysym("Escape"))
        xtest.fake_input(display, X.KeyPress, code)
        display.sync()
        try:
            time.sleep(.95)
        finally:
            xtest.fake_input(display, X.KeyRelease, code)
            display.sync()
        time.sleep(.08)

    def dismiss_then_close(*, by_escape=False):
        hold_escape()
        assert fullscreen(), "Esc should first dismiss the menu or cancel pending digits"
        hold_escape()
        wait_for(window_bounds, "restored player before close")
        if by_escape:
            press("Return", "Escape")
            assert window_bounds() and app.poll() is None, "menu consumed Esc in window mode"
            press("Escape")
        else:
            click_title("close")
        assert app.wait(timeout=15) == 0
        assert "Controller shut down" in log.read_text()

    def volume():
        return json.loads(settings.read_text())["volume"]

    def check_volume_hold(name, direction):
        start = volume()
        code = display.keysym_to_keycode(XK.string_to_keysym(name))
        steps = []
        began = time.monotonic()
        xtest.fake_input(display, X.KeyPress, code)
        display.sync()
        try:
            while time.monotonic() - began < 1.88:
                value = volume()
                if value != start + direction * len(steps):
                    assert value == start + direction * (len(steps) + 1), (value, start, steps)
                    steps.append(round(time.monotonic() - began, 3))
                time.sleep(.01)
        finally:
            xtest.fake_input(display, X.KeyRelease, code)
            display.sync()
        time.sleep(.45)
        print(f"Held {name} 1.88s: {start} -> {volume()} at {steps} seconds", flush=True)
        assert 6 <= len(steps) <= 7 and steps[0] < .25 and steps[1] >= .47
        assert all(.17 < b - a < .4 for a, b in zip(steps[1:], steps[2:]))
        assert volume() == start + direction * len(steps), "volume changed after release"
        assert fullscreen() and measure_output(sink) > -85

    def centre_clean():
        # The fixture paints the central 10% solid green. Xvfb's default
        # cursor is at (640,360) even when no pointer events were sent.
        data = screen.get_image(615, 342, 50, 36, X.ZPixmap, 0xffffffff).data
        return all(abs(v - target) < 4 for k, target in enumerate((80, 112, 48))
                   for v in data[k::4])

    def check_channel_strip():
        # The startup cover and red fixture have no bright blue here. Locate
        # the white text on either side of the divider at 1280×720.
        def rows(x, width):
            blue = screen.get_image(x, 29, width, 70, X.ZPixmap, 0xffffffff).data[::4]
            return [y for y in range(70) if max(blue[width * y:width * (y + 1)]) > 225]

        label, status = rows(48, 190), rows(260, 160)
        if not label or not status:
            return False
        assert 20 <= label[-1] - label[0] <= 29, label
        assert all(abs(label[i] - status[i]) <= 1 for i in (0, -1)), (label, status)
        print(f"Matching channel and status ink at y={29+label[0]}..{29+label[-1]} "
              f"and {29+status[0]}..{29+status[-1]}", flush=True)
        return True

    def timed_label(source, started):
        # The test video on channel 1 is tinted red and has no bright blue.
        # Sample the white glyphs and an independent moving part of the video.
        assert not live
        def visible():
            data = screen.get_image(32, 29, 535, 83, X.ZPixmap, 0xffffffff).data
            rows = [y for y in range(83)
                    if max(data[4 * 535 * y:4 * 535 * (y + 1):4]) > 220]
            if not rows:
                return False
            assert 20 <= rows[-1] - rows[0] <= 29, "expected 25 px channel label at 720p"
            return True

        def motion():
            return screen.get_image(40, 330, 440, 240, X.ZPixmap, 0xffffffff).data[1::68]

        wait_for(visible, f"{source} label")
        checkpoints = 0
        while time.monotonic() - started < 14.65:
            assert visible() and centre_clean(), f"{source} disappeared early"
            if time.monotonic() - started >= 1 + checkpoints * 3:
                previous = motion()
                assert measure_output(sink, .35) > -85 and previous != motion()
                checkpoints += 1
            time.sleep(.2)
        assert visible() and checkpoints == 5
        wait_for(lambda: not visible(), f"{source} expiry", 2)
        duration = time.monotonic() - started
        assert 14.99 <= duration <= 16.5
        print(f"{source} visible for {duration:.3f}s, picture and audio OK", flush=True)

    def check_pointer(hidden):
        # XGetImage omits the outer desktop cursor. Query that cursor
        # separately from the pointer baked into an inner framebuffer.
        xtest.fake_input(display, X.MotionNotify, x=640, y=360)
        display.sync()
        def matches():
            image = display.xfixes_get_cursor_image(screen)
            return any(pixel >> 24 for pixel in image.cursor_image) != hidden
        wait_for(matches, f"desktop cursor hidden={hidden}")

    def log_count(number):
        return log.read_text().count(f"Tune ready channel={number} ") if log.exists() else 0

    def tune(number, *keys, before=None):
        if before is None:
            before = log_count(number)
        start = time.monotonic()
        press(*keys)
        wait_for(lambda: log_count(number) > before, f"channel {number}", 90 if live else 45)
        elapsed = round(1000 * (time.monotonic() - start))
        # The timing line precedes the atomic settings write.
        wait_for(lambda: json.loads(settings.read_text())["last_channel"] == number,
                 f"saved channel {number}")
        if live:
            wait_for(fullscreen, "real player still embedded")
            check_pointer(True)
            def frame():
                return screen.get_image(0, 160, 1280, 320, X.ZPixmap, 0xffffffff).data[1::404]
            previous = frame()
            level = measure_output(sink, 4)
            motion = frame() != previous
            print(f"channel {number} ready_ms={elapsed} dbfs={level} motion={motion}", flush=True)
            assert level > -85 and motion
            return
        if number in (1, 13):
            wait_for(centre_clean, "pointer-free picture")
        assert measure_output(sink) > -85
        print(f"channel {number} picture and audio OK", flush=True)

    if live:
        with process(*cmd, log=work / "console.log") as app:
            wait_for(fullscreen, "full-screen boot before first video", 10)
            tune(20, before=0)
            check_window_modes(20)
            assert log_count(20) == 1
            tune(21, "Return", "Down", "Return")
            check_window_modes(21)
            tune(20, "Return", "Up", "Return")
            tune(33, "3", "3", "Return")
            tune(1, "1", "Return")
            check_window_modes(1)
            assert log_count(1) == 1
            quit_from_keyboard()
        assert app.returncode == 0 and channels.read_bytes() == original
        saved = json.loads(settings.read_text())
        assert saved["channel_info_timeout_ms"] == 15000
        assert saved["osd_timeout_ms"] == 4250 and saved["volume_osd_timeout_ms"] == 2030
        print("Upgraded lineup, menu directions, digits and embedded fullscreen OK", flush=True)
        return
    with process(*cmd, log=work / "console.log") as app:
        if timed_osd:
            wait_for(lambda: fullscreen() and check_channel_strip(), "cold-start status", 15)
        tune(1, before=0)
        wait_for(fullscreen, "default fullscreen")
        check_window_modes(1)
        wait_for(centre_clean, "pointer-free picture")
        assert log_count(1) == 1 and measure_output(sink) > -85
        print("Fullscreen boot, legacy shortcut, cursor and continuity OK", flush=True)
        press("Escape")
        wait_for(window_bounds, "window before changing channels")
        bounds = window_bounds()
        tune(13, "Down")
        tune(1, "Up")
        check_pointer(False)
        assert window_bounds() == bounds
        click_title("maximize")
        wait_for(fullscreen, "fullscreen after windowed channel changes")
        check_pointer(True)
        wait_for(centre_clean, "full picture after windowed channel changes")
        print("Windowed channel changes retained bounds, video alignment and cursor OK", flush=True)
        # Accelerate X11's own repeat on this private display. Then disable
        # it on the mpv channel. The application cadence must stay constant.
        subprocess.run(["xset", "r", "rate", "140", "45"], check=True)
        press("Right")
        wait_for(lambda: volume() == prefs["volume"] + 1, "one-point tap")
        press("Left")
        wait_for(lambda: volume() == prefs["volume"], "opposite tap")
        check_volume_hold("Right", 1)
        tune(21, "Return", "Up", "Return")
        check_window_modes(21)
        subprocess.run(["xset", "r", "off"], check=True)
        check_volume_hold("Left", -1)
        subprocess.run(["xset", "r", "on"], check=True)
        difference = prefs["volume"] - volume()
        if difference:
            press("Right" if difference > 0 else "Left")
        wait_for(lambda: volume() == prefs["volume"], "volume after both holds")
        tune(1, "Return", "Down", "Return")
        tune(13, "Return", "Down", "Return")
        tune(1, "Return", "Up", "Return")
        tune(13, "Down")
        before = time.monotonic()
        tune(1, "Up")
        assert json.loads(bindings.read_text()) == legacy
        if timed_osd:
            timed_label("channel key", before)
            before = time.monotonic()
            press("i")
            timed_label("I key", before)
            before_count = log_count(1)
            press("3", "9", "Return")
            wait_for(check_channel_strip, "unknown channel notice beside current label")
            def strip_hidden():
                image = screen.get_image(32, 29, 430, 70, X.ZPixmap, 0xffffffff)
                return max(image.data[::4]) <= 220

            wait_for(strip_hidden, "unknown channel status expiry", 5)
            assert log_count(1) == before_count and centre_clean() and measure_output(sink) > -85
        tune(13, "Next")
        tune(1, "Prior")
        press("Return", "Down")
        dismiss_then_close()
    assert app.returncode == 0
    previous = log_count(1)
    with process(*cmd, "--windowed", log=work / "windowed.log") as app:
        tune(1, before=previous)
        wait_for(fullscreen, "old --windowed launch is still fullscreen")
        check_pointer(True)
        wait_for(centre_clean, "fullscreen picture")
        tune(13, "1", "3", "Return")
        tune(1, "BackSpace")
        tune(13, "BackSpace")
        press("Right", "m")
        press("1")
        dismiss_then_close(by_escape=True)
    saved = json.loads(settings.read_text())
    assert saved["last_channel"] == 13 and saved["volume"] == prefs["volume"] + 1 and saved["muted"]
    assert saved["channel_info_timeout_ms"] == 15000 and saved["settings_version"] == 3
    assert saved["volume_step"] == 1 and saved["fullscreen"]
    print("Menu, digits, volume, mute, held Esc, windowed Esc exit and title-bar close OK", flush=True)
    previous = log_count(13)
    with process(*cmd, log=work / "restart.log") as app:
        wait_for(lambda: log_count(13) > previous, "restore channel 13", 45)
        wait_for(lambda: fullscreen() and centre_clean(), "restart in fullscreen")
        assert measure_output(sink, .8) < -85, "mute preference lost after restart"
        press("m")
        time.sleep(.5)
        assert measure_output(sink, .8) > -85, "unmute failed after restart"
        press("Escape", "Escape")
        assert app.wait(timeout=15) == 0
        assert "Controller shut down" in log.read_text()
    restored = json.loads(settings.read_text())
    assert restored["volume"] == saved["volume"] and not restored["muted"]
    print("Restart restored channel, volume, mute and fullscreen. Two quick Esc presses exited OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Use the real v2 upgrade scenario")
    mode.add_argument("--single-browser", action="store_true", help="Use the Linux Firefox fallback")
    mode.add_argument("--timed-osd", action="store_true", help="also time two complete on-screen labels")
    args = parser.parse_args()
    directory = Path(tempfile.mkdtemp(prefix="minttv-controls-"))
    print(directory, flush=True)
    with desktop(directory) as connection, silent_output() as output:
        run(directory, connection, output, live=args.live, timed_osd=args.timed_osd,
            single_browser=args.single_browser)
