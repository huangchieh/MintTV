"""Settings, paths and atomic JSON persistence for MintTV.

All user data lives below the XDG config directory (default
``~/.config/minttv``); logs live below the XDG state directory (default
``~/.local/state/minttv``). On Windows the corresponding roots are
APPDATA and LOCALAPPDATA. Packaged defaults are kept separate from the
user's runtime files so upgrades and repeated installations never clobber
personal channels or preferences.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from minttv import APP_NAME

CATALOG_VERSION = 6
SETTINGS_VERSION = 3
VOLUME_STEP = 1
CHANNEL_INFO_TIMEOUT_MS = 15_000

DEFAULT_SETTINGS: dict[str, Any] = {
    "fullscreen": True,
    "default_channel": 1,
    "last_channel": 1,
    "volume": 50,
    "muted": False,
    "volume_step": VOLUME_STEP,
    "remember_channel": True,
    "remember_volume": True,
    "hardware_decoding": "auto-safe",
    "osd_timeout_ms": 3000,
    "channel_info_timeout_ms": CHANNEL_INFO_TIMEOUT_MS,
    "volume_osd_timeout_ms": 2000,
    "channel_menu_timeout_ms": 10000,
    "numeric_input_timeout_ms": 1500,
    "load_timeout_ms": 10000,
    "reconnect_attempts": 3,
    "retry_delays_ms": [2000, 5000, 10000],
    "language": "zh_CN",
    "settings_version": SETTINGS_VERSION,
}

DEFAULT_KEYBINDINGS: dict[str, str] = {
    "Up": "channel_previous",
    "Down": "channel_next",
    "PageUp": "channel_previous",
    "PageDown": "channel_next",
    "Right": "volume_up",
    "Left": "volume_down",
    "Return": "confirm",
    "Enter": "confirm",
    "Backspace": "last_channel",
    "M": "mute",
    "Space": "pause",
    "I": "show_info",
    "R": "reload",
    "Escape": "escape",
    "Ctrl+Q": "quit",
}

KEYBINDING_ACTIONS = frozenset(
    {
        "channel_next",
        "channel_previous",
        "volume_up",
        "volume_down",
        "confirm",
        "last_channel",
        "mute",
        "pause",
        "show_info",
        "reload",
        "back",
        "escape",
        "quit",
    }
)

HARDWARE_DECODING_MODES = ("auto-safe", "auto", "auto-copy", "safe", "no")
_BOOL_FIELDS = ("muted", "remember_channel", "remember_volume")
_POSITIVE_INT_FIELDS = (
    "default_channel",
    "last_channel",
    "osd_timeout_ms",
    "channel_info_timeout_ms",
    "volume_osd_timeout_ms",
    "channel_menu_timeout_ms",
    "numeric_input_timeout_ms",
    "load_timeout_ms",
)


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    """Keep personal preferences outside the application directory."""
    env = os.environ if env is None else env
    if sys.platform == "win32":
        return Path(env.get("APPDATA") or Path.home() / "AppData/Roaming") / "MintTV"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/MintTV"
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base).expanduser() / APP_NAME


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    """Keep logs, web data and refresh caches local to this computer."""
    env = os.environ if env is None else env
    if sys.platform == "win32":
        return Path(env.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "MintTV"
    if sys.platform == "darwin":
        return Path.home() / "Library/Logs/MintTV"
    base = env.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base).expanduser() / APP_NAME


def data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return ``$XDG_DATA_HOME/minttv`` (default ``~/.local/share/minttv``)."""
    env = os.environ if env is None else env
    base = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base).expanduser() / APP_NAME


def atomic_write_json(path: str | os.PathLike[str], data: Any) -> None:
    """Write JSON atomically: temp file in the same directory, fsync, replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        try:
            dir_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def backup_corrupt_file(
    path: str | os.PathLike[str], logger: logging.Logger | None = None
) -> Path | None:
    """Copy a damaged configuration file aside before restoring defaults."""
    source = Path(path)
    if not source.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    destination = source.with_name(f"{source.name}.corrupt-{stamp}")
    counter = 1
    while destination.exists():
        destination = source.with_name(f"{source.name}.corrupt-{stamp}-{counter}")
        counter += 1
    try:
        shutil.copy2(source, destination)
    except OSError as exc:  # pragma: no cover - very unusual filesystem error
        if logger is not None:
            logger.warning("Could not back up damaged config %s: %s", source, exc)
        return None
    if logger is not None:
        logger.warning("Backed up damaged config %s to %s", source, destination)
    return destination


def read_json_object(
    path: str | os.PathLike[str], logger: logging.Logger | None = None
) -> tuple[dict[str, Any] | None, bool]:
    """Read a JSON object.

    Returns ``(data, ok)``.  ``data`` is ``None`` when the file is missing or
    unreadable.  A corrupted file is backed up by the caller before defaults
    are restored.
    """
    source = Path(path)
    if not source.exists():
        return None, False
    try:
        with source.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        if logger is not None:
            logger.warning("Failed to read JSON %s: %s", source, exc)
        return None, False
    if not isinstance(data, dict):
        if logger is not None:
            logger.warning("JSON root in %s is not an object", source)
        return None, False
    return data, True


@dataclass
class Settings:
    fullscreen: bool = True
    default_channel: int = 1
    last_channel: int = 1
    volume: int = 50
    muted: bool = False
    volume_step: int = VOLUME_STEP
    remember_channel: bool = True
    remember_volume: bool = True
    hardware_decoding: str = "auto-safe"
    osd_timeout_ms: int = 3000
    channel_info_timeout_ms: int = CHANNEL_INFO_TIMEOUT_MS
    volume_osd_timeout_ms: int = 2000
    channel_menu_timeout_ms: int = 10000
    numeric_input_timeout_ms: int = 1500
    load_timeout_ms: int = 10000
    reconnect_attempts: int = 3
    retry_delays_ms: list[int] | None = None
    language: str = "zh_CN"
    settings_version: int = SETTINGS_VERSION

    def __post_init__(self) -> None:
        if self.retry_delays_ms is None:
            self.retry_delays_ms = [2000, 5000, 10000]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["retry_delays_ms"] = list(self.retry_delays_ms or [])
        return data

    @classmethod
    def from_dict(
        cls, raw: Mapping[str, Any] | None, logger: logging.Logger | None = None
    ) -> "Settings":
        """Validate user values, falling back to defaults for bad fields."""
        raw = raw if isinstance(raw, Mapping) else {}
        values = dict(DEFAULT_SETTINGS)

        def warn(field: str, value: Any) -> None:
            if logger is not None:
                logger.warning(
                    "Invalid setting %s=%r; using default %r",
                    field,
                    value,
                    DEFAULT_SETTINGS[field],
                )

        for field in _BOOL_FIELDS:
            if field in raw:
                if isinstance(raw[field], bool):
                    values[field] = raw[field]
                else:
                    warn(field, raw[field])

        for field in _POSITIVE_INT_FIELDS:
            if field in raw:
                value = raw[field]
                if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                    values[field] = value
                else:
                    warn(field, value)

        if "volume" in raw:
            value = raw["volume"]
            if isinstance(value, int) and not isinstance(value, bool):
                values["volume"] = max(0, min(100, value))
            else:
                warn("volume", value)

        if "volume_step" in raw:
            value = raw["volume_step"]
            if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
                values["volume_step"] = min(100, value)
            else:
                warn("volume_step", value)

        if "hardware_decoding" in raw:
            value = raw["hardware_decoding"]
            if isinstance(value, str) and value in HARDWARE_DECODING_MODES:
                values["hardware_decoding"] = value
            else:
                warn("hardware_decoding", value)

        if "reconnect_attempts" in raw:
            value = raw["reconnect_attempts"]
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10:
                values["reconnect_attempts"] = value
            else:
                warn("reconnect_attempts", value)

        if "retry_delays_ms" in raw:
            value = raw["retry_delays_ms"]
            if (
                isinstance(value, list)
                and value
                and all(
                    isinstance(item, int) and not isinstance(item, bool) and item >= 0
                    for item in value
                )
            ):
                values["retry_delays_ms"] = list(value)
            else:
                warn("retry_delays_ms", value)

        if "language" in raw:
            value = raw["language"]
            if isinstance(value, str) and value.strip():
                values["language"] = value.strip()
            else:
                warn("language", value)

        return cls(**values)


def load_settings(
    path: str | os.PathLike[str],
    logger: logging.Logger | None = None,
    *,
    defaults: Mapping[str, Any] | None = None,
) -> Settings:
    """Load settings; back up a damaged file and restore defaults."""
    target = Path(path)
    data, ok = read_json_object(target, logger)
    if not ok:
        if target.exists():
            backup_corrupt_file(target, logger)
            base = dict(DEFAULT_SETTINGS)
            if defaults:
                base.update(defaults)
            settings = Settings.from_dict(base, logger)
            try:
                atomic_write_json(target, settings.to_dict())
            except OSError as exc:  # pragma: no cover
                if logger is not None:
                    logger.error("Could not restore default settings: %s", exc)
            return settings
        # Missing file: return defaults without necessarily writing.
        base = dict(DEFAULT_SETTINGS)
        if defaults:
            base.update(defaults)
        return Settings.from_dict(base, logger)
    merged = dict(DEFAULT_SETTINGS)
    if defaults:
        merged.update(defaults)
    merged.update(data)
    # The first 0.1.1 build persisted 30 s even for an untouched profile.
    # Migrate that default once. After a normal save, an explicit choice of
    # 30 s (or any other custom interval) must survive subsequent launches.
    if "settings_version" not in data and data.get("channel_info_timeout_ms") == 30_000:
        merged["channel_info_timeout_ms"] = CHANNEL_INFO_TIMEOUT_MS
    # The old factory step was written on every save. Migrate it just once.
    if data.get("settings_version") in (None, 1, 2) and data.get("volume_step") == 5:
        merged["volume_step"] = VOLUME_STEP
    return Settings.from_dict(merged, logger)


def load_keybindings(
    path: str | os.PathLike[str],
    logger: logging.Logger | None = None,
    *,
    defaults: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Load keyboard bindings, ignoring unknown actions and backing up damage."""
    target = Path(path)
    base = dict(DEFAULT_KEYBINDINGS)
    if defaults:
        base.update((key, value) for key, value in defaults.items()
                    if value != "fullscreen" and key.strip().lower() not in ("esc", "escape"))
    data, ok = read_json_object(target, logger)
    if not ok:
        if target.exists():
            backup_corrupt_file(target, logger)
            try:
                atomic_write_json(target, base)
            except OSError as exc:  # pragma: no cover
                if logger is not None:
                    logger.error("Could not restore default keybindings: %s", exc)
        return base
    # Update each old factory pair in memory. A remapped pair and all other
    # shortcuts stay untouched, and new profiles can explicitly reverse them.
    if "keybindings_version" not in data:
        for up, down in (("Up", "Down"), ("PageUp", "PageDown")):
            if (data.get(up), data.get(down)) == ("channel_next", "channel_previous"):
                data[up], data[down] = base[up], base[down]
    result = dict(base)
    for key, value in data.items():
        if key == "keybindings_version":
            continue
        if not isinstance(key, str) or not isinstance(value, str):
            if logger is not None:
                logger.warning("Ignoring invalid keybinding entry %r=%r", key, value)
            continue
        # Reserve Esc and retire old fullscreen bindings without rewriting the file.
        if value == "fullscreen" or key.strip().lower() in ("esc", "escape"):
            continue
        if value not in KEYBINDING_ACTIONS:
            if logger is not None:
                logger.warning("Ignoring unknown keybinding action %r", value)
            continue
        result[key] = value
    return result


@dataclass
class LoadResult:
    paths: list[Path]
    warnings: list[str]


class ConfigStore:
    """Separates packaged defaults from per-user runtime configuration."""

    def __init__(
        self,
        user_config_dir: str | os.PathLike[str] | None = None,
        package_config_dir: str | os.PathLike[str] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.logger = logger or logging.getLogger("minttv.config")
        self.user_dir = Path(user_config_dir) if user_config_dir else config_dir()
        if package_config_dir is None:
            package_config_dir = Path(__file__).resolve().parents[2] / "config"
        self.package_dir = Path(package_config_dir)
        self.settings_path = self.user_dir / "settings.json"
        self.channels_path = self.user_dir / "channels.json"
        self.keybindings_path = self.user_dir / "keybindings.json"

    def ensure_dirs(self) -> None:
        self.user_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

    @property
    def state_dir(self) -> Path:
        # Allow overriding state directory through the XDG variable only.  When
        # a custom user config dir is passed (tests), keep state next to it
        # unless XDG_STATE_HOME is explicitly set.
        env = os.environ
        if sys.platform not in {"win32", "darwin"} and env.get("XDG_STATE_HOME"):
            return state_dir(env)
        if self.user_dir != config_dir():
            return self.user_dir.parent / f"{self.user_dir.name}-state"
        return state_dir(env)

    def initialize(self) -> LoadResult:
        """Create user config files from defaults without overwriting them."""
        self.ensure_dirs()
        created: list[Path] = []
        warnings: list[str] = []
        names = ("settings.json", "channels.json", "keybindings.json")
        for name in names:
            destination = self.user_dir / name
            if destination.exists():
                continue
            source = self.package_dir / name
            try:
                if source.exists():
                    shutil.copyfile(source, destination)
                elif name == "settings.json":
                    atomic_write_json(destination, DEFAULT_SETTINGS)
                elif name == "keybindings.json":
                    atomic_write_json(destination, DEFAULT_KEYBINDINGS)
                else:
                    atomic_write_json(destination, {"channels": []})
                created.append(destination)
                self.logger.info("Initialized %s", destination)
            except OSError as exc:
                warnings.append(f"无法初始化 {destination}: {exc}")
                self.logger.error("Could not initialize %s: %s", destination, exc)
        return LoadResult(created, warnings)

    def load_settings(self) -> Settings:
        return load_settings(self.settings_path, self.logger)

    def save_settings(self, settings: Settings) -> None:
        atomic_write_json(self.settings_path, settings.to_dict())

    def save_settings_dict(self, data: Mapping[str, Any]) -> None:
        atomic_write_json(self.settings_path, dict(data))

    def load_keybindings(self) -> dict[str, str]:
        return load_keybindings(self.keybindings_path, self.logger)

    def load_channels(
        self,
    ) -> tuple[list[Any], list[str]]:
        from minttv.channels.manager import load_channels_file

        channels, errors = load_channels_file(
            self.channels_path,
            default_path=self.package_dir / "channels.json",
            logger=self.logger,
        )
        return channels, errors

    def save_channels(self, channels: list[Any]) -> None:
        from minttv.channels.channel import Channel

        payload = {
            "catalog_version": CATALOG_VERSION,
            "channels": [c.to_dict() if isinstance(c, Channel) else c for c in channels]
        }
        atomic_write_json(self.channels_path, payload)
