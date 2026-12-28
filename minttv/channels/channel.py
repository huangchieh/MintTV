"""Channel data model and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlsplit

ALLOWED_URL_SCHEMES = frozenset({"http", "https"})
MAX_CHANNEL_NUMBER = 9999


class ChannelValidationError(ValueError):
    """Raised when a channel entry does not satisfy the schema."""


def is_valid_stream_url(url: Any) -> bool:
    """Accept only http(s) media URLs (including HLS playlists)."""
    if not isinstance(url, str):
        return False
    value = url.strip()
    if not value or value != url or any(ch.isspace() for ch in value):
        return False
    if len(value) > 4096:
        return False
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        parts.port
    except ValueError:
        return False
    if parts.scheme.lower() not in ALLOWED_URL_SCHEMES:
        return False
    if not hostname:
        return False
    if any(ord(ch) < 0x20 for ch in value):
        return False
    return True


@dataclass
class Channel:
    number: int
    name: str
    category: str = ""
    enabled: bool = True
    sources: list[str] = field(default_factory=list)
    official_page: str | None = None
    tvg_id: str = ""

    def __post_init__(self) -> None:
        # Keep a normal, hashable-ish object; validation happens explicitly in
        # from_dict() so tests and imports can report precise errors.
        self.name = str(self.name).strip()

    @property
    def has_playable_source(self) -> bool:
        return self.enabled and bool(self.sources)

    def display_label(self) -> str:
        """Format ``01　CCTV-1 综合`` using an ideographic space."""
        return f"{self.number:02d}\u3000{self.name}"

    def to_dict(self) -> dict[str, Any]:
        data = {
            "number": self.number,
            "name": self.name,
            "category": self.category,
            "enabled": self.enabled,
            "sources": list(self.sources),
            "official_page": self.official_page,
        }
        if self.tvg_id:
            data["tvg_id"] = self.tvg_id
        return data

    @classmethod
    def from_dict(
        cls, raw: Mapping[str, Any], *, index: int | None = None
    ) -> "Channel":
        context = f"channel #{index + 1}" if index is not None else "channel"
        if not isinstance(raw, Mapping):
            raise ChannelValidationError(f"{context}: entry is not an object")

        number = raw.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ChannelValidationError(f"{context}: invalid number {number!r}")
        if number > MAX_CHANNEL_NUMBER:
            raise ChannelValidationError(f"{context}: number out of range")

        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ChannelValidationError(f"{context}: invalid or empty name")

        category = raw.get("category", "")
        if category is None:
            category = ""
        if not isinstance(category, str):
            raise ChannelValidationError(f"{context}: category must be a string")

        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ChannelValidationError(f"{context}: enabled must be a boolean")
        tvg_id = raw.get("tvg_id", "")
        if not isinstance(tvg_id, str):
            raise ChannelValidationError(f"{context}: tvg_id must be a string")

        raw_sources = raw.get("sources", [])
        if raw_sources is None:
            raw_sources = []
        if not isinstance(raw_sources, list):
            raise ChannelValidationError(f"{context}: sources must be a list")
        sources: list[str] = []
        for source in raw_sources:
            if not is_valid_stream_url(source):
                # Invalid URLs are skipped individually; valid sources stay.
                continue
            if source not in sources:
                sources.append(source)

        official_page = raw.get("official_page")
        if official_page is not None:
            if not isinstance(official_page, str) or not official_page.strip():
                raise ChannelValidationError(
                    f"{context}: official_page must be a URL string or null"
                )
            official_page = official_page.strip()
            try:
                parts = urlsplit(official_page)
            except ValueError as exc:
                raise ChannelValidationError(
                    f"{context}: invalid official_page"
                ) from exc
            if parts.scheme.lower() not in ALLOWED_URL_SCHEMES or not parts.netloc:
                raise ChannelValidationError(f"{context}: invalid official_page")

        return cls(
            number=number,
            name=name.strip(),
            category=category.strip(),
            enabled=enabled,
            sources=sources,
            official_page=official_page,
            tvg_id=tvg_id.strip(),
        )


def format_channel_info(channel: Channel) -> str:
    return channel.display_label()
