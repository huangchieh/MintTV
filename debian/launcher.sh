#!/bin/sh
set -eu
app_dir=$(dirname -- "$(readlink -f -- "$0")")
# Use the system interpreter for both MintTV and its private AT-SPI helper.
unset PYTHONHOME PYTHONPATH
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -EsB "$app_dir/main.py" "$@"
