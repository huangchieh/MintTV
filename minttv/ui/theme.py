"""Typography, colours and scaling for the fullscreen TV interface."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QFont, QFontDatabase

FONT_FAMILY = "Noto Sans CJK SC"
FONT_FALLBACKS = (
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "PingFang SC",
    "Hiragino Sans GB",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "DengXian",
    "WenQuanYi Micro Hei",
    "Droid Sans Fallback",
    "sans-serif",
)

HIGHLIGHT_HEX = "#1976D2"
HIGHLIGHT = QColor(HIGHLIGHT_HEX)
PANEL_BG = QColor(24, 24, 24, 228)
TEXT_COLOR = QColor(255, 255, 255)
TEXT_DIM = QColor(225, 225, 225)
SHADOW_COLOR = QColor(0, 0, 0, 160)


def resolve_font_family() -> str:
    """Pick Noto Sans CJK SC when installed, otherwise a CJK fallback."""
    try:
        families = set(QFontDatabase.families())
    except Exception:
        return FONT_FAMILY
    for family in FONT_FALLBACKS[:-1]:
        if family in families:
            return family
    return FONT_FAMILY


@dataclass(frozen=True)
class Theme:
    width: int
    height: int
    font_family: str = FONT_FAMILY

    @property
    def scale(self) -> float:
        """Scale relative to the 1920x1080 design baseline."""
        if self.width <= 0 or self.height <= 0:
            return 1.0
        return max(0.5, min(4.0, min(self.width / 1920.0, self.height / 1080.0)))

    def px(self, base: float) -> int:
        return max(1, int(round(base * self.scale)))

    @property
    def menu_font_px(self) -> int:
        # 32–40 px on a 1920×1080 display, scaled with the window.
        return max(22, self.px(36))

    @property
    def osd_font_px(self) -> int:
        return max(20, self.px(32))

    @property
    def channel_font_px(self) -> int:
        return round(self.osd_font_px * 1.2)

    @property
    def digits_font_px(self) -> int:
        # Large 64–96 px numeric input at 1080p, scaled with the display.
        return max(56, self.px(84))

    @property
    def menu_item_height(self) -> int:
        return max(40, self.px(74))

    @property
    def menu_width(self) -> int:
        return max(280, int(round(self.width * 0.30)))

    def font(self, pixel_size: int, *, bold: bool = False) -> QFont:
        font = QFont(self.font_family)
        font.setPixelSize(max(8, int(pixel_size)))
        font.setBold(bold)
        font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        return font


def make_theme(width: int, height: int) -> Theme:
    return Theme(width=width, height=height, font_family=resolve_font_family())
