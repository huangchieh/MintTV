#!/bin/bash
# Run on an Apple silicon Mac. The app is never copied to /Applications.
set -euo pipefail

if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    printf '%s\n' '此检查需要在 Apple 芯片 Mac 的原生终端运行。' >&2
    exit 2
fi
if (( $(sw_vers -productVersion | cut -d. -f1) < 15 )); then
    printf '%s\n' '需要 macOS 15 或更新版本。' >&2
    exit 2
fi
dmg="${1:?传入 MintTV 磁盘映像路径}"
dmg="$(cd -- "$(dirname -- "$dmg")" && pwd)/$(basename -- "$dmg")"
(cd -- "$(dirname -- "$dmg")" && shasum -a 256 -c "$(basename -- "$dmg").sha256")
hdiutil verify "$dmg"
work="$(mktemp -d "${TMPDIR:-/tmp}/minttv.XXXXXXXX")"
mounted=0
cleanup() {
    if [[ "$mounted" == 1 ]]; then
        hdiutil detach "$work/volume" >/dev/null || return 1
    fi
    # Only the directory created by this test, never the mounted image.
    if [[ -n "$work" && -d "$work" && "$work" == */minttv.???????? ]]; then
        rm -rf -- "$work"
    fi
}
trap cleanup EXIT
mkdir "$work/volume"
hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$work/volume" "$dmg"
mounted=1
app="$work/volume/MintTV.app"
bin="$app/Contents/MacOS/MintTV"
test "$(readlink "$work/volume/Applications")" = /Applications
test -x "$bin"
file "$bin" | grep -q arm64
codesign --verify --strict --deep --verbose=2 "$app"
"$bin" --version
"$bin" --config-dir "$work/临时 设置" --init-config
"$bin" --config-dir "$work/临时 设置" --check-env
"$bin" --config-dir "$work/临时 设置" --list-channels > "$work/channels.txt"
grep -F '共 39 个频道' "$work/channels.txt"
grep -F 'CCTV-1 ' "$work/channels.txt" | grep -F 'WebKit'
grep -F '四川卫视' "$work/channels.txt" | grep -F 'WebKit'
grep -F '湖南卫视' "$work/channels.txt"
printf '%s\n' '磁盘映像、应用签名、运行库和频道目录检查完成。此项检查不播放直播。'
