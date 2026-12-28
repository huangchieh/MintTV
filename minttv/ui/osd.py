"""Transparent always-on-top OSD overlay window.

Using a separate frameless window above the embedded native mpv window avoids
X11 stacking problems where the video child window would otherwise hide Qt
sibling widgets.  The overlay is transparent for mouse input and never accepts
keyboard focus, so keys keep reaching the main window.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from minttv import APP_LOGO
from minttv.channels.channel import Channel
from minttv.core.settings import CHANNEL_INFO_TIMEOUT_MS
from minttv.ui.channel_menu import ChannelMenuState, paint_channel_menu
from minttv.ui.theme import HIGHLIGHT, TEXT_COLOR, make_theme


class OsdOverlay(QWidget):
    visibility_sync_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle("MintTV OSD")

        self._channel_text: str | None = None
        self._last_channel_text: str | None = None
        self._notice_text = ""
        self._volume_visible = False
        self._volume_value = 0
        self._volume_muted = False
        self._numeric_text = ""
        self._message_text = ""
        self._guide_text = ""
        self._menu_visible = False
        self._menu_state = ChannelMenuState()
        self._cover_video = False
        self._hold_frame = QPixmap()
        self._startup_logo: QIcon | None = None

        self._channel_timer = QTimer(self)
        self._channel_timer.setSingleShot(True)
        self._channel_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._channel_timer.timeout.connect(self._hide_channel_info)
        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.timeout.connect(self._hide_volume)
        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.timeout.connect(self._hide_message)
        self._notice_timer = QTimer(self, singleShot=True)
        self._notice_timer.timeout.connect(lambda: self.show_playback_notice("", 0))

    @property
    def has_content(self) -> bool:
        # The last station is retained for late buffering messages. Its name
        # alone must not keep an otherwise transparent window on screen.
        return bool(self._cover_video or self._channel_text or self._message_text
                    or self._volume_visible or self._numeric_text or self._notice_text
                    or self._menu_visible or self._guide_text)

    def _refresh(self) -> None:
        # update() alone cannot wake a hidden window. The owner also checks
        # focus, minimization and geometry before making the panel visible.
        if self.has_content != self.isVisible():
            self.visibility_sync_requested.emit()
        self.update()

    # -- public state update API ----------------------------------------
    def show_startup(self) -> None:
        # Share the existing cover so the first frame can appear immediately.
        self._startup_logo = QIcon(str(APP_LOGO))
        self.cover_video(True)

    def cover_video(self, visible: bool) -> None:
        if self._cover_video != visible:
            self._cover_video = visible
            if not visible:
                # Later switches only show the previous picture, never a splash.
                self._startup_logo = None
            self._refresh()

    def hold_frame(self, frame: QPixmap) -> None:
        self._hold_frame = frame
        self.update()

    def show_channel_info(self, text: str, timeout_ms: int = CHANNEL_INFO_TIMEOUT_MS) -> None:
        if self._last_channel_text != text:
            self._message_timer.stop()
            self._message_text = ""
        self._channel_text = self._last_channel_text = text
        self._channel_timer.stop()
        if timeout_ms > 0:
            self._channel_timer.start(int(timeout_ms))
        self._refresh()

    def _hide_channel_info(self) -> None:
        if self._channel_text is not None:
            self._channel_text = None
            self._refresh()

    def show_volume(self, volume: int, muted: bool, timeout_ms: int = 2000) -> None:
        self._volume_visible = True
        self._volume_value = max(0, min(100, int(volume)))
        self._volume_muted = bool(muted)
        self._volume_timer.stop()
        if timeout_ms > 0:
            self._volume_timer.start(int(timeout_ms))
        self._refresh()

    def _hide_volume(self) -> None:
        if self._volume_visible:
            self._volume_visible = False
            self._refresh()

    def set_numeric_input(self, text: str) -> None:
        value = text or ""
        if value != self._numeric_text:
            self._numeric_text = value
            self._refresh()

    def show_playback_notice(self, text: str, duration_ms: int) -> None:
        self._notice_timer.stop()
        self._notice_text = text
        if text and duration_ms > 0:
            self._notice_timer.start(duration_ms)
        self._refresh()

    def show_message(self, text: str, duration_ms: int = 0) -> None:
        """Show a channel status beside the label, even after its own timer expired."""
        self._message_timer.stop()
        if not text:
            if self._message_text:
                self._message_text = ""
                self._refresh()
            return
        self._message_text = text
        if duration_ms > 0:
            self._message_timer.start(int(duration_ms))
        self._refresh()

    def _hide_message(self) -> None:
        if self._message_text:
            self._message_text = ""
            self._refresh()

    def show_guide(self, text: str) -> None:
        if text != self._guide_text:
            self._guide_text = text or ""
            self._refresh()

    def hide_guide(self) -> None:
        if self._guide_text:
            self._guide_text = ""
            self._refresh()

    def show_menu(self, channels: list[Channel], selected_index: int = 0) -> None:
        self._menu_state.set_channels(channels, selected_index)
        self._menu_visible = bool(channels)
        self._refresh()

    def hide_menu(self) -> None:
        if self._menu_visible or self._menu_state.channels:
            self._menu_visible = False
            self._menu_state.set_channels([], 0)
            self._refresh()

    def set_menu_selection(self, index: int) -> None:
        self._menu_state.select(index)
        self.update()

    def clear_all(self) -> None:
        self._channel_timer.stop()
        self._volume_timer.stop()
        self._message_timer.stop()
        self._notice_timer.stop()
        self._notice_text = ""
        self._channel_text = self._last_channel_text = None
        self._volume_visible = False
        self._numeric_text = ""
        self._message_text = ""
        self._guide_text = ""
        self._menu_visible = False
        self._menu_state.set_channels([], 0)
        self._refresh()

    # -- read-only properties (tests / debugging) ------------------------
    @property
    def channel_info_visible(self) -> bool:
        return self.channel_info_text is not None

    @property
    def channel_info_text(self) -> str | None:
        return self._channel_text or (self._last_channel_text if self._message_text else None)

    @property
    def volume_visible(self) -> bool:
        return self._volume_visible

    @property
    def numeric_text(self) -> str:
        return self._numeric_text

    @property
    def message_text(self) -> str:
        return self._message_text

    @property
    def guide_text(self) -> str:
        return self._guide_text

    @property
    def menu_visible(self) -> bool:
        return self._menu_visible

    @property
    def menu_state(self) -> ChannelMenuState:
        return self._menu_state

    # -- painting --------------------------------------------------------
    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            width = self.width()
            height = self.height()
            if width <= 0 or height <= 0:
                return
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), QColor("#0C1B2B") if self._cover_video else Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            if self._cover_video and not self._hold_frame.isNull():
                size = self._hold_frame.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
                area = QRect(QPoint(0, 0), size)
                area.moveCenter(self.rect().center())
                if area != self.rect():
                    painter.fillRect(self.rect(), Qt.GlobalColor.black)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawPixmap(area, self._hold_frame)
            elif self._startup_logo is not None and not self._menu_visible and not self._guide_text:
                area = QRect(0, 0, round(width * .54), round(height * .30))
                area.moveCenter(QPoint(width // 2, round(height * .46)))
                self._startup_logo.paint(painter, area)
            theme = make_theme(width, height)

            if self._menu_visible and self._menu_state.channels:
                paint_channel_menu(painter, width, height, self._menu_state, theme)

            if self._guide_text:
                self._paint_guide(painter, width, height, theme)

            if self.channel_info_visible or self._message_text:
                self._paint_channel_info(painter, width, theme)

            if self._numeric_text:
                self._paint_numeric(painter, width, theme)

            if self._volume_visible:
                self._paint_volume(painter, width, height, theme)

            if self._notice_text:
                self._paint_message(painter, width, height, theme)
        finally:
            painter.end()

    def _paint_channel_info(self, painter: QPainter, width: int, theme) -> None:  # type: ignore[no-untyped-def]
        label = self.channel_info_text or ""
        status = self._message_text
        font = theme.font(theme.channel_font_px)
        metrics = QFontMetrics(font)
        pad_x, pad_y = theme.px(22), theme.px(12)
        x, y = theme.px(48), theme.px(44)
        if self._menu_visible and self._menu_state.channels:
            x += theme.menu_width
        gap = theme.px(40) if label and status else 0
        available = max(1, width - x - theme.px(48) - 2 * pad_x - gap)

        # Keep both parts on one strip. A long channel name can be elided,
        # but retry instructions need to remain readable on narrow screens.
        status_width = metrics.horizontalAdvance(status)
        label_limit = max(available // 2, available - status_width)
        label = metrics.elidedText(label, Qt.TextElideMode.ElideRight, label_limit)
        label_width = metrics.horizontalAdvance(label)
        # Use the same font, baseline and line height for both halves. Only
        # enable wrapping when the complete status actually exceeds the row.
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        status_flags = flags
        content_h = metrics.height()
        if status_width > available - label_width:
            status_width = max(1, available - label_width)
            status_flags |= int(Qt.TextFlag.TextWrapAnywhere)
            bounds = metrics.boundingRect(QRect(0, 0, status_width, theme.px(2000)), status_flags, status)
            content_h = max(content_h, bounds.height())
        box_w = label_width + gap + status_width + 2 * pad_x
        if self._numeric_text:
            digits = self._numeric_rect(width, theme)
            if x + box_w + theme.px(16) > digits.left():
                y = digits.bottom() + theme.px(16)
        rect = QRect(x, y, box_w, content_h + 2 * pad_y)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 155))
        painter.drawRoundedRect(rect, theme.px(8), theme.px(8))
        left, top = x + pad_x, y + pad_y
        painter.setPen(TEXT_COLOR)
        painter.setFont(font)
        painter.drawText(QRect(left, top, label_width, content_h), flags, label)
        if status:
            if gap:
                painter.fillRect(left + label_width + gap // 2, top + theme.px(6),
                                 theme.px(1), max(1, content_h - 2 * theme.px(6)), QColor(255, 255, 255, 100))
            painter.drawText(QRect(left + label_width + gap, top, status_width, content_h), status_flags, status)

    def _numeric_rect(self, width: int, theme) -> QRect:
        metrics = QFontMetrics(theme.font(theme.digits_font_px, bold=True))
        box_w = max(metrics.horizontalAdvance(self._numeric_text), metrics.height()) + theme.px(28) * 2
        box_h = metrics.height() + theme.px(10) * 2
        return QRect(width - theme.px(56) - box_w, theme.px(44), box_w, box_h)

    def _paint_numeric(self, painter: QPainter, width: int, theme) -> None:  # type: ignore[no-untyped-def]
        painter.setFont(theme.font(theme.digits_font_px, bold=True))
        text = self._numeric_text
        rect = self._numeric_rect(width, theme)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 155))
        painter.drawRoundedRect(rect, theme.px(12), theme.px(12))
        painter.setPen(TEXT_COLOR)
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)

    def _paint_volume(self, painter: QPainter, width: int, height: int, theme) -> None:  # type: ignore[no-untyped-def]
        font = theme.font(theme.osd_font_px)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        text = "已静音" if self._volume_muted else f"音量 {self._volume_value}%"
        text_w = metrics.horizontalAdvance(text)
        bar_w = theme.px(420)
        bar_h = max(6, theme.px(14))
        gap = theme.px(14)
        pad_x = theme.px(26)
        pad_y = theme.px(18)
        content_w = max(text_w, bar_w)
        box_w = content_w + pad_x * 2
        box_h = metrics.height() + gap + bar_h + pad_y * 2
        x = (width - box_w) // 2
        bottom_margin = theme.px(76)
        y = height - bottom_margin - box_h
        box = QRect(x, y, box_w, box_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 160))
        painter.drawRoundedRect(box, theme.px(12), theme.px(12))

        painter.setPen(TEXT_COLOR)
        painter.drawText(
            QRect(x, y + pad_y, box_w, metrics.height()),
            int(Qt.AlignmentFlag.AlignCenter),
            text,
        )
        bar_x = x + pad_x
        bar_y = y + pad_y + metrics.height() + gap
        track = QRect(bar_x, bar_y, bar_w, bar_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 70))
        painter.drawRoundedRect(track, bar_h / 2, bar_h / 2)
        if not self._volume_muted and self._volume_value > 0:
            fill_w = max(bar_h, int(round(bar_w * self._volume_value / 100.0)))
            fill = QRect(bar_x, bar_y, min(bar_w, fill_w), bar_h)
            painter.setBrush(HIGHLIGHT)
            painter.drawRoundedRect(fill, bar_h / 2, bar_h / 2)

    def _paint_message(self, painter: QPainter, width: int, height: int, theme) -> None:  # type: ignore[no-untyped-def]
        font = theme.font(theme.osd_font_px)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        max_text_w = min(int(width * 0.72), theme.px(1200))
        pad_x = theme.px(26)
        pad_y = theme.px(18)
        raw = self._notice_text
        bounding = metrics.boundingRect(
            QRect(0, 0, max_text_w, theme.px(2000)),
            int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
            raw,
        )
        box_w = min(max_text_w, max(bounding.width(), theme.px(120))) + pad_x * 2
        box_h = bounding.height() + pad_y * 2
        x = (width - box_w) // 2
        if self._volume_visible:
            bottom = height - theme.px(290)
        else:
            bottom = height - theme.px(130)
        y = max(theme.px(80), bottom - box_h)
        box = QRect(x, y, box_w, box_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 170))
        painter.drawRoundedRect(box, theme.px(12), theme.px(12))
        painter.setPen(TEXT_COLOR)
        painter.drawText(
            box.adjusted(pad_x, pad_y, -pad_x, -pad_y),
            int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
            raw,
        )

    def _paint_guide(self, painter: QPainter, width: int, height: int, theme) -> None:  # type: ignore[no-untyped-def]
        font = theme.font(theme.osd_font_px)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        margin = theme.px(80)
        panel_w = min(width - margin * 2, max(theme.px(760), int(width * 0.64)))
        pad_x = theme.px(44)
        pad_y = theme.px(40)
        text_w = panel_w - pad_x * 2
        bounding = metrics.boundingRect(
            QRect(0, 0, text_w, theme.px(4000)),
            int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
            self._guide_text,
        )
        panel_h = min(height - margin * 2, bounding.height() + pad_y * 2)
        panel = QRect(
            (width - panel_w) // 2,
            (height - panel_h) // 2,
            panel_w,
            panel_h,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(16, 16, 18, 236))
        painter.drawRoundedRect(panel, theme.px(18), theme.px(18))
        painter.setPen(QColor(255, 255, 255, 235))
        painter.drawText(
            panel.adjusted(pad_x, pad_y, -pad_x, -pad_y),
            int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
            self._guide_text,
        )
