"""Trusted live player pages. Only the CCTV subset is updated from metadata."""

from __future__ import annotations

import gzip
import json
import re
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from minttv.channels.regional_pages import CCTV_PLAYERS, PLAYER_PAGES
from minttv.core.settings import atomic_write_json

DEFAULT_CATALOG_URL = "https://iptv-org.github.io/api/channels.json"
# The documentary and children's channels use names in CCTV's live directory.
# Older installations and channel metadata still use /cctv9/ and /cctv14/.
_CCTV_SLUGS = {9: "jilu", 14: "child"}
_CCTV_NUMBERS = {slug: number for number, slug in _CCTV_SLUGS.items()}
_CCTV_ROUTE = re.compile(r"/live/cctv([1-9]|1[0-7]|jilu|child)/")
_CCTV_PAGE = re.compile(r"https://tv\.cctv\.com" + _CCTV_ROUTE.pattern + r"(?:m/)?(?:index\.shtml)?")
_REFRESH_SECONDS = 24 * 60 * 60
_RETRY_SECONDS = 60 * 60
_MAX_BYTES = 64 * 1024
_METADATA_MAX_BYTES = 16 * 1024 * 1024
_CCTV_ID = re.compile(r"CCTV(?P<number>[1-9]|1[0-7])(?:Asia)?\.cn")


def cctv_page(number: int) -> str:
    return f"https://tv.cctv.com/live/cctv{_CCTV_SLUGS.get(number, number)}/"


CCTV_BACKUPS = {page.url: cctv_page(number) for number, page in CCTV_PLAYERS.items()}


def playback_pages(bundled: dict[int, str], refreshed: dict[int, str]) -> dict[int, str]:
    """Apply the same trusted player preferences on startup and every refresh."""
    pages = {**bundled, **refreshed}
    for number, page in CCTV_PLAYERS.items():
        if number in pages:
            pages[number] = page.url
    return pages


def _route_number(slug: str) -> int:
    return int(slug) if slug.isdecimal() else _CCTV_NUMBERS[slug]


def official_number(url: str) -> int | None:
    """Return just the station number, never a URL or query in a log line."""
    for number, page in PLAYER_PAGES.items():
        if page.url == url:
            return number
    match = _CCTV_ROUTE.search(url)
    return _route_number(match[1]) if match else None


def parse_official_pages(payload: object) -> dict[int, str]:
    if not isinstance(payload, dict) or not isinstance(payload.get("channels"), dict):
        raise ValueError("Invalid official catalog")
    pages = {}
    for key, url in payload["channels"].items():
        match = _CCTV_PAGE.fullmatch(url) if isinstance(url, str) else None
        if match is None or key != str(_route_number(match[1])):
            raise ValueError("Official catalog contains an invalid channel link")
        number = int(key)
        pages[number] = cctv_page(number) if number in _CCTV_SLUGS else url
    if not pages:
        raise ValueError("Empty official catalog")
    return pages


def load_official_pages(path: Path) -> dict[int, str]:
    try:
        return parse_official_pages(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def pages_from_channel_metadata(payload: object) -> dict[str, str]:
    if not isinstance(payload, list):
        raise ValueError("Invalid iptv-org channel metadata")
    links = {}
    for item in payload:
        if not isinstance(item, dict) or item.get("country") != "CN" or item.get("closed"):
            continue
        channel_id = item.get("id")
        match = _CCTV_ID.fullmatch(channel_id) if isinstance(channel_id, str) else None
        website = item.get("website")
        if match is None or not isinstance(website, str):
            continue
        number = match["number"]
        if channel_id.endswith("Asia.cn") and channel_id != "CCTV4Asia.cn":
            continue
        official_live = _CCTV_PAGE.fullmatch(website)
        if official_live is not None and _route_number(official_live[1]) == int(number):
            links[number] = cctv_page(int(number)) if int(number) in _CCTV_SLUGS else website
        elif re.fullmatch(rf"https?://tv\.cctv\.com/cctv{number}(?:asia)?/", website):
            links[number] = cctv_page(int(number))
    parse_official_pages({"channels": links})
    return links


class _HttpsRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if parts.scheme != "https" or parts.username or parts.password:
            raise ValueError("Catalog redirected outside HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class CatalogUpdater:
    def __init__(self, url: str, directory: Path):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("Catalog feed must be an HTTPS URL without user credentials")
        self.url = url
        self.cache = directory / "official-pages-cache.json"
        self.opener = urllib.request.build_opener(_HttpsRedirects())

    def _snapshot(self) -> dict:
        try:
            data = json.loads(self.cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) and data.get("feed") == self.url else {}

    def cached_pages(self) -> dict[int, str]:
        try:
            return parse_official_pages(self._snapshot())
        except ValueError:
            return {}

    def refresh(self) -> dict[int, str]:
        snapshot = self._snapshot()
        checked = snapshot.get("checked_at", 0)
        now = time.time()
        interval = _REFRESH_SECONDS if snapshot.get("refresh_succeeded") else _RETRY_SECONDS
        if isinstance(checked, (int, float)) and 0 <= now - checked < interval:
            return self.cached_pages()
        snapshot.update(feed=self.url, checked_at=now, refresh_succeeded=False)
        try:
            metadata_feed = self.url == DEFAULT_CATALOG_URL
            limit = _METADATA_MAX_BYTES if metadata_feed else _MAX_BYTES
            request = urllib.request.Request(self.url, headers={"Accept-Encoding": "gzip"})
            with self.opener.open(request, timeout=15) as response:
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    with gzip.GzipFile(fileobj=response) as content:
                        raw = content.read(limit + 1)
                else:
                    raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("Official catalog is too large")
            payload = json.loads(raw)
            if metadata_feed:
                snapshot["channels"] = pages_from_channel_metadata(payload)
            else:
                parse_official_pages(payload)
                snapshot["channels"] = payload["channels"]
            snapshot["refresh_succeeded"] = True
        finally:
            atomic_write_json(self.cache, snapshot)
        return parse_official_pages(snapshot)
