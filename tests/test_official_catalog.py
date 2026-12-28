import json

import pytest

from minttv.application import _load_official_catalog
from minttv.channels.manager import ChannelManager
from minttv.channels.official_catalog import (
    CCTV_BACKUPS, DEFAULT_CATALOG_URL, CatalogUpdater, official_number, pages_from_channel_metadata,
    parse_official_pages, playback_pages,
)
from minttv.channels.regional_pages import CCTV_PLAYERS
from minttv.core.settings import ConfigStore


CCTV = "https://tv.cctv.com/live/cctv13/"


@pytest.mark.parametrize(("number", "pid"), [(1, 600001859), (6, 600001802), (8, 600001803)])
def test_cctv_player_priority_and_same_station_backup(tmp_path, monkeypatch, number, pid):
    primary = f"https://www.yangshipin.cn/tv/home?pid={pid}"
    backup = f"https://tv.cctv.com/live/cctv{number}/"
    store = ConfigStore(tmp_path / "config")
    store.initialize()
    bundled, pages, updater = _load_official_catalog(store)
    assert bundled[number] == backup and pages[number] == primary
    assert CCTV_PLAYERS[number].choice == f"CCTV{number}"
    assert official_number(primary) == official_number(backup) == number
    assert CCTV_BACKUPS[primary] == backup and backup not in CCTV_BACKUPS
    assert official_number(primary + "&pid=0") is None
    assert playback_pages(bundled, {number: backup, 13: CCTV}) == pages
    assert pages[13] == CCTV
    # The online feed may contain CCTV URLs only. It cannot set player IDs.
    with pytest.raises(ValueError):
        parse_official_pages({"channels": {str(number): primary}})
    monkeypatch.setenv("MINTTV_OFFICIAL_CATALOG_URL", "http://untrusted.test")
    _, offline, updater = _load_official_catalog(store)
    assert updater is None and offline == pages


@pytest.mark.parametrize("url", [
    "http://tv.cctv.com/live/cctv13/",
    "https://tv.cctv.com/live/cctv1/",
    "https://tv.cctv.com.evil.test/live/cctv13/",
    "https://tv.cctv.com/live/cctv13/index.m3u8",
])
def test_official_catalog_rejects_nonmatching_links(url):
    with pytest.raises(ValueError):
        parse_official_pages({"channels": {"13": url}})


@pytest.mark.parametrize(("number", "slug"), [(9, "jilu"), (14, "child")])
def test_named_live_routes_survive_an_upgrade_and_metadata_refresh(tmp_path, number, slug):
    url = f"https://tv.cctv.com/live/cctv{slug}/"
    legacy = f"https://tv.cctv.com/live/cctv{number}/"
    key = str(number)
    store = ConfigStore(tmp_path / "config")
    store.initialize()
    bundled, _, updater = _load_official_catalog(store)
    assert bundled[number] == url and official_number(url) == number
    data = json.loads(store.channels_path.read_text())
    item = next(c for c in data["channels"] if c["number"] == number)
    assert item["official_page"] == url
    item.update(name="家人改过的台名", official_page=legacy)
    store.channels_path.write_text(json.dumps(data))
    before = store.channels_path.read_bytes()
    updater.cache.parent.mkdir(parents=True, exist_ok=True)
    updater.cache.write_text(json.dumps({"feed": DEFAULT_CATALOG_URL, "channels": {key: legacy}}))
    _, pages, _ = _load_official_catalog(store)
    channels, errors = store.load_channels()
    manager = ChannelManager(channels, official_pages=pages)
    assert not errors and manager.official_url(manager.get(number)) == url
    assert store.channels_path.read_bytes() == before
    for website in [url, legacy, f"http://tv.cctv.com/cctv{number}/"]:
        assert pages_from_channel_metadata([
            {"id": f"CCTV{number}.cn", "country": "CN", "website": website}
        ]) == {key: url}
    for invalid in [url.replace(slug, "child" if number == 9 else "jilu"),
                    url + "?bad=1", url.replace(".com/", ".com.evil.test/")]:
        with pytest.raises(ValueError):
            parse_official_pages({"channels": {key: invalid}})


def test_catalog_refresh_keeps_the_previous_snapshot_on_failure(tmp_path, monkeypatch):
    class Response:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def geturl(self):
            return "https://catalog.test/channel-pages.json"

        def read(self, length):
            return json.dumps({"channels": {"13": CCTV}}).encode()

    updater = CatalogUpdater("https://catalog.test/channel-pages.json", tmp_path)
    monkeypatch.setattr(updater.opener, "open", lambda *_args, **_kwargs: Response())
    assert updater.refresh() == {13: CCTV}
    snapshot = json.loads(updater.cache.read_text())
    snapshot["checked_at"] = 0
    updater.cache.write_text(json.dumps(snapshot))
    monkeypatch.setattr(updater.opener, "open", lambda *_args, **_kwargs: ResponseBroken())
    with pytest.raises(ValueError):
        updater.refresh()
    assert updater.cached_pages() == {13: CCTV}
    assert updater.refresh() == {13: CCTV}


class ResponseBroken:
    def __enter__(self):
        raise ValueError("broken catalog")

    def __exit__(self, *args):
        pass



def test_github_metadata_derives_public_official_links_only():
    entries = [
        {"id": "CCTV1.cn", "country": "CN", "website": "http://tv.cctv.com/cctv1/"},
        {"id": "CCTV13.cn", "country": "CN", "website": CCTV},
        {"id": "CCTV4Asia.cn", "country": "CN", "website": "http://tv.cctv.com/cctv4asia/"},
        {"id": "CCTV4America.cn", "country": "CN", "website": "http://tv.cctv.com/cctv4america/"},
        {"id": "CCTV2.cn", "country": "CN", "website": "https://mirror.test/live/cctv2/"},
        {"id": "CCTV3.cn", "country": "CN", "closed": "2025-01-01",
         "website": "http://tv.cctv.com/cctv3/"},
    ]
    assert pages_from_channel_metadata(entries) == {
        "1": "https://tv.cctv.com/live/cctv1/",
        "4": "https://tv.cctv.com/live/cctv4/",
        "13": CCTV,
    }
