import json

import pytest

from minttv import __version__
from minttv.application import main
from minttv.channels.playlist import PlaylistResult
from minttv.channels.regional_pages import REGIONAL_PAGES
from minttv.core.settings import ConfigStore, Settings


def read_channels(config_dir):
    data = json.loads((config_dir / "channels.json").read_text(encoding="utf-8"))
    return {c["number"]: c for c in data["channels"]}


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_init_config_creates_and_preserves(tmp_path, capsys):
    config_dir = tmp_path / "cfg"
    assert main(["--init-config", "--config-dir", str(config_dir)]) == 0
    for name in ("settings.json", "channels.json", "keybindings.json"):
        assert (config_dir / name).exists()
    assert "已创建" in capsys.readouterr().out
    # Modify settings then rerun: must not overwrite.
    path = config_dir / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["volume"] = 77
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert main(["--init-config", "--config-dir", str(config_dir)]) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["volume"] == 77
    assert "已创建" not in capsys.readouterr().out


def test_check_env_reports_environment(tmp_path, capsys):
    code = main(["--check-env", "--config-dir", str(tmp_path / "cfg")])
    out = capsys.readouterr().out
    assert code == 0
    assert "PySide6" in out and "python-mpv" in out and "mpv" in out
    assert "配置目录" in out
    assert "中文字体" in out


def test_playback_stats_do_not_start_gui_or_create_state(tmp_path, capsys):
    assert main(["--playback-stats", "--config-dir", str(tmp_path / "unknown")]) == 0
    assert "尚无" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_playback_stats_cover_latest_rotated_session_only(tmp_path, capsys):
    folder = tmp_path / "config-state"
    folder.mkdir()
    start = "2026-12-25 19:00:00 INFO minttv: MintTV 0.1.1 starting; config=/private\n"
    prefix = "2026-12-25 19:00:00 INFO minttv.controller: "

    def stats(n, peak="unknown", memory="unknown"):
        return (prefix + f"Playback stats streams=4 warm={min(2, n)}/{n} hit_pct=0.0 predicted_hits=1 "
                f"cpu_pct={peak} available_MiB={memory} free_pct=unknown "
                "buffer_events=2 buffer_ms=1250 drops=3\n")

    def tune(ms, backend="official", warm=1):
        return prefix + (f"Tune ready channel=1 backend={backend} elapsed_ms={ms}.0 "
                         f"warm={warm} predicted=0\n")

    older = folder / "minttv.log.1"
    older.write_text(start + stats(8, "100", "1") + start + tune(9876, warm=0) + stats(0)
                     + tune(20) + stats(1, "23.4", "4096"))
    newest = folder / "minttv.log"
    newest.write_text("untrusted URL https://example.test/?token=SECRET\n" + tune(4040) + stats(1)
                      + tune(50) + stats(2, "22", "2048") + tune(620, "mpv", 0)
                      + stats(3) + " INFO minttv.controller: Playback stats streams=2 warm=1")
    before = [f.read_bytes() for f in (older, newest)]
    assert main(["--config-dir", str(tmp_path / "config"), "--playback-stats"]) == 0
    output = capsys.readouterr().out
    assert "换台 3 次，预加载命中 2 次（66.7%），其中预测命中 1 次" in output
    assert "官网 · 已预热   2 次，中位数 35.0 ms，P95 50.0 ms" in output
    assert "直连 · 未就绪   1 次，中位数 620.0 ms" in output
    assert "23.4%" in output and "2.00 GiB" in output
    assert "缓冲 2 次，累计 1.25 秒" in output
    assert not any(text in output for text in ("4040", "9876", "SECRET", "private", "100.0%"))
    assert before == [f.read_bytes() for f in (older, newest)]


def test_playback_stats_use_xdg_and_show_unknown_metrics(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    directory = tmp_path / "minttv"
    directory.mkdir()
    (directory / "minttv.log").write_text(
        "2026-12-25 19:00:00 INFO minttv.controller: Playback stats streams=1 warm=0/0 "
        "hit_pct=0.0 predicted_hits=0 cpu_pct=unknown available_MiB=unknown "
        "free_pct=unknown buffer_events=0 buffer_ms=0 drops=0\n")
    assert main(["--playback-stats"]) == 0
    output = capsys.readouterr().out
    assert output.count("未知") == 2 and "尚未完成手动换台" in output


def test_list_channels(tmp_path, capsys):
    config_dir = tmp_path / "cfg"
    main(["--init-config", "--config-dir", str(config_dir)])
    capsys.readouterr()
    assert main(["--list-channels", "--config-dir", str(config_dir)]) == 0
    out = capsys.readouterr().out
    assert "CCTV-1 综合" in out
    assert "湖南卫视" in out
    assert "个直播源" in out
    assert "官方播放器入口" in out
    assert "共 39 个频道，11 个已启用且有源（直连），另有 28 个官方播放器入口" in out
    assert all(name not in out for name in ("重庆卫视", "康巴卫视", "泸县新闻综合", "成都都市生活", "吉林乡村"))
    for name in ("CCTV-1 综合", "CCTV-6 电影", "CCTV-8 电视剧"):
        assert "央视频官方直播" in next(line for line in out.splitlines() if name in line)
    for station in ("四川卫视", "成都新闻综合", "成都少儿"):
        row = next(line for line in out.splitlines() if station in line)
        assert "官方直播" in row and "无直播源" not in row
    # Empty config prints a friendly message.
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    (empty_dir / "channels.json").write_text('{"channels": []}', encoding="utf-8")
    assert main(["--list-channels", "--config-dir", str(empty_dir)]) == 0
    assert "没有" in capsys.readouterr().out


def test_generate_desktop_entry(tmp_path, monkeypatch, capsys):
    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    assert main(["--generate-desktop"]) == 0
    target = data_home / "applications" / "minttv.desktop"
    assert target.exists()
    content = target.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in content
    assert "Name=MintTV" in content
    assert "Exec=\"" in content and "run.sh\"" in content
    assert "Icon=" in content and "minttv.svg" in content
    assert "StartupWMClass=MintTV" in content
    assert "Terminal=false" in content
    # Running twice keeps a valid single file.
    assert main(["--generate-desktop"]) == 0
    assert target.read_text(encoding="utf-8") == content
    assert "minttv.desktop" in capsys.readouterr().out


def test_import_playlist_merge_and_dedupe(tmp_path, capsys):
    config_dir = tmp_path / "cfg"
    main(["--init-config", "--config-dir", str(config_dir)])
    playlist = tmp_path / "list.m3u"
    playlist.write_text(
        "#EXTM3U\n"
        "#EXTINF:-1 tvg-id=\"CCTV1\",CCTV-1 (720p)\nhttps://example.com/c1.m3u8\n"
        "#EXTINF:-1,Hunan TV\nhttps://example.com/hunan.m3u8\n"
        "#EXTINF:-1 group-title=\"自定义\",我的测试台\nhttps://example.com/test.m3u8\n",
        encoding="utf-8",
    )
    assert main(
        ["--import-playlist", str(playlist), "--config-dir", str(config_dir)]
    ) == 0
    out = capsys.readouterr().out
    assert "新增频道 1 个" in out
    assert "追加源 2 条" in out
    channels = read_channels(config_dir)
    assert channels[1]["sources"] == ["https://example.com/c1.m3u8"]
    assert channels[21]["sources"][-1] == "https://example.com/hunan.m3u8"
    new_numbers = [n for n, c in channels.items() if c["name"] == "我的测试台"]
    assert len(new_numbers) == 1
    assert new_numbers[0] == 67  # after the last regional channel
    assert channels[new_numbers[0]]["category"] == "自定义"
    # Importing the same list again adds no duplicate sources or channels.
    capsys.readouterr()
    assert main(
        ["--import-playlist", str(playlist), "--config-dir", str(config_dir)]
    ) == 0
    out = capsys.readouterr().out
    assert "新增频道 0 个" in out
    channels2 = read_channels(config_dir)
    assert channels2[1]["sources"] == ["https://example.com/c1.m3u8"]
    assert len([n for n, c in channels2.items() if c["name"] == "我的测试台"]) == 1
    assert len(channels2) == len(channels)


def test_import_single_stream_attach_and_independent_name(tmp_path, monkeypatch, capsys):
    config_dir = tmp_path / "cfg"
    main(["--init-config", "--config-dir", str(config_dir)])
    single = PlaylistResult(
        kind="single_stream", stream_url="https://cdn.example.com/live/index.m3u8"
    )
    monkeypatch.setattr(
        "minttv.application.parse_playlist_source", lambda source, timeout=10: single
    )
    assert main(
        [
            "--import-playlist",
            "https://cdn.example.com/live/index.m3u8",
            "--channel",
            "2",
            "--config-dir",
            str(config_dir),
        ]
    ) == 0
    channels = read_channels(config_dir)
    assert channels[2]["sources"] == ["https://cdn.example.com/live/index.m3u8"]
    assert "已包含" not in capsys.readouterr().out

    # Without --channel, a new independent test-stream channel is created.
    single2 = PlaylistResult(
        kind="single_stream", stream_url="https://cdn.example.com/other/stream.m3u8"
    )
    monkeypatch.setattr(
        "minttv.application.parse_playlist_source", lambda source, timeout=10: single2
    )
    assert main(
        [
            "--import-playlist",
            "https://cdn.example.com/other/stream.m3u8",
            "--config-dir",
            str(config_dir),
        ]
    ) == 0
    channels = read_channels(config_dir)
    new = channels[67]
    assert new["category"] == "导入"
    assert new["sources"] == ["https://cdn.example.com/other/stream.m3u8"]
    assert new["name"] != "CCTV-1 综合"
    assert "导入流" in new["name"]


def test_import_replace_backs_up_and_replaces(tmp_path, capsys):
    config_dir = tmp_path / "cfg"
    main(["--init-config", "--config-dir", str(config_dir)])
    playlist = tmp_path / "replace.m3u"
    playlist.write_text(
        "#EXTM3U\n#EXTINF:-1,新台一\nhttps://e.test/1.m3u8\n#EXTINF:-1,新台二\nhttps://e.test/2.m3u8\n",
        encoding="utf-8",
    )
    assert main(
        [
            "--import-playlist",
            str(playlist),
            "--replace",
            "--config-dir",
            str(config_dir),
        ]
    ) == 0
    out = capsys.readouterr().out
    assert "已备份原频道配置" in out
    channels = read_channels(config_dir)
    assert sorted(channels) == [1, 2]
    assert channels[1]["name"] == "新台一"
    assert channels[2]["name"] == "新台二"
    assert list(config_dir.glob("channels.json.bak-*"))


def test_import_errors(tmp_path, monkeypatch, capsys):
    config_dir = tmp_path / "cfg"
    main(["--init-config", "--config-dir", str(config_dir)])
    # Missing file
    assert main(
        ["--import-playlist", str(tmp_path / "nope.m3u"), "--config-dir", str(config_dir)]
    ) == 1
    assert "导入失败" in capsys.readouterr().err
    # --channel with multi-channel playlist
    multi = tmp_path / "multi.m3u"
    multi.write_text(
        "#EXTM3U\n#EXTINF:-1,A\nhttps://e.test/a.m3u8\n", encoding="utf-8"
    )
    assert main(
        [
            "--import-playlist",
            str(multi),
            "--channel",
            "1",
            "--config-dir",
            str(config_dir),
        ]
    ) == 2
    capsys.readouterr()
    # --replace with single stream
    monkeypatch.setattr(
        "minttv.application.parse_playlist_source",
        lambda source, timeout=10: PlaylistResult(
            kind="single_stream", stream_url="https://e.test/s.m3u8"
        ),
    )
    assert main(
        [
            "--import-playlist",
            "https://e.test/s.m3u8",
            "--replace",
            "--config-dir",
            str(config_dir),
        ]
    ) == 2
    capsys.readouterr()
    # --channel and --replace require --import-playlist
    assert main(["--channel", "1", "--config-dir", str(config_dir)]) == 2
    assert main(["--replace", "--config-dir", str(config_dir)]) == 2
    capsys.readouterr()
    # Local single HLS manifest file produces a clear error.
    local_single = tmp_path / "local.m3u8"
    local_single.write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg.ts\n", encoding="utf-8"
    )
    monkeypatch.undo()
    assert main(
        [
            "--import-playlist",
            str(local_single),
            "--config-dir",
            str(config_dir),
        ]
    ) == 1
    assert "HTTP(S)" in capsys.readouterr().err


def test_default_packaged_channels_include_targets_and_verified_streams():
    root = ConfigStore().package_dir
    data = json.loads((root / "channels.json").read_text(encoding="utf-8"))
    by_num = {c["number"]: c for c in data["channels"]}
    assert len(by_num) == 39 and 26 not in by_num and 26 not in REGIONAL_PAGES
    for number in list(range(1, 18)) + [20, 21, 22, 23, 24, 25, 27]:
        assert number in by_num
    assert by_num[1]["name"] == "CCTV-1 综合"
    assert by_num[20]["name"] == "四川卫视"
    assert by_num[21]["name"] == "湖南卫视"
    # At least two distinct real channels have sources out of the box.
    playable = [c for c in data["channels"] if c.get("enabled") and c.get("sources")]
    assert len(playable) >= 2
    assert len({c["name"] for c in playable}) >= 2
    for c in data["channels"]:
        for source in c.get("sources", []):
            assert source.startswith(("http://", "https://"))
        if c.get("official_page"):
            if c["number"] in REGIONAL_PAGES:
                page = REGIONAL_PAGES[c["number"]]
                assert (c["name"], c["official_page"]) == (page.name, page.url)
            else:
                assert c["official_page"].startswith("https://tv.cctv.com/")


def test_batch_import_preserves_numbers_and_prioritizes_refreshed_sources(tmp_path, capsys):
    config = tmp_path / "cfg"
    args = ["--config-dir", str(config)]
    first = tmp_path / "first.m3u"
    second = tmp_path / "second.m3u8"
    first.write_text(
        "#EXTM3U\n"
        '#EXTINF:-1 tvg-id="CCTV1.cn",央视综合\nhttps://e.test/first.m3u8\n'
        + "".join(
            f'#EXTINF:-1 tvg-chno="{n}",自定义 {n}\nhttps://e.test/{n}.m3u8\n'
            for n in range(101, 341)
        ),
        encoding="utf-8",
    )
    second.write_text(
        "#EXTM3U\n"
        "#EXTINF:-1,CCTV-1 高清\nhttps://e.test/second.m3u8\n"
        "#EXTINF:-1,四川卫视\nhttps://e.test/sctv.m3u8\n",
        encoding="utf-8",
    )
    assert main(args + ["--import-playlist", str(second)]) == 0
    original_count = len(read_channels(config))
    batch = args + ["--import-playlist", str(first), "--import-playlist", str(second)]
    assert main(batch + ["--prefer-imported"]) == 0
    channels = read_channels(config)
    assert channels[1]["sources"] == ["https://e.test/first.m3u8", "https://e.test/second.m3u8"]
    assert channels[20]["sources"] == ["https://e.test/sctv.m3u8"]
    assert channels[340]["sources"] == ["https://e.test/340.m3u8"]
    assert len(channels) == original_count + 240
    assert main(batch + ["--prefer-imported"]) == 0
    assert read_channels(config) == channels
    second.write_text("不是清单\n", encoding="utf-8")
    assert main(batch) == 1
    assert read_channels(config) == channels
    capsys.readouterr()
    assert main(args + ["--list-channels"]) == 0
    assert "253 个已启用且有源" in capsys.readouterr().out


def test_enable_autostart_places_entry_in_xdg_config(tmp_path, monkeypatch):
    config = tmp_path / "config"
    data = tmp_path / "data"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    assert main(["--enable-autostart"]) == 0
    entry = (config / "autostart" / "minttv.desktop").read_text(encoding="utf-8")
    assert "run.sh" in entry and "X-GNOME-Autostart-enabled=true" in entry
    assert not data.exists()
