#!/usr/bin/env bash
# Launch MintTV from any working directory, including paths with spaces.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
VENV_PY="$SCRIPT_DIR/.venv/bin/python"

if [ ! -x "$VENV_PY" ]; then
  printf '[MintTV] 未找到项目虚拟环境：%s\n' "$VENV_PY" >&2
  printf '[MintTV] 请先在项目目录运行：bash "%s/install.sh"\n' "$SCRIPT_DIR" >&2
  exit 1
fi

export PATH="$SCRIPT_DIR/.venv/bin:$PATH"
exec "$VENV_PY" "$SCRIPT_DIR/main.py" "$@"
