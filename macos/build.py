"""Build an Apple-silicon MintTV.app and Finder disk image on Linux, without sudo."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile
import tomllib
from zipfile import ZipFile

from disk_image import artwork, create_image
from verify import verify_app

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BUILD = ROOT / "build/macos"
CACHE = BUILD / "cache"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
DEPS = json.loads((HERE / "dependencies.json").read_text())
MINIMUM = "15.0"
FRAMEWORKS = {"Core", "DBus", "Gui", "Network", "Widgets", "Concurrent", "Multimedia", "Svg"}
EXTENSIONS = {"Core", "Gui", "Widgets", "Network", "Multimedia"}
PLUGINS = {
    "platforms/libqcocoa.dylib", "platforms/libqoffscreen.dylib", "styles/libqmacstyle.dylib",
    "imageformats/libqjpeg.dylib", "imageformats/libqsvg.dylib", "iconengines/libqsvgicon.dylib",
    "tls/libqsecuretransportbackend.dylib", "multimedia/libffmpegmediaplugin.dylib",
    "multimedia/libdarwinmediaplugin.dylib",
}
PACKAGES = ("qt", "PySide6-Addons", "shiboken6", "pyobjc-core", "pyobjc-framework-Cocoa",
            "pyobjc-framework-WebKit", "psutil-arm", "certifi")


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(key, offline):
    spec = DEPS[key]
    path = CACHE / spec["name"]
    if path.exists() and digest(path) == spec["sha256"]:
        return path
    if offline:
        raise SystemExit(f"缺少有效缓存 {path.name}")
    print("[MintTV] 下载", path.name, flush=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        target = Path(tmp) / path.name
        run("curl", "-q", "-fsSL", "--proto", "=https", "--retry", "3", "--connect-timeout",
            "25", "--max-time", "1800", "-o", target, spec["url"])
        if digest(target) != spec["sha256"]:
            raise SystemExit(f"校验未通过 {path.name}")
        target.replace(path)
    return path


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def arm64(path):
    with path.open("rb") as stream:
        magic = stream.read(4)
    if magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        temp = path.with_name(path.name + ".thin")
        run("llvm-lipo-16", path, "-thin", "arm64", "-output", temp)
        temp.replace(path)
    path.chmod(0o755)


def python_runtime(pkg, work, contents):
    # Only read the framework payload. Never execute the installer or its scripts.
    payload = work / "payload.cpio.gz"
    with payload.open("wb") as fp:
        run("bsdtar", "-xOf", pkg, "Python_Framework.pkg/Payload", stdout=fp)
    run("bsdtar", "-xf", payload, "-C", work, "Versions/3.14")
    py = work / "Versions/3.14"
    stdlib = py / "lib/python3.14"
    libraries = contents / "Frameworks"
    modules = libraries / "lib-dynload"
    modules.mkdir()
    resources = contents / "Resources"
    shutil.copyfile(stdlib / "LICENSE.txt", resources / "licenses/Python.txt")
    # An uncompressed zip boots without needing zlib while encodings is imported.
    omit = {"test", "tests", "turtledemo", "idlelib", "tkinter", "ensurepip", "site-packages",
            "venv", "__pycache__", "lib2to3", "lib-dynload"}
    with ZipFile(resources / "python.zip", "w") as out:
        for p in sorted(stdlib.rglob("*.py")):
            rel = p.relative_to(stdlib)
            if not omit.intersection(rel.parts):
                out.write(p, rel.as_posix())
    files = {"libpython.dylib": py / "Python"}
    for lib in ("libssl.3.dylib", "libcrypto.3.dylib", "libzstd.1.dylib"):
        files[lib] = py / "lib" / lib
    for name, src in files.items():
        dest = libraries / name
        shutil.copyfile(src, dest)
        arm64(dest)
        run("llvm-install-name-tool-16", "-id", "@rpath/" + name, dest)
    for src in sorted((stdlib / "lib-dynload").glob("*.so")):
        if src.name.startswith(("_tkinter.", "_curses", "_test", "_ctypes_test.", "_xxtestfuzz.",
                                "xxlimited", "xxsubtype")):
            continue
        dest = modules / src.name
        shutil.copyfile(src, dest)
        arm64(dest)
    for binary in (*modules.glob("*.so"), libraries / "libssl.3.dylib"):
        entries = subprocess.check_output(["llvm-otool-16", "-L", binary], text=True)
        changes = []
        for library in re.findall(r"^\s+(/Library/Frameworks/Python[^ ]+)", entries, re.M):
            name = Path(library).name
            if name not in files:
                raise SystemExit(f"未处理的依赖 {binary.name}: {library}")
            # Extension modules are loaded with dlopen. Resolve their sibling
            # libraries directly, independently of the caller's rpath stack.
            relative = os.path.relpath(libraries / name, binary.parent)
            changes.extend(("-change", library, "@loader_path/" + relative))
        if changes:
            run("llvm-install-name-tool-16", *changes, binary)


def qt_file(name):
    if name.startswith("shiboken6/"):
        return name.endswith((".so", ".py", ".dylib"))
    if not name.startswith("PySide6/"):
        return False
    rel = name.removeprefix("PySide6/")
    if rel.endswith(".py") and ("/" not in rel or rel.startswith("support/")):
        return True
    if rel in {f"Qt{ext}.abi3.so" for ext in EXTENSIONS} or rel.startswith("libpyside6.abi3."):
        return True
    if rel.startswith("Qt/plugins/"):
        return rel.removeprefix("Qt/plugins/") in PLUGINS
    if re.fullmatch(r"Qt/lib/lib(?:avcodec|avformat|avutil|swresample|swscale)\.\d+\.dylib", rel):
        return True
    match = re.fullmatch(r"Qt/lib/Qt(\w+)\.framework/Versions/A/(.+)", rel)
    return bool(match and match[1] in FRAMEWORKS and
                (match[2] == "Qt" + match[1] or match[2].startswith("Resources/")))


def wheels(files, contents):
    packages = contents / "Frameworks/packages"
    notices = contents / "Resources/licenses"
    for key in PACKAGES:
        with ZipFile(files[key]) as archive:
            for name in archive.namelist():
                if name.endswith("/") or "__pycache__/" in name:
                    continue
                if ".dist-info/" in name:
                    if "/licenses/" in name or name.endswith(("/METADATA", "/LICENSE", "/LICENSE.txt")):
                        archive.extract(name, notices)
                    continue
                if key in {"qt", "PySide6-Addons", "shiboken6"}:
                    if not qt_file(name):
                        continue
                elif not name.endswith((".so", ".py", ".pem")) or "/tests/" in name:
                    continue
                if name.endswith((".py", ".pem")):
                    # Resource seals apply to Contents/Resources. Keep each
                    # package importable alongside its native extensions.
                    target = Path(archive.extract(name, contents / "Resources/packages"))
                    link = packages / name
                    link.parent.mkdir(parents=True, exist_ok=True)
                    # Both PySide wheels carry the package initializer.
                    if not link.is_symlink():
                        link.symlink_to(os.path.relpath(target, link.parent))
                    elif not link.samefile(target):
                        raise ValueError(f"Conflicting package link: {name}")
                    continue
                path = Path(archive.extract(name, packages))
                if path.suffix in (".so", ".dylib") or path.parent.name == "A":
                    arm64(path)
    lib = packages / "PySide6/Qt/lib"
    for module in FRAMEWORKS:
        name = "Qt" + module
        folder = lib / (name + ".framework")
        (folder / "Versions/Current").symlink_to("A")
        for item in (name, "Resources"):
            (folder / item).symlink_to("Versions/Current/" + item)
    for item in PLUGINS:
        if not (packages / "PySide6/Qt/plugins" / item).is_file():
            raise SystemExit(f"Qt 插件缺失 {item}")


def launcher(contents, work):
    linker = shutil.which("ld64.lld-16") or shutil.which("ld64.lld")
    if not linker:
        root = subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
        linker = Path(root) / "lib/rustlib/x86_64-unknown-linux-gnu/bin/rust-lld"
    args = [linker] if "ld64" in str(linker) else [linker, "-flavor", "darwin"]
    obj = work / "launcher.o"
    run("clang-16", "-target", "arm64-apple-macos" + MINIMUM, "-fstack-protector-strong",
        "-fno-builtin", "-Oz", "-c", HERE / "launcher.c", "-o", obj)
    run(*args, "-arch", "arm64", "-platform_version", "macos", MINIMUM, MINIMUM,
        "-rpath", "@executable_path/../Frameworks", "-o", contents / "MacOS/MintTV",
        obj, HERE / "libSystem.tbd", contents / "Frameworks/libpython.dylib")


def sources(contents):
    resources = contents / "Resources"
    app = resources / "app"
    skip = {"frame_capture.py", "preloaded_browser.py", "browser_audio.py", "cctv_fullscreen.py",
            "official_browser.py", "mpv_player.py", "windows_cursor.py"}
    for p in sorted((ROOT / "minttv").rglob("*")):
        if p.suffix in (".py", ".js") and p.name not in skip:
            write(app / p.relative_to(ROOT), p.read_bytes())
    for p in (ROOT / "config").glob("*.json"):
        write(app / "config" / p.name, p.read_bytes())
    for p in ("assets/icons/minttv.svg", "assets/logo/minttv-logo.svg"):
        write(app / p, (ROOT / p).read_bytes())
    shutil.copyfile(HERE / "mac_start.py", app / "mac_start.py")
    for file in ("dependencies.json", "notices.txt"):
        shutil.copyfile(HERE / file, resources / "licenses" / file)
    shutil.copyfile(ROOT / "LICENSE", resources / "licenses/MintTV.txt")
    shutil.copyfile(ROOT / "NOTICE", resources / "licenses/MintTV-NOTICE.txt")
    for license_name in ("LGPL-2.1", "LGPL-3", "GPL-3", "Apache-2.0"):
        source = Path("/usr/share/common-licenses") / license_name
        shutil.copyfile(source, resources / "licenses" / (license_name + ".txt"))
    info = dict(CFBundleDevelopmentRegion="zh_CN", CFBundleIdentifier="org.minttv.MintTV",
                CFBundleExecutable="MintTV", CFBundleName="MintTV", CFBundleDisplayName="MintTV",
                CFBundleInfoDictionaryVersion="6.0", CFBundlePackageType="APPL", CFBundleVersion=VERSION,
                CFBundleShortVersionString=VERSION, CFBundleIconFile="MintTV.icns",
                LSMinimumSystemVersion=MINIMUM, LSApplicationCategoryType="public.app-category.entertainment",
                NSHighResolutionCapable=True, NSSupportsAutomaticGraphicsSwitching=True,
                NSPrincipalClass="NSApplication", CFBundleSupportedPlatforms=["MacOSX"])
    write(contents / "Info.plist", plistlib.dumps(info))
    write(contents / "PkgInfo", b"APPL????")


def build(work, files, stage):
    app = work / "MintTV.app"
    contents = app / "Contents"
    for folder in ("Resources/licenses", "MacOS", "Frameworks"):
        (contents / folder).mkdir(parents=True)
    print("[MintTV] 提取 arm64 运行库和播放器", flush=True)
    python_runtime(files["python"], work, contents)
    wheels(files, contents)
    sources(contents)
    launcher(contents, work)
    artwork(ROOT, work, contents / "Resources/MintTV.icns")
    signer = work / "rcodesign"
    with signer.open("wb") as fp:
        run("tar", "-xOzf", files["sign"], "--wildcards", "*/rcodesign", stdout=fp)
    signer.chmod(0o755)
    print("[MintTV] 为应用和内置组件添加本地签名", flush=True)
    with (work / "sign.log").open("wb") as log:
        try:
            run(signer, "sign", "--timestamp-url", "none", app, stdout=log, stderr=subprocess.STDOUT)
        except subprocess.CalledProcessError:
            print((work / "sign.log").read_text(errors="replace")[-2000:])
            raise
    verify_app(app, VERSION, MINIMUM)
    if stage:
        shutil.copytree(app, stage, symlinks=True)
    print("[MintTV] 创建并回读 HFS+ 磁盘映像", flush=True)
    dmg = work / f"MintTV-{VERSION}-macOS-arm64.dmg"
    create_image(app, work, files, dmg)
    dest = ROOT / "dist" / dmg.name
    dest.parent.mkdir(exist_ok=True)
    checksum = digest(dmg)
    dmg.replace(dest)
    dest.with_suffix(".dmg.sha256").write_text(f"{checksum}  {dest.name}\n", encoding="ascii")
    print(f"[MintTV] {dest} ({dest.stat().st_size / 1024**2:.1f} MiB)\nSHA-256  {checksum}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="only use verified local downloads")
    parser.add_argument("--stage", type=Path, help="also copy the .app to this new directory")
    args = parser.parse_args()
    app_version = (ROOT / "minttv/__init__.py").read_text(encoding="utf-8")
    if not re.search(r'^__version__ = "' + re.escape(VERSION) + r'"$', app_version, re.M):
        raise SystemExit("pyproject.toml 与 minttv/__init__.py 的版本不一致")
    requirements = ("bsdtar", "curl", "llvm-lipo-16", "llvm-install-name-tool-16", "llvm-otool-16",
                    "clang-16", "cc", "dpkg-deb", "tar", "7z", "mkfs.hfsplus", "fsck.hfsplus")
    missing = [tool for tool in requirements if not shutil.which(tool)]
    if not any(shutil.which(t) for t in ("ld64.lld-16", "ld64.lld", "rustc")):
        missing.append("lld-16")
    if missing:
        raise SystemExit("缺少打包工具，请参阅 docs/macos.md " + ", ".join(missing))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    # Keep HFS+ creation times and the Finder background alias in the same zone.
    os.environ["TZ"] = "UTC"
    CACHE.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        files = dict(zip(DEPS, pool.map(lambda k: download(k, args.offline), DEPS)))
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="pack-") as tmp:
        build(Path(tmp), files, args.stage)


if __name__ == "__main__":
    main()
