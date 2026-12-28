"""Rootless MintTV package builder for Linux Mint 22.x on amd64."""

import argparse
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib


DEBIAN = Path(__file__).resolve().parent
ROOT = DEBIAN.parent
REQUIREMENTS = DEBIAN / "requirements.txt"
CONFIG = ("settings.json", "channels.json", "keybindings.json", "official_channels.json")

# Include only the Qt modules used by the player and the corresponding Linux
# platform plugins. In particular, Firefox playback does not use QtWebEngine.
RUNTIME = (
    "mpv.py",
    "shiboken6/__init__.py", "shiboken6/_config.py", "shiboken6/_git_shiboken_module_version.py",
    "shiboken6/Shiboken.abi3.so", "shiboken6/libshiboken6.abi3.so.*",
    "PySide6/__init__.py", "PySide6/_config.py", "PySide6/_git_pyside_version.py",
    "PySide6/support/*.py", "PySide6/libpyside6.abi3.so.*",
    *(f"PySide6/Qt{module}.abi3.so" for module in ("Core", "Gui", "Widgets")),
    *(f"PySide6/Qt/lib/libQt6{module}.so.6" for module in
      ("Core", "Gui", "Widgets", "DBus", "XcbQpa", "Svg")),
    *(f"PySide6/Qt/lib/libicu{module}.so.*" for module in ("data", "i18n", "uc")),
    *(f"PySide6/Qt/plugins/{plugin}.so" for plugin in (
        "platforms/libqxcb", "platforms/libqoffscreen",
        "xcbglintegrations/libqxcb-egl-integration", "xcbglintegrations/libqxcb-glx-integration",
        "platforminputcontexts/libcomposeplatforminputcontextplugin",
        "platforminputcontexts/libibusplatforminputcontextplugin",
        "iconengines/libqsvgicon", "imageformats/libqsvg", "imageformats/libqjpeg",
    )),
)


def copy(source, target, mode=0o644):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(mode)


def runtime_files(site, metadata):
    if not all((site / name / "METADATA").is_file() for name in metadata):
        return []
    files = []
    for pattern in RUNTIME:
        matches = sorted(site.glob(pattern))
        if not matches or any(not path.is_file() or path.is_symlink() for path in matches):
            return []
        files.extend(matches)
    return files


def bundle_runtime(work, app, docs):
    metadata = []
    for line in REQUIREMENTS.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, version = line.split()[0].split("==")
        metadata.append(f"{name.lower().replace('-', '_')}-{version}.dist-info")

    site = ROOT / ".venv/lib/python3.12/site-packages"
    files = runtime_files(site, metadata)
    if files:
        print("[MintTV] 复用项目中版本匹配的 Python 运行库。", flush=True)
    else:
        print("[MintTV] 在临时目录准备固定版本的运行库，首次构建可能需要联网。", flush=True)
        site = work / "runtime"
        python = Path(sys.executable) if find_spec("pip") else ROOT / ".venv/bin/python"
        if not python.is_file():
            raise RuntimeError("缺少 pip，请安装 python3-pip 后重新运行打包脚本。")
        subprocess.run([
            python, "-IBm", "pip", "install", "--disable-pip-version-check", "--no-input",
            "--no-compile", "--only-binary=:all:", "--require-hashes", "--no-deps",
            "--ignore-installed", "--target", site, "-r", REQUIREMENTS,
        ], check=True)
        files = runtime_files(site, metadata)
        if not files:
            raise RuntimeError("运行库不完整，请检查 debian/requirements.txt 和打包清单。")

    for path in files:
        copy(path, app / path.relative_to(site))
    for name in metadata:
        info = site / name
        for path in [info / "METADATA", *(info / "licenses").glob("*")]:
            copy(path, docs / name / path.name)


def stage(work, version):
    root = work / "package"
    app = root / "usr/lib/minttv"
    docs = root / "usr/share/doc/minttv"
    # Snapshot the sources before staging, even if the destination is inside the tree.
    sources = sorted(p for p in (ROOT / "minttv").rglob("*.py")
                     if p.name not in {"webview2.py", "qt_video.py", "windows_cursor.py"})
    bundle_runtime(work, app, docs)
    copy(ROOT / "main.py", app / "main.py")
    for source in sources:
        if not source.is_symlink() and "__pycache__" not in source.relative_to(ROOT).parts:
            copy(source, app / source.relative_to(ROOT))
    for name in CONFIG:
        source = ROOT / "config" / name
        json.loads(source.read_text())
        copy(source, app / "config" / name)
    for name in ("icons/minttv.svg", "logo/minttv-logo.svg"):
        copy(ROOT / "assets" / name, app / "assets" / name)
    copy(ROOT / "assets/icons/minttv.svg", root / "usr/share/icons/hicolor/scalable/apps/minttv.svg")
    copy(DEBIAN / "minttv.desktop", root / "usr/share/applications/minttv.desktop")
    copy(DEBIAN / "launcher.sh", app / "run.sh", 0o755)
    (root / "usr/bin").mkdir()
    (root / "usr/bin/minttv").symlink_to("../lib/minttv/run.sh")
    copy(ROOT / "LICENSE", docs / "copyright")
    copy(ROOT / "NOTICE", docs / "NOTICE")
    copy(DEBIAN / "README.zh_CN", docs / "README.zh_CN")
    size = subprocess.check_output(["du", "-sk", root / "usr"], text=True).split()[0]
    (root / "DEBIAN").mkdir()
    control = (DEBIAN / "control.in").read_text().format(version=version, size=size)
    (root / "DEBIAN/control").write_text(control)
    return root


def build(output):
    if sys.version_info < (3, 12):
        raise RuntimeError("打包需要 Python 3.12 或更高版本。")
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    if arch != "amd64":
        raise RuntimeError(f"当前打包清单只支持 amd64，本机为 {arch}。")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    subprocess.run(["dpkg", "--validate-version", version], check=True)
    output.mkdir(parents=True, exist_ok=True)
    package = output / f"minttv_{version}_{arch}.deb"
    # The final rename is atomic even when the output directory is on another disk.
    with TemporaryDirectory(dir=output, prefix=".minttv-") as temporary:
        work = Path(temporary)
        root = stage(work, version)
        launcher = root / "usr/bin/minttv"
        actual = subprocess.check_output([launcher, "--version"], cwd=work, text=True).strip()
        if actual != f"MintTV {version}":
            raise RuntimeError(f"程序版本 {actual} 与 pyproject.toml 的 {version} 不一致。")
        if shutil.which("desktop-file-validate"):
            subprocess.run(["desktop-file-validate", root / "usr/share/applications/minttv.desktop"],
                           check=True)
        print(f"[MintTV] 正在生成 {package.name} …", flush=True)
        deb = work / package.name
        subprocess.run(["dpkg-deb", "--root-owner-group", "--threads-max=2", "-Zxz", "-z4",
                        "--build", root, deb], check=True)
        subprocess.run(["dpkg-deb", "--info", deb], check=True, stdout=subprocess.DEVNULL)
        checksum = work / (package.name + ".sha256")
        with deb.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        checksum.write_text(f"{digest}  {package.name}\n", encoding="ascii")
        deb.replace(package)
        checksum.replace(output / checksum.name)
    print(f"[MintTV] 打包成功  {package}  ({package.stat().st_size / 2**20:.1f} MiB)")
    # APT otherwise skips a local rebuild when the version hasn't changed.
    installed = subprocess.run(
        ["dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", "minttv"],
        capture_output=True, text=True,
    )
    reinstall = "--reinstall " if installed.stdout.strip() == f"installed {version}" else ""
    print(f"安装命令  sudo apt install {reinstall}{shlex.quote(str(package))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="build-deb.sh",
                                     description="构建 MintTV 的 Linux Mint 22.x amd64 安装包")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist",
                        help="输出目录，默认为项目下的 dist 目录")
    args = parser.parse_args()
    os.umask(0o022)
    try:
        build(args.output_dir.resolve())
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"[MintTV] 打包失败  {error}")
