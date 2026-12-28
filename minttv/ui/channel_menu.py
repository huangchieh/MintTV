"""Channel list overlay state and painting.

The menu occupies roughly the left 30% of the screen with a dark translucent
background, white text and a blue (#1976D2) highlight.  Painting is a pure
function of the state so scrolling and visibility can be unit-tested.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter

from minttv.channels.channel import Channel
from minttv.ui.theme import HIGHLIGHT, PANEL_BG, TEXT_COLOR, Theme


@dataclass
class ChannelMenuState:
    channels: list[Channel] = field(default_factory=list)
    selected_index: int = 0
    scroll_offset: int = 0

    def set_channels(self, channels: list[Channel], selected_index: int = 0) -> None:
        self.channels = list(channels)
        if not self.channels:
            self.selected_index = 0
            self.scroll_offset = 0
            return
        self.selected_index = max(0, min(len(self.channels) - 1, selected_index))
        self.scroll_offset = 0

    def select(self, index: int) -> None:
        if not self.channels:
            self.selected_index = 0
            return
        self.selected_index = max(0, min(len(self.channels) - 1, index))

    def selected_channel(self) -> Channel | None:
        if not self.channels or not 0 <= self.selected_index < len(self.channels):
            return None
        return self.channels[self.selected_index]

    def ensure_visible(self, visible_rows: int) -> None:
        if not self.channels or visible_rows <= 0:
            self.scroll_offset = 0
            return
        if self.selected_index < self.scroll_offset:
            self.scroll_offset = self.selected_index
        elif self.selected_index >= self.scroll_offset + visible_rows:
            self.scroll_offset = self.selected_index - visible_rows + 1
        max_offset = max(0, len(self.channels) - visible_rows)
        self.scroll_offset = max(0, min(max_offset, self.scroll_offset))


def visible_row_count(height: int, theme: Theme) -> int:
    top = theme.px(34)
    bottom = theme.px(34)
    item_height = theme.menu_item_height
    return max(1, (height - top - bottom) // item_height)


def paint_channel_menu(
    painter: QPainter,
    width: int,
    height: int,
    state: ChannelMenuState,
    theme: Theme,
) -> None:
    if not state.channels:
        return
    panel_width = theme.menu_width
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    # Dark translucent panel covering the left ~30% of the screen.
    painter.fillRect(QRect(0, 0, panel_width, height), PANEL_BG)
    painter.setPen(QColor(255, 255, 255, 32))
    painter.drawLine(panel_width - 1, 0, panel_width - 1, height)

    top = theme.px(34)
    bottom = theme.px(34)
    item_height = theme.menu_item_height
    rows = visible_row_count(height, theme)
    state.ensure_visible(rows)

    side_margin = theme.px(12)
    text_pad = theme.px(24)
    font = theme.font(theme.menu_font_px)
    bold_font = theme.font(theme.menu_font_px, bold=True)
    metrics = QFontMetrics(font)

    first = state.scroll_offset
    last = min(len(state.channels), first + rows)
    for row, index in enumerate(range(first, last)):
        channel = state.channels[index]
        row_rect = QRect(
            side_margin,
            top + row * item_height + theme.px(3),
            panel_width - side_margin * 2,
            item_height - theme.px(6),
        )
        selected = index == state.selected_index
        if selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(HIGHLIGHT)
            painter.drawRoundedRect(row_rect, theme.px(8), theme.px(8))
        painter.setFont(bold_font if selected else font)
        painter.setPen(TEXT_COLOR)
        label = channel.display_label()
        text_rect = row_rect.adjusted(text_pad, 0, -text_pad, 0)
        elided = metrics.elidedText(
            label, Qt.TextElideMode.ElideRight, max(10, text_rect.width())
        )
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided,
        )

    # Slim scroll indicator when the list does not fit.
    if len(state.channels) > rows:
        track_x = panel_width - theme.px(9)
        track_y = top
        track_h = height - top - bottom
        track_w = max(3, theme.px(4))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 40))
        painter.drawRoundedRect(
            QRect(track_x, track_y, track_w, track_h), track_w / 2, track_w / 2
        )
        thumb_h = max(theme.px(28), int(track_h * rows / len(state.channels)))
        max_offset = max(1, len(state.channels) - rows)
        thumb_y = track_y + int((track_h - thumb_h) * state.scroll_offset / max_offset)
        painter.setBrush(QColor(255, 255, 255, 190))
        painter.drawRoundedRect(
            QRect(track_x, thumb_y, track_w, thumb_h), track_w / 2, track_w / 2
        )
    painter.restore()
