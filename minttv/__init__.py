# SPDX-License-Identifier: GPL-3.0-only
"""MintTV - a keyboard-driven live TV player for Linux Mint, Windows and macOS."""

from pathlib import Path

__version__ = "0.1.8"
APP_NAME = "minttv"
DISPLAY_NAME = "MintTV"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
APP_ICON = PROJECT_ROOT / "assets/icons/minttv.svg"
APP_LOGO = PROJECT_ROOT / "assets/logo/minttv-logo.svg"
