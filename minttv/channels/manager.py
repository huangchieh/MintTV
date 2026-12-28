"""Channel manager: loading, validation, ordering, lookup and cycling."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Iterable

from minttv.channels.channel import Channel, ChannelValidationError
from minttv.channels.official_catalog import cctv_page
from minttv.channels.regional_pages import REGIONAL_PAGES
from minttv.core.settings import CATALOG_VERSION, backup_corrupt_file, read_json_object

logger = logging.getLogger("minttv.channels")


def parse_channels_payload(
    data: Any, log: logging.Logger | None = None
) -> tuple[list[Channel], list[str]]:
    """Validate a ``{"channels": [...]}`` payload.

    Invalid entries are skipped individually so one malformed channel never
    discards the rest of the list.  Duplicate channel numbers keep the first
    occurrence.  Result is sorted by channel number.
    """
    log = log or logger
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("channels"), list):
        errors.append("根对象必须包含 channels 数组")
        return [], errors
    channels: list[Channel] = []
    seen_numbers: set[int] = set()
    for index, raw in enumerate(data["channels"]):
        try:
            channel = Channel.from_dict(raw, index=index)
        except ChannelValidationError as exc:
            message = str(exc)
            errors.append(message)
            log.warning("Skipping invalid channel: %s", message)
            continue
        if channel.number in seen_numbers:
            message = f"重复的频道编号 {channel.number}：已忽略 {channel.name}"
            errors.append(message)
            log.warning("Skipping duplicate channel: %s", message)
            continue
        seen_numbers.add(channel.number)
        channels.append(channel)
    channels.sort(key=lambda c: c.number)
    return channels, errors


# Only retire the former built-in number/name pairs. A number that the
# household reused for another channel still belongs to that channel.
_RETIRED_IN_V4 = {
    39: "康巴卫视",
    40: "广安新闻综合",
    41: "广安公共频道",
    42: "营山电视台",
    43: "泸县新闻综合",
    44: "沐川综合频道",
    45: "甘孜综合频道",
    46: "黑水新闻综合",
    47: "金川新闻综合",
    48: "金川乡村频道",
    49: "松潘新闻综合",
    50: "楚雄新闻",
    53: "西藏藏语卫视",
    64: "吉林都市",
    65: "吉林生活",
}
_RETIRED_IN_V5 = {35: "成都都市生活", 67: "吉林乡村"}
_RETIRED_IN_V6 = {26: "重庆卫视"}


def parse_installed_channels(data, default_path, log):
    channels, errors = parse_channels_payload(data, log)
    # Original installations have an unversioned copy of the starter
    # lineup. Augment it in memory only. A custom or replaced list stays
    # independent, and a disabled station still reserves its slot.
    version = data.get("catalog_version", 1) if isinstance(data, dict) else None
    if default_path and version in (1, 2, 3):
        channels = [c for c in channels if _RETIRED_IN_V4.get(c.number) != c.name]
    if default_path and version in (1, 2, 3, 4):
        channels = [c for c in channels if _RETIRED_IN_V5.get(c.number) != c.name]
    if default_path and version in (1, 2, 3, 4, 5):
        channels = [c for c in channels if _RETIRED_IN_V6.get(c.number) != c.name]
    if default_path and version in (1, 2) and not errors:
        names = {c.number: c.name for c in channels}
        anchors = {1: "CCTV-1 综合", 13: "CCTV-13 新闻", 20: "四川卫视", 21: "湖南卫视"}
        if all(names.get(n) == name for n, name in anchors.items()):
            package, valid = read_json_object(default_path, log)
            if valid and package.get("catalog_version") == CATALOG_VERSION:
                defaults, _ = parse_channels_payload(package, log)
                sources = {url for c in channels for url in c.sources}
                pages = {c.official_page for c in channels if c.official_page}
                # Don't resurrect stations a v2 user deliberately removed.
                for c in defaults:
                    added_in_v2 = version == 1 and (c.number == 27 or c.number >= 40)
                    added_in_v3 = c.number == 28 or 33 <= c.number <= 38
                    if (added_in_v2 or added_in_v3) and (
                        c.number not in names and c.name not in names.values()
                        and c.official_page not in pages and sources.isdisjoint(c.sources)
                    ):
                        channels.append(c)
                channels.sort(key=lambda c: c.number)
    return channels, errors


def load_channels_file(
    path: str | Path,
    *,
    default_path: str | Path | None = None,
    logger: logging.Logger | None = None,
) -> tuple[list[Channel], list[str]]:
    """Load channels from disk, backing up a corrupt file and restoring defaults."""
    log = logger or globals()["logger"]
    target = Path(path)
    data, ok = read_json_object(target, log)
    if ok:
        return parse_installed_channels(data, default_path, log)

    if target.exists():
        backup_corrupt_file(target, log)
        restore: Any = {"channels": []}
        if default_path is not None and Path(default_path).exists():
            try:
                restore = json.loads(Path(default_path).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("Could not read default channels %s: %s", default_path, exc)
        from minttv.core.settings import atomic_write_json

        try:
            atomic_write_json(target, restore)
        except OSError as exc:  # pragma: no cover
            log.error("Could not restore default channels: %s", exc)
        channels, errors = parse_channels_payload(restore, log)
        return channels, ["频道配置已损坏，已备份并恢复默认配置"] + errors

    return [], []


class ChannelManager:
    def __init__(
        self, channels: Iterable[Channel] | None = None, logger: logging.Logger | None = None,
        *, official_pages: dict[int, str] | None = None,
    ) -> None:
        self.logger = logger or globals()["logger"]
        self._channels: list[Channel] = sorted(
            list(channels or []), key=lambda c: c.number
        )
        self._by_number: dict[int, Channel] = {c.number: c for c in self._channels}
        self.current_number: int | None = None
        self.previous_number: int | None = None
        self.official_pages = dict(official_pages or {})
        self._skip_until: dict[int, float] = {}

    def official_url(self, channel: Channel) -> str | None:
        # Do not attach an official channel to a repurposed channel number.
        url = self.official_pages.get(channel.number)
        if channel.number in REGIONAL_PAGES:
            page = REGIONAL_PAGES[channel.number]
            # Original installations have a named placeholder with no page.
            if (channel.enabled and channel.name == page.name and url == page.url
                    and channel.official_page in (None, page.url)):
                return url
            return None
        if channel.enabled and (
            channel.name.startswith(f"CCTV-{channel.number} ")
            or channel.name == f"CCTV-{channel.number}"
            or channel.official_page in (cctv_page(channel.number),
                                         f"https://tv.cctv.com/live/cctv{channel.number}/")
        ):
            return url
        return None

    def is_tunable(self, channel: Channel) -> bool:
        return channel.has_playable_source or self.official_url(channel) is not None

    # -- basic accessors -------------------------------------------------
    @property
    def channels(self) -> list[Channel]:
        return list(self._channels)

    def __len__(self) -> int:
        return len(self._channels)

    def get(self, number: int) -> Channel | None:
        return self._by_number.get(number)

    def find(self, number: int) -> Channel | None:
        return self.get(number)

    def playable_channels(self) -> list[Channel]:
        return [c for c in self._channels if self.is_tunable(c)]

    def has_playable_channels(self) -> bool:
        return any(self.is_tunable(c) for c in self._channels)

    def replace_channels(self, channels: Iterable[Channel]) -> None:
        unique: dict[int, Channel] = {}
        for channel in sorted(channels, key=lambda c: c.number):
            unique.setdefault(channel.number, channel)
        self._channels = sorted(unique.values(), key=lambda c: c.number)
        self._by_number = {c.number: c for c in self._channels}
        self._skip_until.clear()

    # -- navigation ------------------------------------------------------
    def set_current(self, number: int | None) -> None:
        self.current_number = number

    def temporarily_skip(self, number: int) -> None:
        """Avoid known failed routes while surfing, retaining manual selection."""
        self._skip_until[number] = time.monotonic() + 30

    def _cycle_candidates(self):
        channels = self.playable_channels()
        now = time.monotonic()
        return [c for c in channels if self._skip_until.get(c.number, 0) <= now] or channels

    def next_playable(self, base_number: int | None) -> Channel | None:
        """Next playable channel (ascending, wrapping, skipping gaps)."""
        playable = self._cycle_candidates()
        if not playable:
            return None
        if base_number is None:
            return playable[0]
        for channel in playable:
            if channel.number > base_number:
                return channel
        return playable[0]

    def previous_playable(self, base_number: int | None) -> Channel | None:
        """Previous playable channel (descending, wrapping, skipping gaps)."""
        playable = self._cycle_candidates()
        if not playable:
            return None
        if base_number is None:
            return playable[-1]
        for channel in reversed(playable):
            if channel.number < base_number:
                return channel
        return playable[-1]

    def first_playable(self) -> Channel | None:
        playable = self.playable_channels()
        return playable[0] if playable else None

    def last_playable(self) -> Channel | None:
        playable = self.playable_channels()
        return playable[-1] if playable else None

    # -- history ---------------------------------------------------------
    def commit_success(self, channel: Channel) -> None:
        """Record a channel only after its first frame actually played."""
        self._skip_until.pop(channel.number, None)
        old = self.current_number
        if old is not None and old != channel.number:
            self.previous_number = old
        elif old == channel.number:
            # Reloads of the same channel do not disturb the previous channel.
            pass
        elif old is None:
            # First successful channel keeps any previous value untouched.
            pass
        if self.previous_number == channel.number:
            self.previous_number = old if old != channel.number else None
        self.current_number = channel.number
