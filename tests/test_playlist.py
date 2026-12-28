import json

import pytest

from minttv.channels.channel import Channel
from minttv.channels.playlist import (
    PlaylistError,
    load_playlist_text,
    merge_playlist_into_channels,
    parse_playlist_source,
    parse_playlist_text,
)
from tests.helpers import channel

CATALOG = [
    Channel(1, "CCTV-1 综合", "央视", True, [], "https://tv.cctv.com/live/cctv1/"),
    Channel(13, "CCTV-13 新闻", "央视", True, [], "https://tv.cctv.com/live/cctv13/"),
    Channel(20, "四川卫视", "地方卫视", True, [], None),
    Channel(21, "湖南卫视", "地方卫视", True, [], None),
]


def test_parse_multi_channel_m3u_with_attrs_bom_and_invalid():
    text = "\ufeff#EXTM3U\n" + (
        '#EXTINF:-1 tvg-id="CCTV1.cn" tvg-name="CCTV-1" tvg-chno="1" '
        'group-title="央视",CCTV-1 (720p)\n'
        "http://example.com/cctv1.m3u8\n"
        "#EXTINF:-1 group-title=\"地方\",湖南卫视\n"
        "https://example.com/hunan.m3u8\n"
        "#EXTINF:-1,Bad Entry\n"
        "ftp://example.com/bad.m3u8\n"
        "#EXTINF:-1,Missing URL\n"
        "#EXTINF:-1,四川卫视\n"
        "https://example.com/sichuan.m3u8\n"
    )
    result = parse_playlist_text(text, source_url=None)
    assert result.kind == "channels"
    assert [e.name for e in result.entries] == [
        "CCTV-1 (720p)",
        "湖南卫视",
        "四川卫视",
    ]
    first = result.entries[0]
    assert first.url == "http://example.com/cctv1.m3u8"
    assert first.group == "央视"
    assert first.tvg_id == "CCTV1.cn"
    assert first.number == 1
    assert result.warnings  # invalid URL warning


def test_parse_extgrp_and_bare_urls():
    text = "#EXTM3U\n#EXTGRP:新闻\n#EXTINF:-1,频道A\nhttps://e.test/a.m3u8\nhttps://e.test/b.m3u8\n"
    result = parse_playlist_text(text)
    assert result.kind == "channels"
    assert result.entries[0].group == "新闻"
    assert result.entries[1].url == "https://e.test/b.m3u8"
    assert result.entries[1].name


def test_single_hls_master_and_media_detected_as_stream():
    master = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        '#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1920x1080\n'
        "index_ht.m3u8?session=abc\n"
    )
    media = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        "#EXT-X-MEDIA-SEQUENCE:100\n"
        "#EXT-X-TARGETDURATION:6\n"
        "#EXTINF:6.0,\n"
        "seg-100.ts\n"
    )
    for text in (master, media):
        result = parse_playlist_text(text, source_url="https://e.test/live.m3u8")
        assert result.kind == "single_stream"
        assert result.stream_url == "https://e.test/live.m3u8"
        assert result.entries == []


def test_invalid_playlists():
    assert parse_playlist_text("").kind == "invalid"
    assert parse_playlist_text("hello world").kind == "invalid"
    empty = parse_playlist_text("#EXTM3U\n# nothing\n")
    assert empty.kind == "channels" and empty.entries == [] and empty.warnings


def test_bare_url_text_is_single_stream():
    result = parse_playlist_text("https://e.test/live/index.m3u8")
    assert result.kind == "single_stream"
    assert result.stream_url == "https://e.test/live/index.m3u8"


def test_load_playlist_text_local_and_errors(tmp_path):
    path = tmp_path / "list.m3u"
    path.write_text("\ufeff#EXTM3U\n#EXTINF:-1,A\nhttps://e.test/a.m3u8\n", encoding="utf-8")
    text, url = load_playlist_text(str(path))
    assert "#EXTM3U" in text and url is None
    with pytest.raises(PlaylistError):
        load_playlist_text(str(tmp_path / "missing.m3u"))
    with pytest.raises(PlaylistError):
        load_playlist_text("")
    with pytest.raises(PlaylistError):
        load_playlist_text("ftp://e.test/list.m3u")


def test_parse_playlist_source_local_single_hls_reports_error(tmp_path):
    path = tmp_path / "single.m3u8"
    path.write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg.ts\n", encoding="utf-8"
    )
    result = parse_playlist_source(str(path))
    assert result.kind == "single_stream"
    assert result.stream_url is None
    assert result.error


def test_merge_matches_catalog_and_adds_unmatched():
    text = (
        '#EXTM3U\n'
        '#EXTINF:-1 tvg-name="CCTV1",CCTV-1 (720p)\nhttp://e.test/cctv1.m3u8\n'
        '#EXTINF:-1,CCTV-13 HD\nhttp://e.test/cctv13.m3u8\n'
        '#EXTINF:-1 tvg-id="HunanTV.cn",Hunan TV\nhttp://e.test/hunan.m3u8\n'
        '#EXTINF:-1 group-title="四川",四川卫视\nhttp://e.test/sichuan.m3u8\n'
        '#EXTINF:-1 group-title="新频道",新频道甲\nhttp://e.test/new1.m3u8\n'
        '#EXTINF:-1 group-title="新频道",新频道乙\nhttp://e.test/new2.m3u8\n'
    )
    result = parse_playlist_text(text)
    summary = merge_playlist_into_channels(CATALOG, result)
    by_number = {c.number: c for c in summary.channels}
    assert by_number[1].sources == ["http://e.test/cctv1.m3u8"]
    assert by_number[13].sources == ["http://e.test/cctv13.m3u8"]
    assert by_number[21].sources == ["http://e.test/hunan.m3u8"]
    assert by_number[20].sources == ["http://e.test/sichuan.m3u8"]
    assert by_number[22].name == "新频道甲"
    assert by_number[22].category == "新频道"
    assert by_number[23].name == "新频道乙"
    assert len(summary.merged) == 4
    assert len(summary.added) == 2
    assert summary.total == 6


def test_merge_dedupes_existing_source_and_keeps_originals():
    existing = [Channel(1, "CCTV-1 综合", "央视", True, ["https://e.test/a.m3u8"])]
    result = parse_playlist_text(
        "#EXTM3U\n#EXTINF:-1,CCTV-1\nhttps://e.test/a.m3u8\n"
        "#EXTINF:-1,CCTV-1\nhttps://e.test/b.m3u8\n"
    )
    summary = merge_playlist_into_channels(existing, result)
    assert summary.channels[0].sources == [
        "https://e.test/a.m3u8",
        "https://e.test/b.m3u8",
    ]
    assert summary.skipped == 1
    assert len(summary.merged) == 1


def test_single_stream_attach_and_new_independent_channel():
    single = parse_playlist_text(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nindex.m3u8\n",
        source_url="https://cdn.test/stream.m3u8",
    )
    summary = merge_playlist_into_channels(
        CATALOG, single, source_location="https://cdn.test/stream.m3u8", target_channel=1
    )
    assert summary.channels[0].sources == ["https://cdn.test/stream.m3u8"]
    assert summary.merged

    summary_new = merge_playlist_into_channels(
        CATALOG, single, source_location="https://cdn.test/stream.m3u8"
    )
    added = summary_new.channels[-1]
    assert added.number == 22
    assert "stream" in added.name
    assert added.name != "CCTV-1 综合"
    assert added.category == "导入"
    assert added.sources == ["https://cdn.test/stream.m3u8"]

    with pytest.raises(PlaylistError):
        merge_playlist_into_channels(CATALOG, single, target_channel=99, source_location="https://cdn.test/x.m3u8")


def test_single_stream_without_url_or_channel_list_empty_raises():
    local_single = parse_playlist_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg.ts\n"
    )
    assert local_single.stream_url is None
    with pytest.raises(PlaylistError):
        merge_playlist_into_channels(CATALOG, local_single)
    empty = parse_playlist_text("#EXTM3U\n")
    with pytest.raises(PlaylistError):
        merge_playlist_into_channels(CATALOG, empty)
    invalid = parse_playlist_text("nope")
    with pytest.raises(PlaylistError):
        merge_playlist_into_channels(CATALOG, invalid)


def test_replace_builds_numbered_list_and_avoids_duplicate_numbers():
    result = parse_playlist_text(
        "#EXTM3U\n"
        '#EXTINF:-1 tvg-chno="5",A\nhttps://e.test/a.m3u8\n'
        '#EXTINF:-1 tvg-chno="5",B\nhttps://e.test/b.m3u8\n'
        "#EXTINF:-1,C\nhttps://e.test/c.m3u8\n"
    )
    summary = merge_playlist_into_channels(
        CATALOG, result, replace=True
    )
    numbers = [c.number for c in summary.channels]
    assert numbers == sorted(numbers) and len(numbers) == 3
    assert summary.channels[0].number == 5
    assert summary.channels[0].name == "A"
    assert summary.channels[1].number == 6
    assert summary.channels[2].number == 7
    assert summary.channels[0].sources == ["https://e.test/a.m3u8"]


def test_catalog_channel_matching_does_not_confuse_pluses():
    result = parse_playlist_text(
        "#EXTM3U\n#EXTINF:-1,CCTV-5+\nhttps://e.test/cctv5p.m3u8\n"
    )
    summary = merge_playlist_into_channels(CATALOG, result)
    # No CCTV-5 in this tiny catalog, so it becomes a new channel.
    assert summary.channels[-1].name == "CCTV-5+"
    assert summary.channels[-1].number > 21


def test_remote_relative_entries_resolve_against_redirect_target(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return (
                '#EXTM3U\n#EXTINF:-1,News\nmedia/live.m3u8\n'
                '#EXTGRP:Ignored\n#EXTINF:-1,Invalid\nftp://user:secret@e.test/bad\n'
                '#EXTINF:-1,Sports\n//live.e.test/sports.ts\n'
            ).encode()

        def geturl(self):
            return "https://cdn.e.test/lineup/active.m3u"

    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: Response())
    result = parse_playlist_source("https://e.test/latest")
    assert [(e.url, e.group) for e in result.entries] == [
        ("https://cdn.e.test/lineup/media/live.m3u8", ""),
        ("https://live.e.test/sports.ts", ""),
    ]
    assert result.skipped == 1
    assert "secret" not in str(result.warnings)


def test_reserved_high_numbers_and_distinct_regional_channels():
    result = parse_playlist_text(
        '#EXTM3U\n'
        '#EXTINF:-1,CCTV-4 中文国际（欧洲）\nhttps://e.test/europe.m3u8\n'
        '#EXTINF:-1 tvg-chno="9999",CCTV-4 中文国际（美洲）\nhttps://e.test/america.m3u8\n'
        '#EXTINF:-1,东方卫视（国际）\nhttps://e.test/international.m3u8\n'
        '#EXTINF:-1,东方卫视\nhttps://e.test/dragon.m3u8\n'
    )
    existing = [Channel(4, "CCTV-4 中文国际", "央视"), Channel(24, "东方卫视", "地方卫视")]
    channels = merge_playlist_into_channels(existing, result).channels
    by_number = {c.number: c for c in channels}
    assert len(channels) == 5
    assert not by_number[4].sources
    assert by_number[24].sources == ["https://e.test/dragon.m3u8"]
    assert by_number[9999].name == "CCTV-4 中文国际（美洲）"
    assert all(1 <= n <= 9999 for n in by_number)


def test_number_allocation_preserves_later_explicit_channel_number():
    result = parse_playlist_text(
        '#EXTM3U\n#EXTINF:-1,Unnumbered\nhttps://e.test/auto.m3u8\n'
        '#EXTINF:-1 tvg-num="1",Numbered\nhttps://e.test/numbered.m3u8\n'
    )
    summary = merge_playlist_into_channels([], result)
    assert [(c.number, c.name) for c in summary.channels] == [(1, "Numbered"), (2, "Unnumbered")]
