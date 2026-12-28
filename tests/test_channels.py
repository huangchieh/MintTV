import json

import pytest

from minttv.channels.channel import Channel, ChannelValidationError, is_valid_stream_url
from minttv.channels.manager import (
    ChannelManager,
    load_channels_file,
    parse_channels_payload,
)
from tests.helpers import channel, quiet_logger


def test_channel_validation_and_display():
    c = Channel.from_dict(
        {
            "number": 1,
            "name": "CCTV-1 综合",
            "category": "央视",
            "enabled": True,
            "sources": [
                "https://example.com/live.m3u8",
                "ftp://bad.example/x",
                "javascript:alert(1)",
                "https://example.com/live.m3u8",
            ],
            "official_page": "https://tv.cctv.com/live/cctv1/",
        }
    )
    assert c.number == 1
    assert c.sources == ["https://example.com/live.m3u8"]
    assert c.display_label() == "01\u3000CCTV-1 综合"
    assert c.has_playable_source
    assert c.to_dict()["official_page"] == "https://tv.cctv.com/live/cctv1/"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://example.com/a.m3u8", True),
        ("https://example.com/a.m3u8?token=x", True),
        ("https://example.com:8443/live", True),
        ("ftp://example.com/a", False),
        ("file:///tmp/a.m3u8", False),
        ("javascript:alert(1)", False),
        ("", False),
        ("http://", False),
        ("https://example.com/a b.m3u8", False),
        (None, False),
        (123, False),
    ],
)
def test_stream_url_validation(url, expected):
    assert is_valid_stream_url(url) is expected


@pytest.mark.parametrize(
    "payload",
    [
        {"number": 0, "name": "A"},
        {"number": "1", "name": "A"},
        {"number": True, "name": "A"},
        {"number": 1, "name": ""},
        {"number": 1, "name": 5},
        {"number": 1, "name": "A", "enabled": "yes"},
        {"number": 1, "name": "A", "category": 3},
        {"number": 1, "name": "A", "sources": "https://x.test/a.m3u8"},
        {"number": 1, "name": "A", "official_page": "not a url"},
        {"number": 1, "name": "A", "official_page": 42},
        "not an object",
    ],
)
def test_channel_invalid_fields(payload):
    with pytest.raises(ChannelValidationError):
        Channel.from_dict(payload)


def test_parse_channels_payload_keeps_valid_sorts_and_skips_bad():
    payload = {
        "channels": [
            {"number": 20, "name": "四川卫视", "sources": []},
            {"number": 1, "name": "CCTV-1 综合", "sources": []},
            "garbage",
            {"number": 1, "name": "重复频道", "sources": []},
            {"number": -3, "name": "坏编号"},
            {
                "number": 13,
                "name": "CCTV-13 新闻",
                "enabled": False,
                "sources": ["https://example.com/13.m3u8", "not-a-url"],
            },
        ]
    }
    channels, errors = parse_channels_payload(payload, quiet_logger())
    assert [c.number for c in channels] == [1, 13, 20]
    assert channels[0].name == "CCTV-1 综合"  # first duplicate kept
    assert channels[1].enabled is False
    assert channels[1].sources == ["https://example.com/13.m3u8"]
    assert len(errors) == 3


def test_parse_channels_payload_invalid_root():
    channels, errors = parse_channels_payload({"nope": []})
    assert channels == [] and errors
    channels, errors = parse_channels_payload([])
    assert channels == [] and errors


def test_load_channels_file_missing(tmp_path):
    channels, errors = load_channels_file(tmp_path / "none.json")
    assert channels == [] and errors == []


def test_load_channels_file_corrupt_backup_and_restore_default(tmp_path):
    default = tmp_path / "default.json"
    default.write_text(
        json.dumps({"channels": [{"number": 1, "name": "默认台", "sources": []}]}),
        encoding="utf-8",
    )
    path = tmp_path / "channels.json"
    path.write_text("{{{broken", encoding="utf-8")
    channels, errors = load_channels_file(path, default_path=default, logger=quiet_logger())
    assert [c.name for c in channels] == ["默认台"]
    assert errors
    backups = list(tmp_path.glob("channels.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{{{broken"
    assert json.loads(path.read_text(encoding="utf-8"))["channels"][0]["name"] == "默认台"


def test_manager_navigation_skips_unavailable_and_wraps():
    channels = [
        channel(1),
        channel(2, enabled=False),
        channel(3, sources=[]),
        channel(5, sources=[]),
        channel(8),
        channel(20),
    ]
    manager = ChannelManager(channels, quiet_logger())
    assert [c.number for c in manager.playable_channels()] == [1, 8, 20]
    assert manager.get(1).name == "测试频道1"
    assert manager.get(99) is None
    # ascending wrap across gaps
    assert manager.next_playable(None).number == 1
    assert manager.next_playable(1).number == 8
    assert manager.next_playable(8).number == 20
    assert manager.next_playable(20).number == 1
    assert manager.next_playable(9).number == 20
    # descending wrap
    assert manager.previous_playable(None).number == 20
    assert manager.previous_playable(20).number == 8
    assert manager.previous_playable(8).number == 1
    assert manager.previous_playable(1).number == 20
    assert manager.previous_playable(9).number == 8


def test_manager_empty_and_single_channel_terminate():
    empty = ChannelManager([channel(1, sources=[])], quiet_logger())
    assert empty.playable_channels() == []
    assert empty.next_playable(1) is None
    assert empty.previous_playable(1) is None
    assert empty.first_playable() is None

    single = ChannelManager([channel(7)], quiet_logger())
    assert single.next_playable(7).number == 7
    assert single.previous_playable(7).number == 7
    assert single.first_playable().number == 7
    assert single.last_playable().number == 7


def test_manager_commit_success_history_and_reload():
    manager = ChannelManager([channel(1), channel(2), channel(3)], quiet_logger())
    manager.commit_success(manager.get(1))
    assert manager.current_number == 1
    assert manager.previous_number is None
    manager.commit_success(manager.get(2))
    assert manager.current_number == 2
    assert manager.previous_number == 1
    # Reloading the same channel must not disturb previous.
    manager.commit_success(manager.get(2))
    assert manager.previous_number == 1
    # Back toggles to channel 1 and remembers channel 2 as previous.
    manager.commit_success(manager.get(1))
    assert manager.previous_number == 2
    manager.commit_success(manager.get(2))
    assert manager.previous_number == 1


def test_manager_replace_channels_dedupes_and_sorts():
    manager = ChannelManager([channel(1)], quiet_logger())
    manager.replace_channels([channel(5), channel(2), channel(2, name="dup")])
    assert [c.number for c in manager.channels] == [2, 5]
    assert manager.get(2).name == "测试频道2"
