"""Exercise the unpacked MintTV deb without installing it or using personal settings."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def check(package, work, live, local=False):
    sidecar = package.with_name(package.name + ".sha256")
    if sidecar.is_file():
        with package.open("rb") as deb:
            digest = hashlib.file_digest(deb, "sha256").hexdigest()
        assert sidecar.read_text().split() == [digest, package.name]
    root = work / "安装 目录"
    subprocess.run(["dpkg-deb", "--extract", package, root], check=True)
    version = subprocess.check_output(["dpkg-deb", "--field", package, "Version"],
                                      text=True).strip()
    launcher = root / "usr/bin/minttv"
    app = root / "usr/lib/minttv"
    assert launcher.resolve(strict=True) == app / "run.sh"
    assert "Exec=minttv\n" in (root / "usr/share/applications/minttv.desktop").read_text()
    menu_icon = root / "usr/share/icons/hicolor/scalable/apps/minttv.svg"
    assert menu_icon.read_bytes() == (app / "assets/icons/minttv.svg").read_bytes()
    assert (app / "assets/logo/minttv-logo.svg").is_file()
    assert (app / "minttv/player/frame_capture.py").is_file()
    assert (app / "minttv/core/preload.py").is_file()
    assert (app / "minttv/input/volume_keys.py").is_file()
    assert all(p.name not in {".venv", "__pycache__", "tests"} and p.suffix != ".log"
               for p in root.rglob("*"))

    # No project on PATH or sys.path. All writes go to this temporary HOME.
    env = dict(HOME=str(work), PATH="/usr/bin:/bin", LANG="C.UTF-8",
               PYTHONHOME="/nonexistent", PYTHONPATH="/nonexistent")

    def run(*args):
        return subprocess.check_output([launcher, *args], text=True, cwd=work, env=env)

    assert run("--version").strip() == f"MintTV {version}"
    assert "--windowed" not in run("--help")
    assert "尚无" in run("--playback-stats")
    assert not (work / ".config/minttv").exists()
    run("--init-config")
    settings = work / ".config/minttv/settings.json"
    prefs = json.loads(settings.read_text())
    assert prefs.pop("channel_info_timeout_ms") == 15000
    assert prefs.pop("settings_version") == 3
    assert prefs["volume_step"] == 1 and prefs["fullscreen"]
    prefs.update(volume=37, last_channel=33, osd_timeout_ms=4250, volume_osd_timeout_ms=2030)
    settings.write_text(json.dumps(prefs))
    channels = settings.with_name("channels.json")
    original = channels.read_bytes()
    bindings = settings.with_name("keybindings.json")
    bindings.write_text(json.dumps(dict(json.loads(bindings.read_text()), K="show_info")))
    saved_keys = bindings.read_bytes()
    run("--init-config")
    assert json.loads(settings.read_text()) == prefs
    lineup = run("--list-channels")
    keys = json.loads(saved_keys)
    assert keys["keybindings_version"] == 2 and keys["Down"] == "channel_next"
    assert keys["Up"] == "channel_previous" and keys["K"] == "show_info"
    assert keys["Escape"] == "escape" and keys["Ctrl+Q"] == "quit" and "fullscreen" not in keys.values()
    assert json.loads(original)["catalog_version"] == 6
    assert "共 39 个频道" in lineup and "重庆卫视" not in lineup
    assert "康巴卫视" not in lineup and "吉林都市" not in lineup
    assert "成都都市生活" not in lineup and "吉林乡村" not in lineup and "吉林影视" in lineup
    assert "央视频官方直播" in next(line for line in lineup.splitlines() if "CCTV-6 电影" in line)
    for name in ("CCTV-1 综合", "四川卫视", "成都新闻综合", "成都少儿", "湖南卫视", "西藏卫视"):
        assert name in lineup
    run("--check-env")
    assert channels.read_bytes() == original and bindings.read_bytes() == saved_keys
    assert json.loads(settings.read_text()) == prefs
    assert not list(app.rglob("*.pyc"))
    print(f"MintTV {version} packaged launcher, environment, channels and settings OK", flush=True)

    if live or local:
        from desktop_controls import desktop, run as controls, silent_output

        with desktop(work) as connection, silent_output() as sink:
            controls(work, connection, sink, live=live, launcher=launcher, timed_osd=local)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Also test live video on a private X display")
    mode.add_argument("--local", action="store_true", help="Verify keyboard and restart with local media")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="minttv-deb-") as tmp:
        check(args.package.resolve(), Path(tmp), args.live, args.local)
