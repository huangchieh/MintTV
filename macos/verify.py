"""Inspect the arm64 app, dependencies, CodeDirectory hashes and packaged resources."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import struct
from zipfile import ZipFile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_signature(binary, data, start, contents=None):
    # Ad-hoc signatures have no certificate chain. Validate every page and the
    # resource seals without misreporting this as Developer ID verification.
    magic, length, count = struct.unpack_from(">3I", data, start)
    require(magic == 0xFADE0CC0 and start + length <= len(data), f"Invalid signature: {binary}")
    entries = dict(struct.iter_unpack(">II", data[start + 12:start + 12 + 8 * count]))
    addr = start + entries[0]
    magic, length, _, flags, hashes, _, specials, pages, limit, size, kind, _, shift = (
        struct.unpack_from(">9I4B", data, addr))
    require(magic == 0xFADE0C02 and flags & 2 and kind == 2 and size == 32 and limit == start,
            f"Expected ad-hoc SHA-256 signature: {binary}")
    stride = 1 << shift
    require(pages == (limit + stride - 1) // stride and hashes + size * pages <= length,
            f"Bad signed range: {binary}")
    for page in range(pages):
        offset = addr + hashes + page * size
        block = data[page * stride:min(limit, (page + 1) * stride)]
        require(hashlib.sha256(block).digest() == data[offset:offset + size],
                f"Code page mismatch: {binary}, {page}")
    if contents is not None:
        for index, name in ((1, "Info.plist"), (3, "_CodeSignature/CodeResources")):
            offset = addr + hashes - index * size
            require(specials >= index and hashlib.sha256((contents / name).read_bytes()).digest()
                    == data[offset:offset + size], f"Invalid app resource seal: {name}")
    return hashlib.sha256(data[addr:addr + length]).digest()[:20]


def inspect_macho(path, data, contents, version):
    magic, cpu, _, _, count, _, _, _ = struct.unpack_from("<8I", data)
    require(magic == 0xFEEDFACF and cpu == 0x0100000C, f"Not arm64: {path}")
    commands = []
    signature = minimum = None
    pos = 32
    for _ in range(count):
        cmd, size = struct.unpack_from("<II", data, pos)
        cmd &= 0x7FFFFFFF
        if cmd in (0xC, 0x18, 0x1C, 0x1F, 0x23):
            begin = struct.unpack_from("<I", data, pos + 8)[0]
            commands.append((cmd, data[pos + begin:pos + size].split(b"\0")[0].decode()))
        if cmd == 0x1D:
            signature = struct.unpack_from("<I", data, pos + 8)[0]
        if cmd == 0x32:
            platform, minimum = struct.unpack_from("<II", data, pos + 8)
            require(platform == 1, f"Not macOS: {path}")
        if cmd == 0x24:
            minimum = struct.unpack_from("<I", data, pos + 8)[0]
        pos += size
    require(minimum and minimum <= version, f"Wrong deployment target {minimum!r}: {path}")
    require(signature is not None, f"Missing signature: {path}")
    main = path == contents / "MacOS/MintTV"
    cdhash = verify_signature(path, data, signature, contents if main else None)

    def expand(value):
        return Path(value.replace("@loader_path", str(path.parent)).replace(
            "@executable_path", str(contents / "MacOS")))

    rpaths = [expand(v) for cmd, v in commands if cmd == 0x1C] + [contents / "Frameworks"]
    for cmd, dep in commands:
        if cmd == 0x1C or dep.startswith(("/usr/lib/", "/System/Library/")):
            continue
        options = ([d / dep.removeprefix("@rpath/") for d in rpaths]
                   if dep.startswith("@rpath/") else [expand(dep)])
        require(any(p.is_file() and p.resolve().is_relative_to(contents.resolve()) for p in options),
                f"{path.name} cannot resolve {dep}")
    return cdhash


def verify_resources(folder, binary_hashes):
    seals = plistlib.loads((folder / "_CodeSignature/CodeResources").read_bytes())["files2"]
    for path in (folder / "Resources").rglob("*"):
        if path.is_file():
            require("hash2" in seals.get(str(path.relative_to(folder)), {}), f"Unsealed resource: {path}")
    for name, seal in seals.items():
        path = folder / name
        if "hash2" in seal:
            require(hashlib.sha256(path.read_bytes()).digest() == seal["hash2"],
                    f"Resource mismatch: {name}")
        if "cdhash" in seal:
            if path.suffix == ".framework":
                path = (path / path.stem).resolve(strict=True)
            require(binary_hashes.get(path) == seal["cdhash"], f"Nested signature mismatch: {name}")
        if "symlink" in seal:
            require(str(path.readlink()) == seal["symlink"], f"Incorrect link: {name}")


def verify_app(app, version=None, minimum="15.0"):
    c = app.resolve(strict=True) / "Contents"
    info = plistlib.loads((c / "Info.plist").read_bytes())
    require(info["LSMinimumSystemVersion"] == minimum, "Minimum system mismatch")
    require(info["CFBundleExecutable"] == "MintTV", "Incorrect launcher")
    if version:
        require(info["CFBundleShortVersionString"] == version, "Version mismatch")
    require((c / "MacOS/MintTV").stat().st_mode & 0o111, "Launcher is not executable")
    for name in ("Resources/MintTV.icns", "Resources/app/mac_start.py",
                 "Resources/app/minttv/player/webkit_audio.js", "Resources/app/minttv/player/webview2.js",
                 "Frameworks/packages/certifi/cacert.pem", "Frameworks/packages/PySide6/QtMultimedia.abi3.so",
                 "Frameworks/packages/WebKit/__init__.py", "Frameworks/packages/AppKit/__init__.py"):
        require((c / name).is_file(), f"Missing: {name}")
    with ZipFile(c / "Resources/python.zip") as stdlib:
        require(stdlib.testzip() is None and "encodings/__init__.py" in stdlib.namelist(), "Bad Python zip")
    channels = json.loads((c / "Resources/app/config/channels.json").read_bytes())["channels"]
    require(bool(channels), "No channels")
    binary_hashes = {}
    for path in sorted(c.rglob("*")):
        if path.is_symlink():
            require(path.resolve(strict=True).is_relative_to(c.resolve()), f"External symlink: {path}")
            continue
        if path.is_file():
            with path.open("rb") as f:
                header = f.read(4)
                if header == b"\xcf\xfa\xed\xfe":
                    binary_hashes[path] = inspect_macho(path, header + f.read(), c,
                                                        int(minimum.split(".")[0]) << 16)
                else:
                    require(path.suffix not in (".dylib", ".so") and path != c / "MacOS/MintTV"
                            and header not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"),
                            f"Unexpected binary: {path}")
    for seal_file in c.rglob("_CodeSignature/CodeResources"):
        verify_resources(seal_file.parent.parent, binary_hashes)
    print(f"[MintTV] {len(binary_hashes)} 个 arm64 文件已检查依赖、版本与本地签名，{len(channels)} 个频道",
          flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("app", type=Path)
    verify_app(cli.parse_args().app)
