"""Finder layout and read-back of the compressed HFS+ disk image."""

from __future__ import annotations

from datetime import datetime, timezone
import filecmp
import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from zipfile import ZipFile


def artwork(root, work, output):
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QRect, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter, QPen
    from PySide6.QtSvg import QSvgRenderer

    app = QGuiApplication.instance() or QGuiApplication([])
    tv = QSvgRenderer(str(root / "assets/icons/minttv.svg"))
    logo = QSvgRenderer(str(root / "assets/logo/minttv-logo.svg"))
    if not tv.isValid() or not logo.isValid():
        raise RuntimeError("Cannot render the MintTV icon")
    chunks = io.BytesIO()
    for tag, side in ((b"icp4", 16), (b"icp5", 32), (b"icp6", 64), (b"ic07", 128),
                      (b"ic08", 256), (b"ic09", 512), (b"ic10", 1024),
                      (b"ic11", 32), (b"ic12", 64), (b"ic13", 256), (b"ic14", 512)):
        icon = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
        icon.fill(Qt.GlobalColor.transparent)
        with QPainter(icon) as painter:
            tv.render(painter)
        data = QByteArray()
        stream = QBuffer(data)
        stream.open(QIODevice.OpenModeFlag.WriteOnly)
        if not icon.save(stream, "PNG"):
            raise RuntimeError("Cannot encode MintTV.icns")
        chunks.write(struct.pack(">4sI", tag, data.size() + 8))
        chunks.write(bytes(data))
    output.write_bytes(struct.pack(">4sI", b"icns", 8 + chunks.tell()) + chunks.getvalue())

    # Finder supplies the two draggable icons and automatically localizes the folder name.
    canvas = QImage(1280, 800, QImage.Format.Format_RGB32)
    with QPainter(canvas) as painter:
        painter.scale(2, 2)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QLinearGradient(0, 100, 640, 400)
        gradient.setColorAt(0, QColor("#fff5e9"))
        gradient.setColorAt(.5, QColor("#fffefd"))
        gradient.setColorAt(1, QColor("#dcfaf2"))
        painter.fillRect(QRect(0, 0, 640, 400), gradient)
        painter.fillRect(QRect(0, 0, 640, 106), QColor("#071d31"))
        logo.render(painter, QRectF(184, 14, 272, 79))
        painter.setPen(QPen(QColor("#ff7025"), 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(275, 202, 365, 202)
        painter.drawLine(345, 182, 365, 202)
        painter.drawLine(345, 222, 365, 202)
        painter.setPen(QColor("#142e44"))
        font = QFont("Noto Sans CJK SC")
        font.setPixelSize(19)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.drawText(QRect(0, 314, 640, 35), Qt.AlignmentFlag.AlignCenter,
                         "将 MintTV 拖入右侧的“应用程序”文件夹")
    image = canvas.scaled(640, 400, Qt.AspectRatioMode.IgnoreAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    image.setDotsPerMeterX(2835)
    image.setDotsPerMeterY(2835)
    if not image.save(str(work / ".background.png")):
        raise RuntimeError("Cannot encode the Finder background")
    del app


def finder_layout(work, files, volume_date, file_id):
    # ds_store and mac_alias are pinned, pure Python build dependencies.
    for name in ("mac-alias", "ds_store"):
        with ZipFile(files[name]) as wheel:
            wheel.extractall(work / "layout")
    sys.path.insert(0, str(work / "layout"))
    from ds_store import DSStore
    from mac_alias import ALIAS_FIXED_DISK, ALIAS_KIND_FILE, Alias, TargetInfo, VolumeInfo

    volume = VolumeInfo("MintTV", volume_date, b"H+", ALIAS_FIXED_DISK, 0, bytes(2),
                        posix_path=b"/Volumes/MintTV")
    target = TargetInfo(ALIAS_KIND_FILE, ".background.png", 2, file_id,
                        datetime.now(timezone.utc), bytes(4), bytes(4), folder_name="MintTV",
                        carbon_path=b"MintTV:.background.png", posix_path=b"/.background.png")
    alias = Alias(volume=volume, target=target).to_bytes()
    with DSStore.open(str(work / ".DS_Store"), "w+") as db:
        db["."]["vSrn"] = ("long", 1)
        db["."]["icvl"] = ("type", b"icnv")
        db["."]["bwsp"] = dict(ShowStatusBar=False, ShowToolbar=False, ShowPathbar=False,
                                ShowSidebar=False, ContainerShowSidebar=False, SidebarWidth=0,
                                WindowBounds="{{170, 160}, {640, 400}}")
        db["."]["icvp"] = dict(viewOptionsVersion=1, backgroundType=2, backgroundImageAlias=alias,
                                iconSize=104., textSize=14., gridSpacing=100., arrangeBy="none",
                                gridOffsetX=0., gridOffsetY=0., showIconPreview=True, showItemInfo=False,
                                labelOnBottom=True, scrollPositionX=0., scrollPositionY=0.)
        db["MintTV.app"]["Iloc"] = (155, 202)
        db["Applications"]["Iloc"] = (485, 202)


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def tools(work, files):
    src = work / "libdmg"
    src.mkdir()
    run("tar", "-xzf", files["hfs"], "--strip-components=1", "-C", src)
    common = ["cc", "-O2", "-fcommon", "-D_FILE_OFFSET_BITS=64", "-Iincludes", "common/abstractfile.c"]
    hfs = [p for p in sorted((src / "hfs").glob("*.c")) if p.name != "hfs.c"]
    dmg = [p for p in sorted((src / "dmg").glob("*.c")) if p.name != "win32test.c"]
    with (work / "compile.log").open("wb") as log:
        for name, extra in (("hfsplus", ["hfs/hfs.c"]), ("dmg", dmg)):
            result = subprocess.run([*common, *hfs, *extra, "-lz", "-o", work / name], cwd=src, stderr=log)
            if result.returncode:
                raise RuntimeError((work / "compile.log").read_text(errors="replace")[-2000:])
    run("dpkg-deb", "-x", files["dmg2img"], work / "reader")


def create_image(app, work, files, dest):
    tools(work, files)
    volume = work / "MintTV.hfs"
    files_to_pack = [p for p in app.rglob("*") if p.is_file() and not p.is_symlink()]
    allocated = sum((p.stat().st_size + 4095) // 4096 * 4096 for p in files_to_pack)
    with volume.open("wb") as fp:
        fp.truncate((allocated // 1048576 + 48) * 1048576)
    run("mkfs.hfsplus", "-v", "MintTV", volume, stdout=subprocess.DEVNULL)

    def hfs(*args):
        run(work / "hfsplus", volume, *args, stdout=subprocess.DEVNULL)

    with volume.open("rb") as fp:
        fp.seek(1024 + 16)
        created = struct.unpack(">I", fp.read(4))[0]
        fp.seek(1024 + 64)
        cnid = struct.unpack(">I", fp.read(4))[0]
    hfs("add", work / ".background.png", "/.background.png")
    finder_layout(work, files, datetime.fromtimestamp(created - 2082844800, timezone.utc), cnid)
    hfs("add", work / ".DS_Store", "/.DS_Store")

    # The Linux HFS writer follows symlinks on input. Add each one separately,
    # so framework links remain links and /Applications is never traversed.
    tree = work / "volume"
    tree.mkdir()
    shutil.copytree(app, tree / app.name, copy_function=os.link,
                    ignore=lambda folder, names: [n for n in names if (Path(folder) / n).is_symlink()])
    hfs("addall", tree, "/")
    for link in sorted(p for p in app.rglob("*") if p.is_symlink()):
        hfs("symlink", "/" + str(link.relative_to(work)), os.readlink(link))
    hfs("symlink", "/Applications", "/Applications")
    for path in files_to_pack:
        if path.stat().st_mode & 0o111:
            hfs("chmod", "0755", "/" + str(path.relative_to(work)))
    run("fsck.hfsplus", "-n", "-f", volume)
    run(work / "dmg", "build", volume, dest, stdout=subprocess.DEVNULL)
    with dest.open("rb") as fp:
        fp.seek(-512, 2)
        if fp.read(4) != b"koly":
            raise RuntimeError("Not a UDIF disk image")
    # A separate decoder verifies the actual compressed HFS+ partition.
    recovered = work / "recovered.hfs"
    run(work / "reader/usr/bin/dmg2img", "-s", "-p", "3", dest, recovered)
    if not filecmp.cmp(volume, recovered, shallow=False):
        raise RuntimeError("The recovered disk image differs from the source")
    run("7z", "t", dest, stdout=subprocess.DEVNULL)
    listing = subprocess.check_output(["7z", "l", "-slt", dest], text=True)
    for path, mode in (("Applications", "l"), ("MintTV.app/Contents/MacOS/MintTV", "-rwx")):
        entry = listing.split(f"Path = MintTV/{path}\n", 1)[1].split("\n\n", 1)[0]
        if "Mode = " + mode not in entry:
            raise RuntimeError(f"Unexpected HFS+ permissions for {path}")
    if subprocess.check_output(["7z", "x", "-so", dest, "MintTV/Applications"]) != b"/Applications":
        raise RuntimeError("Incorrect Applications link")
    # The HFS writer and the compressor are separate steps. Verify that the
    # writer preserved every file, including the Python and Qt framework links.
    extracted = work / "readback"
    run("7z", "x", f"-o{extracted}", dest, "MintTV/MintTV.app/*", stdout=subprocess.DEVNULL)
    copied = extracted / "MintTV" / app.name
    for original in app.rglob("*"):
        copy = copied / original.relative_to(app)
        if original.is_symlink():
            valid = copy.is_symlink() and copy.readlink() == original.readlink()
        elif original.is_file():
            valid = (copy.is_file() and not copy.is_symlink()
                     and filecmp.cmp(original, copy, shallow=False))
        else:
            valid = copy.is_dir() and not copy.is_symlink()
        if not valid:
            raise RuntimeError(f"Disk image mismatch for {original.relative_to(app)}")
    print("[MintTV] 磁盘映像回读与文件系统检查通过", flush=True)
