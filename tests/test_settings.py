import json
import logging
from pathlib import Path

import pytest

from minttv.core.logger import (
    redact_tokens,
    safe_text,
    sanitize_url,
    setup_logger,
)
from minttv.core.settings import (
    DEFAULT_KEYBINDINGS,
    DEFAULT_SETTINGS,
    ConfigStore,
    Settings,
    atomic_write_json,
    backup_corrupt_file,
    config_dir,
    load_keybindings,
    load_settings,
    state_dir,
)


def test_default_settings_match_spec():
    assert DEFAULT_SETTINGS == {
        "fullscreen": True,
        "default_channel": 1,
        "last_channel": 1,
        "volume": 50,
        "muted": False,
        "volume_step": 1,
        "remember_channel": True,
        "remember_volume": True,
        "hardware_decoding": "auto-safe",
        "osd_timeout_ms": 3000,
        "channel_info_timeout_ms": 15000,
        "volume_osd_timeout_ms": 2000,
        "channel_menu_timeout_ms": 10000,
        "numeric_input_timeout_ms": 1500,
        "load_timeout_ms": 10000,
        "reconnect_attempts": 3,
        "retry_delays_ms": [2000, 5000, 10000],
        "language": "zh_CN",
        "settings_version": 3,
    }
    settings = Settings()
    assert settings.to_dict() == DEFAULT_SETTINGS


def test_default_keybindings_match_spec():
    assert DEFAULT_KEYBINDINGS == {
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


def test_settings_validation_falls_back_for_bad_fields():
    raw = {
        "fullscreen": "yes",
        "volume": 250,
        "muted": 1,
        "volume_step": 0,
        "hardware_decoding": "magic",
        "retry_delays_ms": [],
        "reconnect_attempts": 99,
        "load_timeout_ms": -5,
        "unknown_field": 123,
        "language": "zh_CN",
    }
    settings = Settings.from_dict(raw)
    assert settings.fullscreen is True
    assert settings.volume == 100  # clamped to valid range
    assert settings.muted is False
    assert settings.volume_step == 1
    assert settings.hardware_decoding == "auto-safe"
    assert settings.retry_delays_ms == [2000, 5000, 10000]
    assert settings.reconnect_attempts == 3
    assert settings.load_timeout_ms == 10000
    assert settings.language == "zh_CN"
    assert not hasattr(settings, "unknown_field")


def test_settings_accepts_valid_overrides():
    settings = Settings.from_dict(
        {
            "fullscreen": False,
            "last_channel": 13,
            "volume": 5,
            "muted": True,
            "volume_step": 10,
            "remember_channel": False,
            "remember_volume": False,
            "hardware_decoding": "no",
            "load_timeout_ms": 4000,
            "retry_delays_ms": [500, 1000],
        }
    )
    assert settings.fullscreen is True
    assert settings.last_channel == 13
    assert settings.volume == 5
    assert settings.muted is True
    assert settings.volume_step == 10
    assert settings.remember_channel is False
    assert settings.remember_volume is False
    assert settings.hardware_decoding == "no"
    assert settings.load_timeout_ms == 4000
    assert settings.retry_delays_ms == [500, 1000]


def test_upgrade_adds_channel_timeout_without_overwriting_existing_preferences(tmp_path):
    store = ConfigStore(tmp_path / "profile")
    previous = dict(DEFAULT_SETTINGS, volume=37, last_channel=33,
                    osd_timeout_ms=5150, volume_osd_timeout_ms=1800)
    previous.pop("channel_info_timeout_ms")
    store.save_settings_dict(previous)
    settings = store.load_settings()
    assert settings.to_dict() == dict(previous, channel_info_timeout_ms=15000)
    assert json.loads(store.settings_path.read_text()) == previous
    settings.channel_info_timeout_ms = 12000
    store.save_settings(settings)
    assert store.load_settings().to_dict() == dict(previous, channel_info_timeout_ms=12000)
    assert Settings.from_dict({"channel_info_timeout_ms": -2}).channel_info_timeout_ms == 15000


@pytest.mark.parametrize("saved,expected", [(30000, 15000), (12000, 12000), (15000, 15000)])
def test_unversioned_preview_timeout_migrates_once_and_keeps_user_choice(tmp_path, saved, expected):
    store = ConfigStore(tmp_path / "profile")
    old = dict(DEFAULT_SETTINGS, volume=41, muted=True, last_channel=13,
               osd_timeout_ms=3200, volume_osd_timeout_ms=1900, channel_info_timeout_ms=saved)
    del old["settings_version"]
    store.save_settings_dict(old)
    settings = store.load_settings()
    assert settings.to_dict() == dict(old, settings_version=3, channel_info_timeout_ms=expected)
    assert json.loads(store.settings_path.read_text()) == old
    settings.channel_info_timeout_ms = 30000
    store.save_settings(settings)
    assert store.load_settings().channel_info_timeout_ms == 30000


def test_load_settings_missing_returns_defaults_without_writing(tmp_path):
    path = tmp_path / "settings.json"
    settings = load_settings(path)
    assert settings.to_dict() == DEFAULT_SETTINGS
    assert not path.exists()


def test_load_settings_corrupt_backs_up_and_restores_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not valid json", encoding="utf-8")
    settings = load_settings(path)
    assert settings.to_dict() == DEFAULT_SETTINGS
    backups = list(tmp_path.glob("settings.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not valid json"
    assert json.loads(path.read_text(encoding="utf-8"))["volume"] == 50


def test_load_settings_non_object_backup(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("[1,2,3]", encoding="utf-8")
    load_settings(path)
    assert list(tmp_path.glob("settings.json.corrupt-*"))
    assert json.loads(path.read_text(encoding="utf-8"))["volume"] == 50


def test_load_settings_partial_merges_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"volume": 70}), encoding="utf-8")
    settings = load_settings(path)
    assert settings.volume == 70
    assert settings.volume_step == 1
    assert settings.load_timeout_ms == 10000


@pytest.mark.parametrize("version,step,expected", [
    (None, 5, 1), (1, 5, 1), (2, 5, 1), (2, 2, 2), (3, 5, 5),
])
def test_volume_step_migrates_once_with_no_other_preference_changes(tmp_path, version, step, expected):
    store = ConfigStore(tmp_path)
    old = dict(DEFAULT_SETTINGS, fullscreen=False, last_channel=33, muted=True, volume=37,
               volume_step=step, channel_info_timeout_ms=18000)
    if version is None:
        old.pop("settings_version")
    else:
        old["settings_version"] = version
    store.save_settings_dict(old)
    settings = store.load_settings()
    assert settings.to_dict() == dict(old, fullscreen=True, settings_version=3, volume_step=expected)
    assert json.loads(store.settings_path.read_text()) == old
    settings.volume_step = 5
    store.save_settings(settings)
    assert store.load_settings().volume_step == 5


def test_factory_directions_migrate_in_memory_without_reassigning_custom_keys(tmp_path):
    store = ConfigStore(tmp_path / "config")
    store.initialize()
    data = json.loads(store.keybindings_path.read_text())
    assert data.pop("keybindings_version") == 2
    assert data == store.load_keybindings() == DEFAULT_KEYBINDINGS
    old = dict(data, Up="channel_next", Down="channel_previous", PageUp="channel_next",
               PageDown="channel_previous", K="show_info")
    store.keybindings_path.write_text(json.dumps(old))
    before = store.keybindings_path.read_bytes()
    assert store.load_keybindings() == dict(DEFAULT_KEYBINDINGS, K="show_info")
    assert store.keybindings_path.read_bytes() == before

    # Only upgrade a complete legacy pair, independently for each pair.
    store.keybindings_path.write_text(json.dumps(dict(old, Down="mute")))
    assert store.load_keybindings() == dict(DEFAULT_KEYBINDINGS, Up="channel_next", Down="mute",
                                            K="show_info")
    store.keybindings_path.write_text(json.dumps(dict(old, keybindings_version=2)))
    assert store.load_keybindings() == old


def test_keybindings_missing_defaults_and_invalid_backup(tmp_path):
    path = tmp_path / "keybindings.json"
    assert load_keybindings(path) == DEFAULT_KEYBINDINGS
    path.write_text("oops", encoding="utf-8")
    bindings = load_keybindings(path)
    assert bindings == DEFAULT_KEYBINDINGS
    assert list(tmp_path.glob("keybindings.json.corrupt-*"))
    assert json.loads(path.read_text(encoding="utf-8")) == DEFAULT_KEYBINDINGS


def test_keybindings_ignore_unknown_actions(tmp_path):
    path = tmp_path / "keybindings.json"
    path.write_text(
        json.dumps({"M": "not_an_action", "F": "fullscreen", "Q": 5, "Escape": "back",
                    "Esc": "mute", "F11": "fullscreen", "K": "back"}),
        encoding="utf-8",
    )
    bindings = load_keybindings(path)
    assert bindings["M"] == "mute"
    assert "F" not in bindings and "F11" not in bindings
    assert "Esc" not in bindings and bindings["Escape"] == "escape"
    assert bindings["K"] == "back"
    assert "Q" not in bindings


def test_atomic_write_json_leaves_valid_file_and_no_temp(tmp_path):
    target = tmp_path / "dir" / "data.json"
    atomic_write_json(target, {"中文": "值", "list": [1, 2]})
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "中文": "值",
        "list": [1, 2],
    }
    assert list(target.parent.glob("*.tmp")) == []
    atomic_write_json(target, {"v": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 2}


def test_backup_corrupt_file_unique_names(tmp_path):
    source = tmp_path / "x.json"
    source.write_text("bad", encoding="utf-8")
    first = backup_corrupt_file(source)
    assert first is not None and first.exists()
    # A second backup in the same second gets a distinct suffix.
    second = backup_corrupt_file(source, logging.getLogger("test"))
    assert second is not None and second != first and second.exists()


def test_xdg_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert config_dir() == tmp_path / "cfg" / "minttv"
    assert state_dir() == tmp_path / "state" / "minttv"
    # Without env vars the defaults live under ~/.config and ~/.local/state.
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.delenv("XDG_STATE_HOME")
    assert config_dir() == tmp_path / "home" / ".config" / "minttv"
    assert state_dir() == tmp_path / "home" / ".local" / "state" / "minttv"


def test_config_store_initialize_preserves_existing_files(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    (package / "settings.json").write_text(
        json.dumps(DEFAULT_SETTINGS), encoding="utf-8"
    )
    (package / "keybindings.json").write_text(
        json.dumps(DEFAULT_KEYBINDINGS), encoding="utf-8"
    )
    (package / "channels.json").write_text(
        json.dumps({"channels": []}), encoding="utf-8"
    )
    store = ConfigStore(tmp_path / "user", package)
    result = store.initialize()
    assert {p.name for p in result.paths} == {
        "settings.json",
        "channels.json",
        "keybindings.json",
    }
    # User changes must survive repeated initialize().
    custom = Settings(volume=73)
    store.save_settings(custom)
    store.channels_path.write_text(
        json.dumps({"channels": [{"number": 9, "name": "我的频道", "sources": []}]}),
        encoding="utf-8",
    )
    second = store.initialize()
    assert second.paths == []
    assert store.load_settings().volume == 73
    channels, _ = store.load_channels()
    assert [c.number for c in channels] == [9]


def test_config_store_package_defaults_present():
    root = Path(__file__).resolve().parents[1] / "config"
    for name in ("settings.json", "channels.json", "keybindings.json"):
        data = json.loads((root / name).read_text(encoding="utf-8"))
        assert isinstance(data, dict)


def test_sanitize_url_and_tokens():
    url = "https://user:secret@example.com:8443/live/stream.m3u8?token=abc123&auth_key=xyz&channel=1"
    safe = sanitize_url(url)
    assert safe == "https://example.com:8443"
    assert "secret" not in safe and "abc123" not in safe and "xyz" not in safe
    long_url = "https://example.com/PRIVATE-PATH/" + "a" * 200 + "?token=t"
    safe_long = sanitize_url(long_url)
    assert "token" not in safe_long and len(safe_long) < 130
    assert "PRIVATE-PATH" not in safe_long
    redacted = redact_tokens(
        "GET https://x.test/a?token=SECRET&foo=1&signature=SIG Authorization: Bearer TOP"
    )
    assert "SECRET" not in redacted and "SIG" not in redacted and "TOP" not in redacted
    assert redacted.count("***") >= 3
    safe = safe_text("failed https://example.com/live?token=abc123 other=1")
    assert "abc123" not in safe


def test_setup_logger_redacts_when_called_explicitly(tmp_path):
    logger = setup_logger(tmp_path, verbose=False)
    logger.info("URL %s", sanitize_url("https://h.test/x.m3u8?token=TOPSECRET"))
    for handler in logger.handlers:
        handler.flush()
        handler.close()
    log_text = (tmp_path / "minttv.log").read_text(encoding="utf-8")
    assert "TOPSECRET" not in log_text
    assert "h.test" in log_text
    assert "/x.m3u8" not in log_text
    # Reset handlers after the test so other tests do not reuse a closed file.
    logger.handlers.clear()
