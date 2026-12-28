"""M3U/M3U8 parsing and playlist import helpers.

Two file shapes are supported:

* multi-channel M3U playlists (``#EXTINF`` entries with URLs), and
* single HLS master/media playlists (``#EXT-X-*`` tags), which are treated as
  one stream and handed directly to the player.

All network access happens through ``load_playlist_text``; the parser itself is
pure so it can be unit-tested without the network.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field, replace as copy_channel
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlsplit

from minttv import __version__
from minttv.channels.channel import MAX_CHANNEL_NUMBER, Channel, is_valid_stream_url

MAX_PLAYLIST_BYTES = 5 * 1024 * 1024
USER_AGENT = f"MintTV/{__version__}"

_ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"')
_EXTINF_RE = re.compile(r"^#EXTINF:\s*(-?[0-9]+(?:\.[0-9]+)?)?\s*(.*)$", re.IGNORECASE)

# Public, widely used English names for target provincial channels.
_ENGLISH_ALIASES: dict[str, str] = {
    "hunantv": "湖南卫视",
    "sichuansatellitetv": "四川卫视",
    "sichuantv": "四川卫视",
    "sctvsatellite": "四川卫视",
    "zhejiangsatellitetv": "浙江卫视",
    "zhejiangtv": "浙江卫视",
    "jiangsusatellitetv": "江苏卫视",
    "jiangsutv": "江苏卫视",
    "beijingsatellitetv": "北京卫视",
    "beijingtv": "北京卫视",
    "dragontv": "东方卫视",
    "chongqingsatellitetv": "重庆卫视",
    "chongqingtv": "重庆卫视",
    "xizangtvchinese": "西藏卫视",
    "guangzhoutv": "广州综合",
}


class PlaylistError(ValueError):
    """Raised for unreadable or unusable playlists."""


@dataclass
class PlaylistEntry:
    name: str
    url: str
    group: str = ""
    tvg_id: str = ""
    tvg_name: str = ""
    number: int | None = None


@dataclass
class PlaylistResult:
    kind: str  # "channels" | "single_stream" | "invalid"
    entries: list[PlaylistEntry] = field(default_factory=list)
    stream_url: str | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    skipped: int = 0


@dataclass
class ImportSummary:
    added: list[str] = field(default_factory=list)
    merged: list[str] = field(default_factory=list)
    skipped: int = 0
    promoted: int = 0
    total: int = 0
    channels: list[Channel] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)

    def describe(self) -> str:
        lines = [
            f"共解析 {self.total} 条地址，新增频道 {len(self.added)} 个，为已有频道追加源 {len(self.merged)} 条。"
        ]
        if self.promoted:
            lines.append(f"已将本次导入的源设为 {self.promoted} 个频道的优先源。")
        if self.skipped:
            lines.append(f"已跳过 {self.skipped} 条重复或无效地址。")
        for item in self.added:
            lines.append(f"  新增：{item}")
        for item in self.merged:
            lines.append(f"  追加：{item}")
        for note in self.messages:
            lines.append(f"  提示：{note}")
        return "\n".join(lines)


def _split_extinf(rest: str) -> tuple[str, str]:
    """Split ``attributes,Channel Name`` respecting quoted commas."""
    in_quotes = False
    for index, char in enumerate(rest):
        if char == '"':
            in_quotes = not in_quotes
        elif char == "," and not in_quotes:
            return rest[:index], rest[index + 1 :]
    return "", rest


def _parse_extinf(line: str) -> tuple[dict[str, str], str]:
    match = _EXTINF_RE.match(line.strip())
    if not match:
        return {}, ""
    rest = match.group(2) or ""
    attrs_part, name = _split_extinf(rest)
    attrs = {key.lower(): value.strip() for key, value in _ATTR_RE.findall(attrs_part)}
    return attrs, name.strip()


def _parse_number(value: str | None) -> int | None:
    if not value:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= MAX_CHANNEL_NUMBER else None


def parse_playlist_text(
    text: str, *, source_url: str | None = None
) -> PlaylistResult:
    """Detect playlist kind and parse entries.

    * HLS manifests (containing ``#EXT-X-`` tags) → ``single_stream``.
    * ``#EXTM3U`` lists with ``#EXTINF`` entries → ``channels``.
    * Empty/unusable input → ``invalid``.
    """
    if not isinstance(text, str):
        return PlaylistResult(kind="invalid", error="播放列表内容无效")
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned:
        return PlaylistResult(kind="invalid", error="播放列表为空")

    lines = [line.strip() for line in cleaned.splitlines()]
    non_empty = [line for line in lines if line]

    # Single HLS media or master manifest: hand the whole URL to mpv as one
    # stream rather than mistaking it for a channel list.
    hls_tags = ("#EXT-X-STREAM-INF:", "#EXT-X-I-FRAME-STREAM-INF:",
                "#EXT-X-TARGETDURATION:", "#EXT-X-MEDIA-SEQUENCE:")
    has_hls_tags = non_empty[0] == "#EXTM3U" and any(
        line.startswith(hls_tags) for line in non_empty
    )
    if has_hls_tags:
        return PlaylistResult(
            kind="single_stream",
            stream_url=source_url,
            entries=[],
        )

    first = non_empty[0]
    if not first.startswith("#EXTM3U") and not first.startswith("#EXTINF"):
        # A bare single media URL is treated as one stream as well.
        if len(non_empty) == 1 and is_valid_stream_url(first):
            return PlaylistResult(kind="single_stream", stream_url=first)
        return PlaylistResult(kind="invalid", error="不是有效的 M3U 播放列表")

    entries: list[PlaylistEntry] = []
    skipped = 0
    pending_attrs: dict[str, str] | None = None
    pending_name: str = ""
    pending_group: str = ""
    bare_count = 0

    def consume_url(line: str, attrs: dict[str, str] | None, name: str) -> None:
        nonlocal bare_count, skipped
        try:
            url = urljoin(source_url, line) if source_url else line
        except ValueError:
            url = ""
        if not is_valid_stream_url(url):
            skipped += 1
            return
        attrs = attrs or {}
        final_name = name.strip()
        if not final_name:
            bare_count += 1
            final_name = attrs.get("tvg-name") or attrs.get("tvg-id") or f"频道 {bare_count}"
        group = (
            pending_group
            or attrs.get("group-title", "")
            or attrs.get("group", "")
        )
        number = _parse_number(
            attrs.get("tvg-chno")
            or attrs.get("channel-number")
            or attrs.get("tvg-num")
        )
        entries.append(
            PlaylistEntry(
                name=final_name,
                url=url,
                group=group.strip(),
                tvg_id=attrs.get("tvg-id", ""),
                tvg_name=attrs.get("tvg-name", ""),
                number=number,
            )
        )

    for line in lines:
        if not line:
            continue
        if line.startswith("#EXTINF"):
            pending_attrs, pending_name = _parse_extinf(line)
        elif line.startswith("#EXTGRP:"):
            pending_group = line.split(":", 1)[1].strip()
        elif line.startswith("#"):
            continue
        else:
            consume_url(line, pending_attrs, pending_name)
            pending_attrs, pending_name, pending_group = None, "", ""

    warnings = [f"跳过 {skipped} 条无效媒体地址"] if skipped else []
    if not entries:
        warnings.append("未找到有效的频道条目")
    return PlaylistResult(kind="channels", entries=entries, warnings=warnings, skipped=skipped)


def load_playlist_text(source: str, *, timeout: float = 10.0) -> tuple[str, str | None]:
    """Read a local path or fetch an HTTP(S) playlist.

    Returns ``(text, source_url)`` where ``source_url`` is set for remote
    playlists and ``None`` for local files.
    """
    if not isinstance(source, str) or not source.strip():
        raise PlaylistError("请提供播放列表文件或 URL")
    value = source.strip()
    if value.lower().startswith(("http://", "https://")):
        if not is_valid_stream_url(value):
            raise PlaylistError("无效的播放列表 URL")
        request = urllib.request.Request(value, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(MAX_PLAYLIST_BYTES + 1)
                final_url = response.geturl()
        except (urllib.error.URLError, OSError, ValueError) as exc:
            status = f"（HTTP {exc.code}）" if isinstance(exc, urllib.error.HTTPError) else ""
            raise PlaylistError(f"无法下载播放列表{status}") from exc
        if len(raw) > MAX_PLAYLIST_BYTES:
            raise PlaylistError("播放列表过大（超过 5 MB）")
        return raw.decode("utf-8-sig", errors="replace"), final_url
    path = Path(value).expanduser()
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_PLAYLIST_BYTES + 1)
    except OSError as exc:
        raise PlaylistError(f"无法读取播放列表文件：{exc}") from exc
    if len(data) > MAX_PLAYLIST_BYTES:
        raise PlaylistError("播放列表过大（超过 5 MB）")
    return data.decode("utf-8-sig", errors="replace"), None


def parse_playlist_source(source: str, *, timeout: float = 10.0) -> PlaylistResult:
    text, source_url = load_playlist_text(source, timeout=timeout)
    result = parse_playlist_text(text, source_url=source_url)
    if source_url and result.kind == "single_stream" and result.stream_url == source_url:
        # Keep a stable provider URL when it redirects to a short-lived HLS URL.
        result.stream_url = source.strip()
    if result.kind == "single_stream" and result.stream_url is None:
        # Local HLS manifest file: its contents are relative to the file, and
        # mpv needs the location of the manifest rather than its body.
        result.error = (
            "这是一个单一 HLS 清单文件；请使用它的 HTTP(S) 地址导入，"
            "而不是本地文件路径"
        )
    return result


# -- mapping playlist entries onto the channel catalog --------------------


_QUALITY = r"(?:2160p|1080[pi]|720p|576[pi]|480[pi]|[48]k|[hfsu]?hd|sd|高清|超清|标清|蓝光|原画)"
_CCTV_LABELS = (
    "综合", "财经", "综艺", "中文国际", "体育", "电影", "国防军事", "电视剧",
    "纪录", "科教", "戏曲", "社会与法", "新闻", "少儿", "音乐", "奥林匹克", "农业农村",
)


def _clean_name(name: str) -> str:
    value = name.strip().casefold()
    value = re.sub(rf"[（(\[【]\s*{_QUALITY}\s*[）)\]】]", "", value)
    value = re.sub(rf"(?:\s+{_QUALITY}|高清|超清|标清)\s*$", "", value)
    return re.sub(r"[\s\-_·:：,，.]+", "", value)


def _catalog_key(name: str) -> str:
    cleaned = _clean_name(name)
    match = re.fullmatch(r"cctv0*(\d{1,2})(.*)", cleaned)
    if match:
        number, suffix = int(match[1]), match[2]
        suffix = suffix.removesuffix("频道")
        if 1 <= number <= len(_CCTV_LABELS):
            if suffix in ("", "cn", _CCTV_LABELS[number - 1]):
                return f"cctv{number}"
            if number == 4 and suffix in ("中文国际（亚）", "中文国际(亚)", "中文国际亚洲"):
                return "cctv4"
    return _ENGLISH_ALIASES.get(cleaned, cleaned)


def _entry_keys(entry: PlaylistEntry) -> tuple[str, ...]:
    names = [entry.name, entry.tvg_name]
    id_base = entry.tvg_id.casefold().split("@", 1)[0].removesuffix(".cn")
    key = _catalog_key(id_base)
    # An EPG ID alone can be shared by regional variants. Use only aliases
    # for which the service is known, and preserve editions in the labels.
    if (
        key in _ENGLISH_ALIASES.values() and _clean_name(entry.name) != key
    ) or (
        re.fullmatch(r"cctv\d{1,2}", key)
        and "cctv" not in _clean_name(entry.name)
        and "cctv" not in _clean_name(entry.tvg_name)
    ):
        names.append(id_base)
    return tuple(dict.fromkeys(_catalog_key(name) for name in names if name))


def _next_free_number(used: set[int], reserved: set[int], start: int) -> int:
    for numbers in (range(start, MAX_CHANNEL_NUMBER + 1), range(1, start)):
        for number in numbers:
            if number not in used and number not in reserved:
                return number
    raise PlaylistError(f"频道号已满（1–{MAX_CHANNEL_NUMBER}），未保存本次导入")


def _stream_display_name(source: str) -> str:
    if source.lower().startswith(("http://", "https://")):
        parts = urlsplit(source)
        tail = Path(parts.path).stem if parts.path and parts.path != "/" else ""
        label = tail or parts.hostname or "网络流"
        return f"导入流 {label}"
    return f"导入流 {Path(source).stem or '流'}"


def merge_playlist_into_channels(
    existing: Iterable[Channel],
    result: PlaylistResult,
    *,
    source_location: str = "",
    target_channel: int | None = None,
    replace: bool = False,
    prefer_imported: bool = False,
) -> ImportSummary:
    """Build a new channel list by merging or replacing with a playlist."""
    channels = [copy_channel(c, sources=list(c.sources)) for c in existing]
    summary = ImportSummary(
        total=len(result.entries), skipped=result.skipped, messages=list(result.warnings)
    )

    if result.kind == "invalid":
        raise PlaylistError(result.error or "无法解析播放列表")

    if result.kind == "single_stream":
        url = result.stream_url
        if not is_valid_stream_url(url):
            raise PlaylistError(
                result.error
                or "单一 HLS 清单必须通过 HTTP(S) 地址导入，或将其所在 URL 作为播放源"
            )
        summary.total = 1
        if target_channel is not None:
            target = next((c for c in channels if c.number == target_channel), None)
            if target is None:
                raise PlaylistError(f"频道 {target_channel} 不存在")
            if url not in target.sources:
                target.sources.append(url)
                summary.merged.append(f"{target.display_label()} ← 单一 HLS 流")
            else:
                summary.skipped += 1
            if prefer_imported and target.sources[0] != url:
                target.sources.remove(url)
                target.sources.insert(0, url)
                summary.promoted = 1
            summary.channels = sorted(channels, key=lambda c: c.number)
            return summary

        name = _stream_display_name(source_location or url)
        if any(url in c.sources for c in channels):
            summary.skipped = 1
            summary.channels = sorted(channels, key=lambda c: c.number)
            return summary
        used_numbers = {c.number for c in channels}
        start = max(used_numbers, default=0) + 1
        number = _next_free_number(used_numbers, set(), start)
        new_channel = Channel(
            number=number,
            name=name,
            category="导入",
            enabled=True,
            sources=[url],
            official_page=None,
        )
        channels.append(new_channel)
        summary.added.append(new_channel.display_label())
        summary.channels = sorted(channels, key=lambda c: c.number)
        return summary

    # Multi-channel playlist.
    if not result.entries:
        detail = "；".join(result.warnings) if result.warnings else ""
        raise PlaylistError("播放列表中没有可导入的频道条目" + (f"（{detail}）" if detail else ""))

    if replace:
        channels = []
    used_numbers = {c.number for c in channels}
    reserved = {entry.number for entry in result.entries if entry.number is not None}
    next_number = max(used_numbers, default=0) + 1

    by_name: dict[str, list[Channel]] = defaultdict(list)
    for channel in channels:
        by_name[_catalog_key(channel.name)].append(channel)
    preferred: dict[int, list[str]] = defaultdict(list)

    for entry in result.entries:
        matched = None
        entry_id = entry.tvg_id.casefold()
        for key in _entry_keys(entry):
            candidates = [
                c for c in by_name[key]
                if not (entry_id and c.tvg_id and c.tvg_id.casefold() != entry_id)
                and (
                    not entry.group or not c.category or c.category in {"央视", "地方卫视", "导入"}
                    or c.category.casefold() == entry.group.casefold()
                    or (entry_id and c.tvg_id.casefold() == entry_id)
                )
            ]
            if entry.number is not None:
                matched = next((c for c in candidates if c.number == entry.number), None)
            if matched is None and len(candidates) == 1:
                candidate = candidates[0]
                has_distinct_number = (
                    entry.number is not None
                    and entry.number != candidate.number
                    and (replace or entry.number not in used_numbers)
                )
                aliases_match = (
                    candidate.category in {"央视", "地方卫视"}
                    or bool(entry_id and entry_id == candidate.tvg_id.casefold())
                )
                if not has_distinct_number or aliases_match:
                    matched = candidate
            if matched is not None:
                break
        if matched is not None:
            if entry.url in matched.sources:
                summary.skipped += 1
            else:
                matched.sources.append(entry.url)
                summary.merged.append(f"{matched.display_label()} ← {entry.name}")
            if prefer_imported and entry.url not in preferred[matched.number]:
                preferred[matched.number].append(entry.url)
            continue

        number = entry.number
        if number is None or number in used_numbers:
            number = _next_free_number(used_numbers, reserved, next_number)
        used_numbers.add(number)
        next_number = max(next_number, number + 1)
        channel = Channel(
            number=number,
            name=entry.name,
            category=entry.group or "导入",
            sources=[entry.url],
            tvg_id=entry.tvg_id,
        )
        channels.append(channel)
        by_name[_catalog_key(channel.name)].append(channel)
        if prefer_imported:
            preferred[channel.number].append(entry.url)
        summary.added.append(channel.display_label())

    for channel in channels:
        imported = preferred.get(channel.number)
        if imported:
            imported_set = set(imported)
            ordered = imported + [url for url in channel.sources if url not in imported_set]
            if ordered != channel.sources:
                channel.sources = ordered
                summary.promoted += 1
    summary.channels = sorted(channels, key=lambda c: c.number)
    return summary
