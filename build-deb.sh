#!/usr/bin/env bash
# Build from any directory, independent of the active Python environment.
set -euo pipefail
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec /usr/bin/python3 -IB "$script_dir/debian/build.py" "$@"
