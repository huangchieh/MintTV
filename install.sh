#!/usr/bin/env bash
# MintTV installer for Linux Mint 22.x / Ubuntu 24.04 (x86_64).
# Safe to run repeatedly: personal settings and channel lists are preserved.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$SCRIPT_DIR"

info() { printf '[MintTV] %s\n' "$*"; }
warn() { printf '[MintTV] 警告：%s\n' "$*" >&2; }
die() { printf '[MintTV] 错误：%s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- distro --
DISTRO_ID="unknown"
DISTRO_LIKE="unknown"
DISTRO_NAME="unknown"
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  DISTRO_ID="${ID:-unknown}"
  DISTRO_LIKE="${ID_LIKE:-unknown}"
  DISTRO_NAME="${PRETTY_NAME:-$DISTRO_ID}"
fi
info "系统：$DISTRO_NAME"

case "$DISTRO_ID $DISTRO_LIKE" in
  *linuxmint*|*ubuntu*|*debian*)
    ;;
  *)
    warn "本脚本针对 Linux Mint 22.x / Ubuntu 24.04 编写；当前发行版 ($DISTRO_NAME) 可能需要手动安装依赖。"
    ;;
esac

if [ "$(uname -m)" != "x86_64" ]; then
  warn "目标架构为 x86_64，当前为 $(uname -m)；将继续但可能不兼容。"
fi

# --------------------------------------------------------- system deps ----
needs_mpv=0; needs_libmpv=0; needs_font=0; needs_venv=0
command -v mpv >/dev/null 2>&1 || needs_mpv=1
# Avoid `grepper | grep -q` under `set -o pipefail`: grep -q may close the
# pipe early and make the upstream command fail with SIGPIPE.
if command -v ldconfig >/dev/null 2>&1; then
  ldconfig_output="$(ldconfig -p 2>/dev/null || true)"
  case "$ldconfig_output" in
    *libmpv.so*) ;;
    *) needs_libmpv=1 ;;
  esac
else
  needs_libmpv=1
fi
if command -v fc-list >/dev/null 2>&1; then
  font_output="$(fc-list 2>/dev/null || true)"
  case "$font_output" in
    *"Noto Sans CJK SC"*) ;;
    *) needs_font=1 ;;
  esac
else
  needs_font=1
fi

# Prefer /usr/bin/python3.12 as required by the project.
PYTHON_BIN=""
for candidate in "${MINTTV_PYTHON:-}" /usr/bin/python3.12 python3.12 python3; do
  [ -n "$candidate" ] || continue
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  fi
done
if [ -n "$PYTHON_BIN" ]; then
  PY_VERSION="$("$PYTHON_BIN" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
  info "Python：$PY_VERSION ($PYTHON_BIN)"
  if ! "$PYTHON_BIN" -c 'import ensurepip, venv' >/dev/null 2>&1; then
    needs_venv=1
  fi
fi

missing_pkgs=()
[ "$needs_mpv" -eq 0 ] || missing_pkgs+=(mpv)
[ "$needs_libmpv" -eq 0 ] || missing_pkgs+=(libmpv2)
[ "$needs_font" -eq 0 ] || missing_pkgs+=(fonts-noto-cjk)
if [ "$DISTRO_ID" = "linuxmint" ] && ! command -v firefox >/dev/null 2>&1; then
  missing_pkgs+=(firefox)
fi
if [ "$DISTRO_ID" = "linuxmint" ] && ! /usr/bin/python3 -c \
  'import gi; gi.require_version("Atspi", "2.0")' >/dev/null 2>&1; then
  missing_pkgs+=(python3-gi gir1.2-atspi-2.0)
fi
if [ "$DISTRO_ID" = "linuxmint" ] && { ! command -v pactl >/dev/null 2>&1 || ! command -v parec >/dev/null 2>&1; }; then
  missing_pkgs+=(pulseaudio-utils)
fi
if [ "$DISTRO_ID" = "linuxmint" ] && ! command -v dbus-daemon >/dev/null 2>&1; then
  missing_pkgs+=(dbus-daemon)
fi
if [ "$DISTRO_ID" = "linuxmint" ] && [ ! -f /usr/share/defaults/at-spi2/accessibility.conf ]; then
  missing_pkgs+=(at-spi2-core)
fi
if [ "$DISTRO_ID" = "linuxmint" ] && ! command -v Xvfb >/dev/null 2>&1; then
  missing_pkgs+=(xvfb)
fi
if [ "$DISTRO_ID" = "linuxmint" ] && ! command -v xfwm4 >/dev/null 2>&1; then
  missing_pkgs+=(xfwm4)
fi
if [ -z "$PYTHON_BIN" ]; then
  missing_pkgs+=(python3.12 python3.12-venv)
elif [ "$needs_venv" -eq 1 ]; then
  missing_pkgs+=(python3.12-venv python3-venv)
fi
# Graphics libraries required by mpv/PySide6 on minimal installs.
if [ "$needs_mpv" -eq 1 ] || [ "$needs_libmpv" -eq 1 ]; then
  missing_pkgs+=(libegl1 libgl1)
fi

if [ "${#missing_pkgs[@]}" -gt 0 ]; then
  if [ "${MINTTV_SKIP_SYSTEM:-0}" = "1" ]; then
    warn "已设置 MINTTV_SKIP_SYSTEM=1，跳过系统依赖安装：${missing_pkgs[*]}"
  else
    if ! command -v apt-get >/dev/null 2>&1; then
      die "缺少依赖 (${missing_pkgs[*]}) 且未找到 apt-get；请手动安装 mpv、libmpv、Noto CJK 字体和 Python 3.12 venv。"
    fi
    info "需要安装系统依赖：${missing_pkgs[*]}"
    info "安装系统软件包需要管理员权限（sudo 密码）。也可手动执行："
    info "  sudo apt-get update && sudo apt-get install -y ${missing_pkgs[*]}"
    if [ "${EUID:-$(id -u)}" -eq 0 ]; then
      apt-get update
      apt-get install -y "${missing_pkgs[@]}"
    elif command -v sudo >/dev/null 2>&1; then
      sudo apt-get update
      sudo apt-get install -y "${missing_pkgs[@]}"
    else
      die "当前用户无 sudo 权限，请使用管理员账户执行：sudo apt-get update && sudo apt-get install -y ${missing_pkgs[*]}"
    fi
  fi
else
  info "系统依赖已就绪（mpv / libmpv / Noto Sans CJK SC / Python venv）。"
fi

# Re-detect Python after a possible apt installation.
if [ -z "$PYTHON_BIN" ]; then
  for candidate in /usr/bin/python3.12 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  done
fi
[ -n "$PYTHON_BIN" ] || die "未找到 Python 3.12 或更高版本；请安装 python3.12 后重试。"

# -------------------------------------------------------- project venv ----
VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"

recreate_venv=0
if [ ! -x "$VENV_PY" ]; then
  recreate_venv=1
else
  if ! "$VENV_PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
    warn "现有 .venv 的 Python 版本过旧，将重新创建项目虚拟环境。"
    recreate_venv=1
  fi
fi
if [ "$recreate_venv" -eq 1 ]; then
  [ -d "$VENV_DIR" ] && rm -rf "$VENV_DIR"
  info "创建项目虚拟环境：$VENV_DIR"
  "$PYTHON_BIN" -m venv "$VENV_DIR" || die "创建虚拟环境失败；请确认已安装 python3.12-venv。"
fi

info "安装 Python 依赖到项目 .venv（不会使用全局 pip）。"
"$VENV_PY" -m pip install --disable-pip-version-check --upgrade pip
"$VENV_PY" -m pip install --disable-pip-version-check -r "$SCRIPT_DIR/requirements.txt"

# ------------------------------------------------------- initialize config --
info "初始化用户配置（不会覆盖已有的频道和个人设置）。"
"$VENV_PY" "$SCRIPT_DIR/main.py" --init-config

info "生成桌面启动项。"
"$VENV_PY" "$SCRIPT_DIR/main.py" --generate-desktop
if [ "${1:-}" = "--autostart" ]; then
  "$VENV_PY" "$SCRIPT_DIR/main.py" --enable-autostart
fi

# --------------------------------------------------------- environment ----
info "检查运行环境。"
if ! "$VENV_PY" "$SCRIPT_DIR/main.py" --check-env; then
  warn "环境检查存在失败项，请根据上面的提示处理后再运行。"
  exit 1
fi

chmod +x "$SCRIPT_DIR/run.sh" "$SCRIPT_DIR/install.sh" 2>/dev/null || true

cat <<'EOF'

[MintTV] 安装完成。
启动命令：
  bash run.sh                 # 全屏启动，Esc 返回窗口，再按一次保存并退出
  bash run.sh --import-playlist 频道列表.m3u

可选：登录后自动启动（默认不修改系统自动登录、电源或安全设置）：
  bash run.sh --enable-autostart
（如无需自启动，删除 ~/.config/autostart/minttv.desktop 即可。）
EOF
