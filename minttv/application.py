"""Application entry point and command-line interface."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Sequence

from minttv import APP_ICON, APP_NAME, DISPLAY_NAME, PROJECT_ROOT, __version__
from minttv.channels.manager import ChannelManager, parse_installed_channels
from minttv.channels.official_catalog import (
    DEFAULT_CATALOG_URL, CatalogUpdater, load_official_pages, playback_pages,
)
from minttv.channels.regional_pages import PLAYER_PAGES, REGIONAL_PAGES
from minttv.channels.playlist import (
    PlaylistError,
    PlaylistResult,
    merge_playlist_into_channels,
    parse_playlist_source,
)
from minttv.core.logger import install_excepthook, setup_logger
from minttv.core.settings import ConfigStore, data_dir, state_dir


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="minttv",
        description="MintTV - 面向 Linux Mint、Windows 和 macOS 的全屏网络电视直播播放器",
    )
    parser.add_argument(
        "--version", action="version", version=f"MintTV {__version__}"
    )
    parser.add_argument(
        "--config-dir",
        metavar="DIR",
        help="使用指定的配置目录（Windows 默认保存在用户的 AppData 目录）",
    )
    # Old shortcuts are accepted. Every launch starts in fullscreen.
    parser.add_argument("--windowed", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--verbose", action="store_true", help="输出调试日志到终端")
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="初始化用户配置目录（不覆盖已有设置与频道）",
    )
    parser.add_argument(
        "--import-playlist",
        action="append",
        metavar="FILE_OR_URL",
        help="导入 M3U/M3U8 频道列表，可重复指定；也可单独导入一个 HLS 清单",
    )
    parser.add_argument(
        "--channel",
        type=int,
        metavar="N",
        help="配合 --import-playlist 将单一 HLS 流附加到指定频道号",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="导入多频道列表时替换现有频道列表",
    )
    parser.add_argument(
        "--prefer-imported",
        action="store_true",
        help="优先使用本次导入的源，保留已有源作备用",
    )
    parser.add_argument(
        "--list-channels", action="store_true", help="列出当前配置中的频道"
    )
    parser.add_argument(
        "--generate-desktop",
        action="store_true",
        help="在用户应用菜单生成 MintTV 桌面启动项",
    )
    parser.add_argument(
        "--enable-autostart",
        action="store_true",
        help="为当前用户设置登录 Cinnamon 后启动 MintTV",
    )
    parser.add_argument(
        "--check-env",
        action="store_true",
        help="检查运行环境（安装脚本使用）",
    )
    parser.add_argument(
        "--playback-stats", action="store_true", help="只读查看最近一次观看的换台、缓冲和系统负载统计"
    )
    return parser


def _make_store(args: argparse.Namespace) -> ConfigStore:
    user_config = Path(args.config_dir).expanduser() if args.config_dir else None
    return ConfigStore(user_config_dir=user_config)


def _log_dir(args: argparse.Namespace) -> Path:
    if args.config_dir:
        config = Path(args.config_dir).expanduser()
        return config.parent / (config.name + "-state")
    return state_dir()


def _load_logger(args: argparse.Namespace) -> logging.Logger:
    return setup_logger(_log_dir(args), verbose=bool(args.verbose))


def _cmd_import(args: argparse.Namespace, store: ConfigStore, log: logging.Logger) -> int:
    store.initialize()
    channels, errors = store.load_channels()
    for message in errors:
        log.warning("Channel config warning: %s", message)
    try:
        results = [parse_playlist_source(source) for source in args.import_playlist]
        for result in results:
            if result.kind == "invalid":
                raise PlaylistError(result.error or "无法解析播放列表")
        result = results[0]
        if len(results) > 1:
            if any(item.kind != "channels" or not item.entries for item in results):
                raise PlaylistError("批量导入要求每份清单都包含至少一个频道条目")
            result = PlaylistResult(
                kind="channels",
                entries=[entry for item in results for entry in item.entries],
                warnings=[warning for item in results for warning in item.warnings],
                skipped=sum(item.skipped for item in results),
            )
        if args.channel is not None and result.kind != "single_stream":
            print(
                "错误：--channel 只能用于单一 HLS 清单；多频道列表会按频道名称自动匹配。",
                file=sys.stderr,
            )
            return 2
        if args.replace and result.kind != "channels":
            print("错误：--replace 只能用于多频道 M3U 列表。", file=sys.stderr)
            return 2
        summary = merge_playlist_into_channels(
            channels,
            result,
            source_location=args.import_playlist[0],
            target_channel=args.channel,
            replace=bool(args.replace),
            prefer_imported=args.prefer_imported,
        )
    except PlaylistError as exc:
        print(f"导入失败：{exc}", file=sys.stderr)
        return 1
    if args.replace and store.channels_path.exists():
        from datetime import datetime

        backup = store.channels_path.with_name(
            f"channels.json.bak-{datetime.now():%Y%m%d-%H%M%S-%f}"
        )
        try:
            shutil.copy2(store.channels_path, backup)
            print(f"已备份原频道配置：{backup}")
        except OSError as exc:
            print(f"无法备份旧频道配置，已取消替换：{exc}", file=sys.stderr)
            return 1
    try:
        store.save_channels(summary.channels)
    except OSError as exc:
        print(f"保存频道配置失败：{exc}", file=sys.stderr)
        return 1
    print(summary.describe())
    print(f"共 {len(summary.channels)} 个频道，"
          f"{sum(c.has_playable_source for c in summary.channels)} 个已启用且有源。")
    print(f"频道配置已保存：{store.channels_path}")
    print("重新打开 MintTV 后生效。" if sys.platform in {"win32", "darwin"} else "重新启动 MintTV 后生效：bash run.sh")
    log.info(
        "Playlist import complete: added=%d merged=%d",
        len(summary.added),
        len(summary.merged),
    )
    return 0


def _channel_counts(manager: ChannelManager) -> str:
    channels = manager.channels
    direct = sum(c.has_playable_source for c in channels)
    web = sum(not c.has_playable_source and manager.official_url(c) is not None for c in channels)
    return f"共 {len(channels)} 个频道，{direct} 个已启用且有源（直连），另有 {web} 个官方播放器入口"


def _cmd_list_channels(store: ConfigStore) -> int:
    channels, errors = store.load_channels()
    print(f"配置文件：{store.channels_path}")
    if not channels:
        print("当前没有任何频道。")
        return 0
    _, official_pages, _ = _load_official_catalog(store)
    manager = ChannelManager(channels, official_pages=official_pages)
    print(_channel_counts(manager))
    for channel in channels:
        state = "启用" if channel.enabled else "禁用"
        routes = []
        if channel.sources:
            routes.append(f"{len(channel.sources)} 个直播源")
        if url := manager.official_url(channel):
            page = PLAYER_PAGES.get(channel.number)
            source = ({"yangshipin": "央视频", "chengdu": "看度新闻"}[page.provider]
                      if page and page.url == url else "央视网")
            engine = {"win32": "WebView2", "darwin": "WebKit"}.get(sys.platform, "Firefox/X11")
            routes.append(f"{source}官方直播（{engine}）")
        print(
            f"  {channel.display_label()}  [{channel.category or '未分类'}] "
            f"{state}，{'，'.join(routes) or '无直播源'}"
        )
    for message in errors:
        print(f"  ! {message}")
    return 0


def _desktop_quote(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
    )


def _cmd_generate_desktop(args: argparse.Namespace) -> int:
    if sys.platform == "darwin":
        print("请将 MintTV.app 拖入“应用程序”。如需自动启动，请在系统设置的“登录项”中添加 MintTV。")
        return 0
    if sys.platform == "win32":
        if args.enable_autostart:
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Run"
            exe = PROJECT_ROOT / "MintTV.exe"
            if not exe.is_file():
                print("请先安装 Windows 版 MintTV。", file=sys.stderr)
                return 1
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
                winreg.SetValueEx(handle, "MintTV", 0, winreg.REG_SZ, f'"{exe}"')
            print("已为当前用户启用登录启动。")
        else:
            print("请重新运行 Windows 安装包创建桌面快捷方式。")
        return 0
    env = os.environ
    base = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    applications = Path(base).expanduser() / "applications"
    run_script = PROJECT_ROOT / "run.sh"
    exec_line = f'"{_desktop_quote(str(run_script))}"'
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        f"Name={DISPLAY_NAME}\n"
        "Name[zh_CN]=MintTV 电视\n"
        "Comment=Keyboard-driven live TV player\n"
        "Comment[zh_CN]=全屏网络电视直播播放器\n"
        f"Exec={exec_line}\n"
        f"Path={PROJECT_ROOT}\n"
        f"Icon={APP_ICON}\n"
        "Terminal=false\n"
        f"StartupWMClass={DISPLAY_NAME}\n"
        "StartupNotify=true\n"
        "Categories=AudioVideo;Video;Player;TV;\n"
    )
    if args.enable_autostart:
        config_root = Path(env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")).expanduser()
        target = config_root / "autostart" / "minttv.desktop"
        content += "X-GNOME-Autostart-enabled=true\n"
    else:
        target = applications / "minttv.desktop"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        target.chmod(0o755)
    except OSError as exc:
        print(f"无法写入桌面启动项：{exc}", file=sys.stderr)
        return 1
    print(f"已生成桌面启动项：{target}")
    return 0


def _cmd_check_env(args: argparse.Namespace, store: ConfigStore) -> int:
    failures = 0
    warnings = 0

    def report(status: str, label: str, detail: str = "") -> None:
        nonlocal failures, warnings
        if status == "FAIL":
            failures += 1
        elif status == "WARN":
            warnings += 1
        mark = {"PASS": "通过", "WARN": "警告", "FAIL": "失败"}[status]
        print(f"[{mark}] {label}" + (f"：{detail}" if detail else ""))

    py_ok = sys.version_info >= (3, 12)
    report(
        "PASS" if py_ok else "FAIL",
        "Python",
        f"{sys.version.split()[0]} ({sys.executable})"
        + ("" if py_ok else "，需要 3.12 或更高版本"),
    )
    try:
        import PySide6
        if sys.platform == "win32":
            # Import the compiled modules as well as PySide's package metadata.
            from PySide6 import QtCore, QtGui, QtWidgets  # noqa: F401

        report("PASS", "PySide6", PySide6.__version__)
    except Exception as exc:
        report("FAIL", "PySide6", str(exc))
    if sys.platform == "darwin":
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QVideoSink  # noqa: F401
            from WebKit import WKWebView  # noqa: F401
            import psutil
            report("PASS", "Qt Multimedia、WebKit、系统负载检测", psutil.__version__)
        except Exception as exc:
            report("FAIL", "Mac 播放组件", str(exc))
    else:
        try:
            import mpv

            report("PASS", "python-mpv", getattr(mpv, "MPV_VERSION", "已安装"))
        except Exception as exc:
            report("FAIL", "python-mpv/libmpv", str(exc))
    if sys.platform == "win32":
        try:
            import ctypes
            from minttv.player.webview2 import webview_version

            ctypes.WinDLL(str(PROJECT_ROOT / "MintTVWeb.dll"))
            version = webview_version()
        except (ImportError, OSError, AttributeError) as exc:
            report("FAIL", "官网播放器组件", str(exc))
        else:
            report("PASS", "官网播放器组件", "MintTVWeb.dll")
            report("PASS" if version else "WARN", "Microsoft Edge WebView2",
                   version or "请安装 WebView2 运行时以播放央视和四川等官网频道")
    elif sys.platform != "darwin":
        mpv_bin = shutil.which("mpv")
        if mpv_bin:
            try:
                first = subprocess.run(
                    [mpv_bin, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                ).stdout.splitlines()[0]
            except Exception:
                first = mpv_bin
            report("PASS", "mpv", first)
        else:
            report("FAIL", "mpv", "未找到 mpv 可执行文件")
        fc_list = shutil.which("fc-list")
        font_found = False
        if fc_list:
            try:
                output = subprocess.run(
                    [fc_list, ":", "family"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                ).stdout
                font_found = "Noto Sans CJK SC" in output
            except Exception:
                font_found = False
        if font_found:
            report("PASS", "中文字体", "已安装 Noto Sans CJK SC")
        else:
            report("FAIL", "中文字体", "未找到 Noto Sans CJK SC（fonts-noto-cjk）")

        session_type = os.environ.get("XDG_SESSION_TYPE", "unknown")
        display = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or "无"
        report(
            "PASS" if display != "无" else "WARN",
            "图形会话",
            f"类型 {session_type}，显示 {display}",
        )
        firefox = shutil.which("firefox")
        browser_ready = firefox and session_type == "x11" and find_spec("Xlib") is not None
        report("PASS" if browser_ready else "WARN", "电视台官方播放器",
               firefox if browser_ready else "需要 Firefox、python-xlib 和 Cinnamon X11 会话")
        pulse_tools = shutil.which("pactl") and shutil.which("parec")
        report("PASS" if pulse_tools else "WARN", "官方播放器音量与起播检测",
               "已找到 pactl 和 parec" if pulse_tools else "请安装 pulseaudio-utils")
        standby = (browser_ready and pulse_tools and shutil.which("Xvfb") and shutil.which("xfwm4")
                   and shutil.which("dbus-daemon")
                   and Path("/usr/share/defaults/at-spi2/accessibility.conf").is_file())
        report("PASS" if standby else "WARN", "官方播放器后台预加载",
               "已找到 Xvfb、xfwm4、D-Bus 和 AT-SPI 配置" if standby else "请运行安装脚本检查预加载依赖")
    print(f"[信息] 配置目录：{store.user_dir}")
    print(f"[信息] 状态/日志目录：{store.state_dir}")
    for name in ("settings.json", "channels.json", "keybindings.json"):
        path = store.user_dir / name
        print(f"[信息] {name}：{'已存在' if path.exists() else '尚未初始化'}")
    if store.channels_path.exists():
        try:
            # Read-only check: do not back up or repair files during --check-env.
            raw = json.loads(store.channels_path.read_text(encoding="utf-8"))
            channels, parse_errors = parse_installed_channels(raw, store.package_dir / "channels.json", store.logger)
            _, official_pages, _ = _load_official_catalog(store)
            manager = ChannelManager(channels, official_pages=official_pages)
            print("[信息] " + _channel_counts(manager))
            if parse_errors:
                print(f"[警告] 有 {len(parse_errors)} 条频道配置问题，启动时会跳过无效条目")
        except Exception as exc:
            print(f"[信息] 读取频道失败：{exc}")
    print(
        "[信息] 环境检查完成："
        f"{'无失败项' if failures == 0 else f'{failures} 项失败'}"
        + (f"，{warnings} 项警告" if warnings else "")
    )
    return 0 if failures == 0 else 1


def _configure_playback_network(env):
    """Bypass proxies for bundled media hosts in this process only."""
    if env.get("MINTTV_USE_SYSTEM_PROXY") == "1":
        return
    from minttv.channels.bundled_streams import REGIONAL_HOSTS
    domains = ("mgtv.com", "zzxwcm.cn", "cctv.com", "cctvpic.com", "yangshipin.cn",
               "cditv.cn", "127.0.0.1", "localhost", *REGIONAL_HOSTS)
    exclusions = (env.get("no_proxy") or env.get("NO_PROXY") or "").split(",")
    value = ",".join(dict.fromkeys(filter(None, [*exclusions, *domains])))
    env["no_proxy"] = env["NO_PROXY"] = value


def _mpv_extra_options() -> dict[str, str]:
    options: dict[str, str] = {}
    if os.environ.get("MINTTV_MPV_VO"):
        options["vo"] = os.environ["MINTTV_MPV_VO"]
    if os.environ.get("MINTTV_MPV_AO"):
        options["ao"] = os.environ["MINTTV_MPV_AO"]
    return options


def _load_official_catalog(store: ConfigStore):
    bundled = load_official_pages(store.package_dir / "official_channels.json")
    bundled.update({n: page.url for n, page in REGIONAL_PAGES.items()})
    feed_url = os.environ.get("MINTTV_OFFICIAL_CATALOG_URL")
    if not feed_url:
        try:
            feed_url = (store.user_dir / "official-catalog-url").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            pass
    try:
        updater = CatalogUpdater(feed_url or DEFAULT_CATALOG_URL, store.state_dir)
    except ValueError:
        logging.getLogger("minttv").warning("Official catalog feed requires a valid HTTPS URL")
        return bundled, playback_pages(bundled, {}), None
    return bundled, playback_pages(bundled, updater.cached_pages()), updater


def _run_gui(args: argparse.Namespace, store: ConfigStore, log: logging.Logger) -> int:
    # Import Qt lazily so CLI commands work without a display.
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from minttv.controller import AppController
    from minttv.ui.main_window import MainWindow
    from minttv.channels.bundled_streams import BundledStreams, matches, with_backups
    from minttv.ui.theme import resolve_font_family

    store.initialize()
    settings = store.load_settings()
    keybindings = store.load_keybindings()
    channels, channel_errors = store.load_channels()
    for message in channel_errors:
        log.warning("Channel config warning: %s", message)

    _configure_playback_network(os.environ)
    app = QApplication([sys.argv[0]])
    app.setApplicationName(DISPLAY_NAME)
    app.setApplicationDisplayName(DISPLAY_NAME)
    app.setDesktopFileName(APP_NAME)
    app.setWindowIcon(QIcon(str(APP_ICON)))
    app.setOrganizationName(DISPLAY_NAME)
    app.setFont(QFont(resolve_font_family(), 10))

    window = MainWindow(settings, keybindings, log)
    window.show_initial()
    app.processEvents()
    if not window.isVisible():
        return 0  # Closed from the startup screen before the player was created.

    try:
        from minttv.player.rolling_player import RollingPlayer

        def create_player(wid):
            if sys.platform == "darwin":
                from minttv.player.mac_media import MacMediaPlayer

                return MacMediaPlayer()
            from minttv.player.mpv_player import MPVPlayer

            return MPVPlayer(
                wid, hardware_decoding=settings.hardware_decoding,
                logger=logging.getLogger("minttv.player"),
                extra_options={**_mpv_extra_options(), "mute": True},
            )

        player = RollingPlayer(
            window.video_container, create_player, settings.hardware_decoding, settings.load_timeout_ms
        )
    except Exception as exc:
        log.exception("Failed to initialize player")
        QMessageBox.critical(
            window,
            DISPLAY_NAME,
            f"无法初始化播放器：{exc}\n\n" + (
                "请重新安装 Windows 版 MintTV。" if sys.platform == "win32"
                else "请从磁盘映像重新复制 MintTV.app。" if sys.platform == "darwin"
                else "请使用 bash install.sh 安装 libmpv 与依赖。"
            ),
        )
        return 1

    browser = None
    if sys.platform == "win32":
        try:
            from minttv.player.webview2 import WindowsBrowser

            browser = WindowsBrowser(window.video_container, store.state_dir)
        except (OSError, ImportError, RuntimeError, AttributeError) as exc:
            log.warning("Windows official video player unavailable: %s", exc)
    elif sys.platform == "darwin":
        try:
            from minttv.player.mac_webkit import MacBrowser

            browser = MacBrowser(window.video_container)
        except Exception as exc:  # PyObjC can raise native framework exceptions here.
            log.warning("WebKit official video player unavailable: %s", exc)
            window.overlay.show_playback_notice("官网播放器未能启动，请重新安装 MintTV", 8000)
    elif app.platformName() == "xcb":
        try:
            from minttv.player.official_browser import OfficialBrowser
            from minttv.player.preloaded_browser import PreloadedBrowser

            fallback = OfficialBrowser.create(keybindings, host=window.video_container)
            browser = PreloadedBrowser.wrap(fallback, window.video_container, keybindings)
        except (ImportError, OSError):
            log.warning("Firefox kiosk integration is unavailable; run install.sh to check dependencies")
    bundled_pages, official_pages, updater = _load_official_catalog(store) if browser else ({}, {}, None)
    streams = BundledStreams(store.state_dir) if any(
        c.enabled and matches(c.number, url) for c in channels for url in c.sources
    ) else None
    manager = ChannelManager(
        with_backups(channels, streams.cached()) if streams else channels,
        logger=logging.getLogger("minttv.channels"), official_pages=official_pages
    )
    controller = AppController(
        manager,
        store,
        settings,
        player,
        browser=browser,
        background_saves=True,
        logger=logging.getLogger("minttv.controller"),
    )
    window.attach_controller(controller)
    if browser:
        window.attach_official_browser(browser)
        browser.closed.connect(lambda _: window.restore_focus_after_browser())
        browser.failed.connect(lambda _: window.restore_focus_after_browser())
        browser.programme_unavailable.connect(lambda _: window.restore_focus_after_browser())
    if updater or streams:
        from threading import Thread

        class CatalogEvents(QObject):
            updated = Signal(object)
            media = Signal(object)

        events = CatalogEvents(app)
        events.updated.connect(controller.update_official_pages)
        events.media.connect(controller.update_bundled_streams)

        def refresh_catalog():
            try:
                pages = updater.refresh() if updater else {}
                if pages:
                    events.updated.emit(playback_pages(bundled_pages, pages))
                    log.info("Official channel directory available: %d links", len(pages))
            except (OSError, ValueError):
                log.warning("Official catalog unavailable; leaving the existing channel links in place")
            except RuntimeError:
                # Application closed before the network request finished.
                return
            if streams:
                try:
                    events.media.emit(streams.refresh())
                except (OSError, ValueError):
                    log.warning("Could not refresh bundled HLS routes, retaining cached sources")
                except RuntimeError:
                    return

        refresh_worker = None

        def start_catalog_refresh():
            nonlocal refresh_worker
            if refresh_worker is None or not refresh_worker.is_alive():
                refresh_worker = Thread(target=refresh_catalog, daemon=True)
                refresh_worker.start()

        refresh_timer = QTimer(app, interval=60 * 60 * 1000)
        refresh_timer.timeout.connect(start_catalog_refresh)
        refresh_timer.start()
        start_catalog_refresh()
    app.aboutToQuit.connect(controller.shutdown)
    controller.start()
    if sys.platform == "win32" and browser is None and any(c.enabled and c.official_page for c in channels):
        window.overlay.show_playback_notice("观看官网频道请重新运行安装包补装 WebView2", 8000)
    log.info("MintTV %s started (session=%s)", __version__, os.environ.get("XDG_SESSION_TYPE", "unknown"))

    def _handle_signal(signum, frame):  # type: ignore[no-untyped-def]
        log.info("Received signal %s; shutting down", signum)
        window.close()

    import signal

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass
    # Periodic wakeup lets Python deliver SIGINT/SIGTERM to the Qt loop.
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(250)

    return int(app.exec())


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    store = _make_store(args)

    if args.playback_stats:
        from minttv.core.playback_stats import playback_report

        try:
            print(playback_report(_log_dir(args)))
        except OSError:
            print("无法读取本机播放统计，请检查日志目录权限。", file=sys.stderr)
            return 1
        return 0

    if args.check_env:
        return _cmd_check_env(args, store)

    if args.init_config:
        result = store.initialize()
        for path in result.paths:
            print(f"已创建：{path}")
        for message in result.warnings:
            print(message, file=sys.stderr)
        print(f"配置目录：{store.user_dir}")
        print(f"状态/日志目录：{store.state_dir}")
        return 0 if not result.warnings else 1

    if args.generate_desktop or args.enable_autostart:
        return _cmd_generate_desktop(args)

    if args.list_channels:
        return _cmd_list_channels(store)

    if args.import_playlist:
        log = _load_logger(args)
        return _cmd_import(args, store, log)

    if args.channel is not None:
        print("错误：--channel 需要与 --import-playlist 一起使用。", file=sys.stderr)
        return 2
    if args.replace:
        print("错误：--replace 需要与 --import-playlist 一起使用。", file=sys.stderr)
        return 2
    if args.prefer_imported:
        print("错误：--prefer-imported 需要与 --import-playlist 一起使用。", file=sys.stderr)
        return 2

    store.ensure_dirs()
    log = _load_logger(args)
    install_excepthook(log)
    log.info("MintTV %s starting; config=%s", __version__, store.user_dir)
    return _run_gui(args, store, log)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
