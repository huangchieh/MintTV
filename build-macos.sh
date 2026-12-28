#!/usr/bin/env bash
# Cross-build the Apple silicon disk image on Linux Mint.
set -euo pipefail
cd -- "$(dirname -- "$0")"
python_bin="${MINTTV_BUILD_PYTHON:-.venv/bin/python}"
if [[ ! -x "$python_bin" ]]; then python_bin=python3; fi
exec "$python_bin" -B macos/build.py "$@"
