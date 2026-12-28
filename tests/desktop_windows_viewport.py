"""Optional Chromium check of WebView2 layout, pointer and frame selection.

Requires Selenium, a Chrome-compatible browser and its matching driver.
It only uses a temporary browser profile and a synthetic local page by default.
"""

import argparse
import json
import os
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "minttv/player/webview2.js").read_text(encoding="utf-8")

# A broadcaster's normal layout can be wider AND taller than the TV. Include
# inner scrolling and a player inside a transformed, scrollable container.
PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
    html,body{min-width:1990px;min-height:1300px;overflow:scroll!important}
    section{width:450px;height:100px;overflow:scroll;transform:translateX(20px)}
    video{width:640px;height:360px}
    .tail{width:2300px;height:1700px}
    </style></head><body>
    <span class="tvSelect">测试台</span>
    <section><video controls muted></video><div class="tail"></div></section>
    <div class="tail"></div>
    <script>
    function installPlayer() {
        const v = document.createElement('video');
        document.querySelector('video').replaceWith(v);
        v.muted=true; v.controls=true;
        for (const [name, value] of Object.entries({
            paused:false, readyState:4, videoWidth:640, videoHeight:360, currentTime:0.75
        })) Object.defineProperty(v, name, {value, writable:true});
        v.pause = () => { v.paused = true; };
        v.play = async () => { v.paused = false; v.dispatchEvent(new Event("play")); };
        v.requestVideoFrameCallback = callback => { window.nextFrame = callback; };
    }
    installPlayer();
    </script></body></html>"""

MEASURE = """
    const root = document.documentElement;
    const video = document.querySelector('video');
    const last = (x,y) => document.elementFromPoint(x,y) === video;
    const w = innerWidth, h = innerHeight;
    return {
        gutters:[w-root.clientWidth, h-root.clientHeight],
        corners:[[1,1],[w-2,1],[1,h-2],[w-2,h-2]].every(([x,y])=>last(x,y)),
        fit:getComputedStyle(video).objectFit,
        cursor:getComputedStyle(video).cursor,
        mediaControls:video.controls
    };
"""


def exercise(browser, url):
    station = dict(provider="yangshipin", name="测试台", url=url)
    script = SCRIPT[SCRIPT.index("((station,"):].replace(
        "__STATION__", json.dumps(station)).replace("__VOLUME__", "0.5")
    browser.get(url)
    for index, (width, height) in enumerate(((1280, 720), (937, 601), (1479, 905), (1024, 768))):
        browser.set_window_size(width, height)
        # Simulate a delayed style reset or quality switch by the provider.
        browser.execute_script("""
            for (const node of [document.body, document.documentElement]) {
                node.style.setProperty('overflow','scroll','important');
                node.style.setProperty('scrollbar-gutter','stable both-edges','important');
                node.style.setProperty('scrollbar-width','auto','important');
            }
            if (arguments[0]) installPlayer();
        """, index == 2)
        for cursor in ("none", "default", "none"):
            browser.execute_script("""
                document.querySelector('video').style.setProperty('cursor', 'pointer', 'important');
            """)
            info = browser.execute_script("return " + script.replace("__CURSOR__", json.dumps(cursor)))
            dims = browser.execute_script(MEASURE)
            print(width, height, dims)
            assert info and dims["gutters"] == [0, 0] and dims["corners"]
            assert dims["fit"] == "contain" and not dims["mediaControls"]
            assert dims["cursor"] == cursor
    exercise_handoff(browser, station)


def exercise_handoff(browser, station):
    def poll(request):
        script = SCRIPT[SCRIPT.index("((station,"):].replace(
            "__STATION__", json.dumps(dict(station, presentation=request)))
        script = script.replace("__VOLUME__", "0.5").replace("__CURSOR__", '"none"')
        return browser.execute_script("return " + script)

    assert poll(1)["presented"] == 0
    browser.execute_script("window.oldFrame = window.nextFrame")
    assert poll(2)["presented"] == 0
    browser.execute_script("window.oldFrame()")
    assert poll(2)["presented"] == 0
    browser.execute_script("window.nextFrame()")
    assert poll(2)["presented"] == 2
    # A broadcaster may try to restart the outgoing page on its own.
    assert browser.execute_script("""
        const video = document.querySelector('video[data-minttv-main]');
        video[Symbol.for('minttv.hold')]();
        video.play();
        return video.paused;
    """)
    assert poll(3)["presented"] == 0
    browser.execute_script("window.nextFrame()")
    assert poll(3)["presented"] == 3
    browser.execute_script("installPlayer()")
    assert poll(3)["presented"] == 0
    print("Later selection, pause, resume and replacement player OK")


def main():
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--driver", required=True)
    parser.add_argument("--scale", type=float, choices=(1, 1.25, 1.5, 1.75, 2), default=1)
    args = parser.parse_args()
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "localhost,127.0.0.1"
    with tempfile.TemporaryDirectory(prefix="minttv-viewport-") as folder:
        tmp = Path(folder)
        page = tmp / "viewport.html"
        page.write_text(PAGE, encoding="utf-8")
        opts = webdriver.ChromeOptions()
        opts.binary_location = str(Path(args.browser).resolve())
        opts.add_argument(f"--force-device-scale-factor={args.scale}")
        # Exercise the CSS on its own. Do not rely on any WebView2 startup flag.
        for option in ("--user-data-dir=" + str(tmp / "profile"), "--disable-background-networking",
                       "--mute-audio", "--no-first-run", "--no-default-browser-check", "--disable-sync"):
            opts.add_argument(option)
        with webdriver.Chrome(service=Service(executable_path=args.driver), options=opts) as view:
            exercise(view, page.as_uri())


if __name__ == "__main__":
    main()
