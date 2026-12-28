"""Configure only this process, relative to the running .app, including a mounted DMG."""

import os
from pathlib import Path
import sys


def run():
    contents = Path(__file__).resolve().parents[2]
    packages = contents / "Frameworks/packages"
    plugins = packages / "PySide6/Qt/plugins"
    os.environ["QT_PLUGIN_PATH"] = str(plugins)
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(plugins / "platforms")
    os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
    os.environ.setdefault("SSL_CERT_FILE", str(packages / "certifi/cacert.pem"))
    sys.argv[0] = str(contents / "MacOS/MintTV")
    if len(sys.argv) > 1 and sys.argv[1].startswith("-psn_"):
        del sys.argv[1]
    from minttv.application import main

    raise SystemExit(main())
