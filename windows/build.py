"""Build a Windows x64 MintTV installer on Linux Mint without root or Wine."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import tomllib
import uuid
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BUILD = ROOT / "build/windows"
CACHE = BUILD / "cache"
DEPS = json.loads((HERE / "dependencies.json").read_text(encoding="utf-8"))
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
TOOL_PREFIX = "x86_64-w64-mingw32-"
QT_BINARIES = {
    "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Svg.dll", "pyside6.abi3.dll",
    "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "plugins/platforms/qwindows.dll",
    "plugins/imageformats/qsvg.dll", "plugins/imageformats/qjpeg.dll",
    "plugins/imageformats/qico.dll", "plugins/iconengines/qsvgicon.dll",
    "plugins/styles/qmodernwindowsstyle.dll",
}
CONFIG = ("channels.json", "official_channels.json", "settings.json", "keybindings.json")
LINUX_ONLY = {"official_browser.py", "preloaded_browser.py", "frame_capture.py",
              "browser_audio.py", "cctv_fullscreen.py"}


def run(*args, cwd=None, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, **kwargs)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dependency(key, offline):
    spec = DEPS[key]
    path = CACHE / spec["name"]
    if path.is_file() and sha256(path) == spec["sha256"]:
        return path
    if offline:
        raise SystemExit(f"缺少有效的离线缓存 {path.name}")
    print(f"[MintTV] 正在获取 {path.name}", flush=True)
    urls = [spec["url"]]
    if spec.get("tool"):
        urls.append(spec["url"].replace("mirror.fi.ossplanet.net", "archive.ubuntu.com"))
    if key == "bootstrapper":
        urls.append("https://go.microsoft.com/fwlink/p/?LinkId=2124703")
    with tempfile.TemporaryDirectory(dir=CACHE) as temp:
        for url in urls:
            part = Path(temp) / "download"
            # Resume interrupted downloads. Never execute or unpack partial data.
            for _ in range(4):
                result = subprocess.run(["curl", "-fsSL", "--proto", "=https", "--connect-timeout",
                                         "20", "--max-time", "300", "-C", "-", "-o", part, url])
                if result.returncode == 0:
                    if sha256(part) == spec["sha256"]:
                        part.replace(path)
                        return path
                    break
                if result.returncode not in (18, 28, 56):
                    break
            if part.exists():
                part.unlink()
    raise SystemExit(f"下载失败或校验不符，未使用 {path.name}。请检查网络或更新依赖清单。")


def toolchain(files, temp):
    # Always extract the verified archives into a fresh private build tree.
    for key, spec in DEPS.items():
        if spec.get("tool"):
            run("dpkg-deb", "-x", files[key], temp / "sdk")
    tools = temp / "sdk/usr"
    os.environ["PATH"] = str(tools / "bin") + os.pathsep + os.environ["PATH"]
    os.environ["NSISDIR"] = str(tools / "share/nsis")
    os.environ["LC_ALL"] = "C.UTF-8"


def icons(path):
    """Render the existing orange TV artwork to native multi-resolution ICO."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QGuiApplication, QIcon

    app = QGuiApplication.instance() or QGuiApplication([])
    icon = QIcon(str(ROOT / "assets/icons/minttv.svg"))
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    header = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    body = bytearray()
    for side in sizes:
        data = QByteArray()
        stream = QBuffer(data)
        stream.open(QIODevice.OpenModeFlag.WriteOnly)
        if not icon.pixmap(side, side).save(stream, "PNG"):
            raise SystemExit("无法生成 Windows 图标，请检查 Qt SVG 插件。")
        stream.close()
        header.extend(struct.pack("<BBBBHHII", side % 256, side % 256, 0, 0, 1, 32, len(data),
                                  6 + 16 * len(sizes) + len(body)))
        body.extend(bytes(data))
    path.write_bytes(header + body)


def runtime(files, app, work):
    notes = app / "licenses"
    notes.mkdir(parents=True)
    with ZipFile(files["python-win"]) as python:
        for name in python.namelist():
            if name.endswith((".pyd", ".dll", ".zip", ".txt")):
                python.extract(name, app)
    (app / "python314._pth").write_text("python314.zip\n.\n", encoding="ascii")
    for package in ("pyside6", "shiboken6", "python_mpv"):
        with ZipFile(files[package]) as wheel:
            for name in wheel.namelist():
                if ".dist-info/" in name:
                    if "/licenses/" in name or name.endswith("/METADATA"):
                        wheel.extract(name, notes)
                elif name == "mpv.py" or (
                    name.startswith("shiboken6/") and name.endswith((".pyd", ".dll", ".py"))
                ) or (name.startswith("PySide6/") and (
                    name[8:] in QT_BINARIES or
                    (name.endswith(".py") and (name.count("/") == 1 or name.startswith("PySide6/support/")))
                )):
                    wheel.extract(name, app)
    for name in QT_BINARIES:
        if not (app / "PySide6" / name).exists():
            raise SystemExit(f"Qt 文件缺失 {name}")
    with ZipFile(files["webview2"]) as sdk:
        (app / "WebView2Loader.dll").write_bytes(sdk.read("build/native/x64/WebView2Loader.dll"))
        for name in ("LICENSE.txt", "NOTICE.txt"):
            (notes / ("WebView2-" + name)).write_bytes(sdk.read(name))
        # MinGW has a case-sensitive eventtoken.h and requires UUID declarations.
        header = sdk.read("build/native/include/WebView2.h").decode("utf-8-sig")
        (work / "WebView2.h").write_text(header.replace('"EventToken.h"', '"eventtoken.h"'), encoding="utf-8")
        declarations = []
        cpp = (HERE / "webview.cpp").read_text(encoding="utf-8")
        for guid, interface in re.findall(r'MIDL_INTERFACE\("([0-9a-fA-F-]+)"\)\s+(\w+)\s+:', header):
            if interface not in cpp:
                continue
            value = uuid.UUID(guid)
            fields = (*value.fields[:3], *value.bytes[8:])
            declarations.append("__CRT_UUID_DECL(" + interface + ", " + ", ".join(map(hex, fields)) + ")")
        (work / "minttv_iids.h").write_text("\n".join(declarations) + "\n", encoding="ascii")
    with (app / "mpv-2.dll").open("wb") as dll:
        run("7z", "x", "-so", files["mpv-dev"], "libmpv-2.dll", stdout=dll)
    for name in ("GPL-2", "GPL-3", "LGPL-2.1", "LGPL-3"):
        shutil.copyfile(Path("/usr/share/common-licenses") / name, notes / (name + ".txt"))
    shutil.copyfile(ROOT / "LICENSE", notes / "MintTV.txt")
    shutil.copyfile(ROOT / "NOTICE", notes / "MintTV-NOTICE.txt")
    shutil.copyfile(HERE / "notices.txt", notes / "README.txt")
    shutil.copyfile(HERE / "dependencies.json", notes / "dependencies.json")
    (app / "README.txt").write_text((HERE / "README.txt").read_text(encoding="utf-8"),
                                    encoding="utf-8-sig", newline="\r\n")


def sources(app):
    for source in (ROOT / "minttv").rglob("*"):
        if (source.is_symlink() or not source.is_file() or source.name in LINUX_ONLY
                or (source.suffix != ".py" and source.name != "webview2.js")):
            continue
        target = app / source.relative_to(ROOT)
        if source.suffix == ".py":
            compile(source.read_bytes(), str(target), "exec")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for folder in ("icons", "logo"):
        for svg in (ROOT / "assets" / folder).glob("*.svg"):
            target = app / svg.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(svg, target)
    (app / "config").mkdir()
    for name in CONFIG:
        src = ROOT / "config" / name
        json.loads(src.read_text(encoding="utf-8"))
        shutil.copyfile(src, app / "config" / name)


def native(app, work):
    icons(work / "MintTV.ico")
    shutil.copyfile(HERE / "launcher.manifest", work / "launcher.manifest")
    rc = (HERE / "launcher.rc").read_text(encoding="utf-8")
    rc = rc.replace("VERSION_NUM", VERSION.replace(".", ",") + ",0").replace("VERSION_STR", f'"{VERSION}"')
    (work / "launcher.rc").write_text(rc, encoding="ascii")
    run(TOOL_PREFIX + "windres", "--preprocessor=" + TOOL_PREFIX + "gcc-posix",
        "--preprocessor-arg=-E", "--preprocessor-arg=-xc", "-i", "launcher.rc", "-o", "launcher.o", cwd=work)
    cxx = [TOOL_PREFIX + "g++-posix", "-O2", "-s", "-std=c++17", "-static",
           "-Wl,--no-insert-timestamp", "-Wl,--dynamicbase", "-Wl,--nxcompat", "-I."]
    run(*cxx, "-municode", "-mwindows", HERE / "launcher.cpp", "launcher.o",
        "-lshell32", "-lole32", "-o", app / "MintTV.exe", cwd=work)
    run(*cxx, "-shared", HERE / "webview.cpp", app / "WebView2Loader.dll",
        "-lole32", "-luuid", "-o", app / "MintTVWeb.dll", cwd=work)


def verify(app):
    if not (app / "minttv/player/webview2.js").is_file():
        raise SystemExit("缺少 WebView2 播放脚本")
    py_version = re.search(r'^__version__\s*=\s*"([\d.]+)"', (app / "minttv/__init__.py").read_text(), re.M)
    if not py_version or py_version.group(1) != VERSION:
        raise SystemExit("程序版本与 pyproject.toml 不一致")
    # Check PE machine types as well as the dependency closure for local DLLs.
    for binary in app.rglob("*"):
        if binary.suffix.lower() not in {".dll", ".pyd", ".exe"}:
            continue
        with binary.open("rb") as fh:
            fh.seek(60)
            fh.seek(int.from_bytes(fh.read(4), "little"))
            if fh.read(6) != b"PE\0\0\x64\x86":
                raise SystemExit(f"运行组件并非 Windows x64 格式 {binary}")
    local = {p.name.lower() for p in app.rglob("*.dll")}
    for file in (app / "MintTV.exe", app / "MintTVWeb.dll", app / "WebView2Loader.dll", app / "mpv-2.dll",
                 *app.rglob("*.pyd"), *app.glob("PySide6/**/*.dll"), *app.glob("shiboken6/*.dll")):
        info = subprocess.check_output([TOOL_PREFIX+"objdump", "-p", file], text=True, errors="replace")
        for name in re.findall(r"DLL Name: (.+)", info.lower(), re.I):
            if name.startswith(("lib", "qt6", "pyside6", "shiboken", "msvcp", "vcruntime", "python",
                                "webview2", "concrt")) and name not in local:
                raise SystemExit(f"{file.name} 缺少依赖 {name}")


def installer(app, work, files, dest):
    # The uninstaller only removes named package files. Preserve even unknown
    # files put into the program directory after installation.
    commands = []
    for path in sorted(app.rglob("*"), reverse=True):
        command = "RMDir" if path.is_dir() else "Delete"
        relative = str(path.relative_to(work)).replace("/", "\\")
        commands.append(f'{command} "$INSTDIR\\{relative}"')
    (work / "uninstall-files.nsh").write_text("\n".join(commands) + "\n", encoding="utf-8")
    shutil.copyfile(HERE / "installer.nsi", work / "installer.nsi")
    shutil.copyfile(files["bootstrapper"], work / "MicrosoftEdgeWebview2Setup.exe")
    run("makensis", "-V2", "-INPUTCHARSET", "UTF8", f"-DVERSION={VERSION}", "installer.nsi", cwd=work)
    temp = work / "MintTV-Setup.exe"
    run("7z", "t", temp, stdout=subprocess.DEVNULL)
    dest.parent.mkdir(exist_ok=True, parents=True)
    digest = sha256(temp)
    temp.replace(dest)
    dest.with_suffix(".exe.sha256").write_text(f"{digest}  {dest.name}\n", encoding="ascii")
    print(f"[MintTV] {dest}  ({dest.stat().st_size / 1024**2:.1f} MiB)\nSHA-256  {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="only use verified cached dependencies")
    parser.add_argument("--stage", type=Path, help="also copy the unpacked program to a new directory")
    args = parser.parse_args()
    if not re.fullmatch(r"\d+\.\d+\.\d+", VERSION):
        raise SystemExit("版本号须为三段数字")
    for tool in ["curl", "7z", "dpkg-deb"]:
        if not shutil.which(tool):
            raise SystemExit(f"缺少命令 {tool}。请参照 docs/windows.md 安装构建依赖。")
    CACHE.mkdir(exist_ok=True, parents=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        files = dict(zip(DEPS, pool.map(lambda key: dependency(key, args.offline), DEPS)))
    dest = ROOT / "dist" / f"MintTV-{VERSION}-windows-x64-Setup.exe"
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="pack-") as temp:
        work = Path(temp)
        app = work / "app"
        app.mkdir()
        print("[MintTV] 正在准备经过校验的 x64 播放组件。", flush=True)
        toolchain(files, work)
        runtime(files, app, work)
        sources(app)
        print("[MintTV] 正在编译 Windows 启动器及 WebView2 组件。", flush=True)
        native(app, work)
        verify(app)
        if args.stage:
            shutil.copytree(app, args.stage)
        print("[MintTV] 正在生成简体中文安装包。", flush=True)
        installer(app, work, files, dest)


if __name__ == "__main__":
    main()
