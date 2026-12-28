"""Refresh only existing bundled HLS routes, never arbitrary playlist entries."""

from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from minttv.channels.official_catalog import _HttpsRedirects
from minttv.channels.playlist import MAX_PLAYLIST_BYTES, parse_playlist_text
from minttv.core.settings import atomic_write_json

_FEED = "https://iptv-org.github.io/iptv/countries/cn.m3u"
# A directory match alone does not establish the broadcaster or service.
# Pin both the provider and the per-programme path. Only the public CDN
# signature, known date fields and ordinary query parameters may rotate.
_ROUTES = {
    "HunanTV.cn": (21, r"https?://hlsal-ldvt\.qing\.mgtv\.com/nn_live/nn_x64/[a-zA-Z0-9_=-]+/HNWSZGST\.m3u8"),
    "XizangTVChinese.cn": (31, r"https://pili-live-hls-zdzz-tv\.zzxwcm\.cn/zdzz-tv/nqzh\.m3u8"),
    "GuangzhouTV.cn": (32, r"https://tencentplaybusiness\.gztv\.com/live/zonghes\.m3u8"),
}


def _regional_routes():
    # Read only the application package. User-supplied playlists cannot grow
    # either the direct-connection list or the remote update allowlist.
    path = Path(__file__).resolve().parents[2] / "config" / "channels.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))["channels"]
    except (OSError, ValueError, TypeError, KeyError):
        return ()
    hosts = set()
    for item in rows:
        number = item["number"]
        if not item.get("tvg_id"):
            continue
        for url in item["sources"]:
            hosts.add(urlsplit(url).hostname)
            pattern = re.escape(url)
            if number == 27:
                pattern = re.sub(r"20[0-9]{6}", "20[0-9]{6}", pattern)
            _ROUTES[item["tvg_id"]] = (number, pattern)
    return tuple(sorted(hosts))


REGIONAL_HOSTS = _regional_routes()
_BY_NUMBER = {n: re.compile(pattern + r"(?:\?[^\s#]*)?") for n, pattern in _ROUTES.values()}


def matches(number, url):
    return (isinstance(url, str) and len(url) <= 4096 and number in _BY_NUMBER
            and _BY_NUMBER[number].fullmatch(url) is not None)


def candidates(text):
    found = {}
    for entry in parse_playlist_text(text).entries:
        key = entry.tvg_id.split("@")[0]
        route = _ROUTES.get(key)
        if route and matches(route[0], entry.url):
            found.setdefault(route[0], entry.url)
    return found


def with_backups(channels, updates):
    """Preserve personal source ordering and never re-enable a removed route."""
    result = []
    for channel in channels:
        url = updates.get(channel.number)
        if (channel.enabled and matches(channel.number, url) and url not in channel.sources
                and any(matches(channel.number, item) for item in channel.sources)):
            channel = replace(channel, sources=[*channel.sources, url])
        result.append(channel)
    return result


class BundledStreams:
    def __init__(self, directory: Path):
        self.path = directory / "bundled-streams-cache.json"
        self.opener = urllib.request.build_opener(_HttpsRedirects())

    def _read(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def cached(self):
        sources = self._read().get("sources")
        if not isinstance(sources, dict):
            return {}
        return {n: sources[str(n)] for n, _ in _ROUTES.values() if matches(n, sources.get(str(n)))}

    def refresh(self):
        snapshot = self._read()
        now = time.time()
        checked = snapshot.get("checked_at", 0)
        interval = 86400 if snapshot.get("ok") else 3600
        if isinstance(checked, (float, int)) and 0 <= now - checked < interval:
            return self.cached()
        known = self.cached()
        try:
            with self.opener.open(_FEED, timeout=25) as response:
                data = response.read(MAX_PLAYLIST_BYTES + 1)
            if len(data) > MAX_PLAYLIST_BYTES:
                raise ValueError("Oversize directory")
            fresh = candidates(data.decode("utf-8-sig"))
            if not fresh:
                raise ValueError("No trusted entries")
            known.update(fresh)
        except (OSError, ValueError):
            atomic_write_json(self.path, {"checked_at": now, "sources": known, "ok": False})
            raise
        atomic_write_json(self.path, {"checked_at": now, "sources": known, "ok": True})
        return known
