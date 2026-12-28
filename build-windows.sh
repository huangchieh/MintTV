#!/usr/bin/env bash
# Cross-build the Windows installer from the same project as the Linux package.
set -euo pipefail
cd -- "$(dirname -- "$0")"
python_bin="${MINTTV_BUILD_PYTHON:-.venv/bin/python}"
if [[ ! -x "$python_bin" ]]; then python_bin=python3; fi
if ! "$python_bin" -c 'import tomllib; from PySide6.QtGui import QIcon' >/dev/null 2>&1; then
    echo '需要 Python 3.11+ 和 PySide6。构建说明见 docs/windows.md。' >&2
    exit 1
fi
exec "$python_bin" -B windows/build.py "$@"
