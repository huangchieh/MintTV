import logging

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QImage, QKeyEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from minttv import APP_ICON
from minttv.channels.channel import Channel
from minttv.core.settings import DEFAULT_KEYBINDINGS, Settings
from minttv.ui.channel_menu import ChannelMenuState, paint_channel_menu, visible_row_count
from minttv.ui.main_window import MainWindow
from minttv.ui.osd import OsdOverlay
from minttv.ui.theme import HIGHLIGHT_HEX, make_theme
from tests.helpers import build_controller, channel, quiet_logger


@pytest.mark.parametrize("size", [16, 32, 64, 128])
def test_desktop_icon_keeps_play_symbol_and_orange_frame(qt_app, size):
    image = QIcon(str(APP_ICON)).pixmap(size, size).toImage()
    assert not image.isNull()
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(image.width() // 2, image.height() // 2) == QColor("white")
    rim = image.pixelColor(image.width() // 2, int(image.height() * .27))
    assert rim.red() > 215 and 90 < rim.green() < 200 and rim.blue() < 90


@pytest.mark.parametrize("width,height", [(640, 360), (1366, 768), (1920, 1080), (3840, 2160)])
def test_logo_only_covers_initial_wait(qt_app, width, height):
    overlay = OsdOverlay()
    overlay.resize(width, height)

    def has_orange():
        image = overlay.grab().toImage()
        y = round(image.height() * .46)
        for x in range(image.width() // 4, image.width() * 3 // 4):
            color = image.pixelColor(x, y)
            if color.red() > 220 and 60 < color.green() < 200 and color.blue() < 90:
                return True
        return False

    overlay.show_startup()
    assert has_orange()
    overlay.show_menu([channel(1), channel(13)])
    assert not has_orange()
    overlay.hide_menu()
    assert has_orange()
    overlay.cover_video(False)
    assert overlay.grab().toImage().pixelColor(width // 2, height // 2).alpha() == 0
    overlay.cover_video(True)
    assert not has_orange()
    overlay.close()


def test_theme_scaling_and_typography():
    t1080 = make_theme(1920, 1080)
    assert t1080.scale == 1.0
    assert t1080.menu_font_px == 36
    assert t1080.osd_font_px == 32
    assert t1080.channel_font_px == 38
    assert t1080.digits_font_px == 84
    assert t1080.menu_width == 576  # ~30%
    assert HIGHLIGHT_HEX == "#1976D2"
    t768 = make_theme(1366, 768)
    assert t768.scale < 1.0
    assert t768.menu_font_px < t1080.menu_font_px
    assert t768.menu_width == int(round(1366 * 0.30))
    t2160 = make_theme(3840, 2160)
    assert t2160.scale == 2.0
    assert t2160.menu_font_px == t1080.menu_font_px * 2
    assert t2160.digits_font_px == t1080.digits_font_px * 2


def test_channel_menu_state_scrolls_to_selection():
    channels = [Channel(n, f"频道{n}", sources=["https://e.test/a.m3u8"]) for n in range(1, 31)]
    state = ChannelMenuState()
    state.set_channels(channels, 0)
    assert state.selected_index == 0
    assert state.scroll_offset == 0
    theme = make_theme(1920, 1080)
    rows = visible_row_count(1080, theme)
    assert rows >= 10
    state.select(25)
    state.ensure_visible(rows)
    assert state.scroll_offset <= 25 < state.scroll_offset + rows
    # Scrolling backwards and clamping.
    state.select(0)
    state.ensure_visible(rows)
    assert state.scroll_offset == 0
    state.select(999)
    assert state.selected_index == 29
    state.ensure_visible(rows)
    assert state.scroll_offset == 30 - rows


def test_channel_menu_paints_dark_panel_and_blue_highlight():
    channels = [Channel(n, f"CCTV 频道{n}", sources=["https://e.test/a.m3u8"]) for n in range(1, 31)]
    width, height = 1920, 1080
    theme = make_theme(width, height)
    state = ChannelMenuState()
    state.set_channels(channels, 20)
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    paint_channel_menu(painter, width, height, state, theme)
    painter.end()
    # Panel background is dark and translucent.
    panel_color = QColor(image.pixel(20, 20))
    assert panel_color.alpha() > 150
    assert panel_color.red() < 80
    assert panel_color.blue() < 80
    # Selected row is highlighted with #1976D2 and visible on screen.
    rows = visible_row_count(height, theme)
    assert state.scroll_offset <= 20 < state.scroll_offset + rows
    display_row = 20 - state.scroll_offset
    row_y = theme.px(34) + display_row * theme.menu_item_height + theme.menu_item_height // 2
    highlight = QColor(image.pixel(theme.menu_width - 30, row_y))
    assert highlight.alpha() > 200
    assert abs(highlight.red() - 0x19) < 25
    assert abs(highlight.green() - 0x76) < 25
    assert abs(highlight.blue() - 0xD2) < 25
    # Non-selected row area is not blue.
    other_y = theme.px(34) + ((display_row + 1) % rows) * theme.menu_item_height + theme.menu_item_height // 2
    other = QColor(image.pixel(theme.menu_width - 30, other_y))
    assert not (other.blue() > 150 and other.red() < 80)


@pytest.mark.parametrize("width,height,original,expected", [
    (1280, 720, 21, 25), (1920, 1080, 32, 38), (2560, 1600, 43, 52), (3840, 2160, 64, 77),
])
def test_channel_label_size_and_duration(qt_app, width, height, original, expected):
    theme = make_theme(width, height)
    assert theme.osd_font_px == original
    assert theme.channel_font_px == expected
    overlay = OsdOverlay()
    overlay.resize(width, height)
    overlay.show_channel_info("13　CCTV-13 新闻")
    assert overlay._channel_timer.interval() == 15000
    assert overlay._channel_timer.timerType() == Qt.TimerType.PreciseTimer
    image = overlay.grab().toImage()
    margin = theme.px(48)
    assert image.pixelColor(margin, theme.px(72)).alpha() in range(130, 190)
    # The background height follows the font actually used by the channel painter.
    bottom = theme.px(44) + QFontMetrics(theme.font(expected)).height() + 2 * theme.px(12)
    assert image.pixelColor(margin * 2, bottom - 1).alpha() > 0
    assert image.pixelColor(margin * 2, bottom).alpha() == 0
    # Rendered white text covers a full-size glyph, while the top margin is clear.
    assert image.pixelColor(margin, 0).alpha() == 0
    bright = [y for y in range(theme.px(44), theme.px(190))
              if 255 in image.constBits()[y * image.bytesPerLine() + 4 * margin:
                                        y * image.bytesPerLine() + 4 * (width // 2):4]]
    assert expected * .75 < max(bright) - min(bright) < expected * 1.25
    overlay.set_numeric_input("123")
    overlay.show_channel_info("20　四川卫视" * 20)
    digits = overlay._numeric_rect(width, theme)
    image = overlay.grab().toImage()
    assert image.pixelColor(margin * 2, digits.center().y()).alpha() == 0
    assert image.pixelColor(margin * 2, digits.bottom() + theme.px(30)).alpha() > 0
    overlay.close()


@pytest.mark.parametrize("width,height", [(1280, 720), (1920, 1080), (2560, 1600), (3840, 2160)])
def test_tuning_status_shares_label_row_without_moving_other_controls(qt_app, width, height):
    overlay = OsdOverlay()
    overlay.resize(width, height)
    theme = make_theme(width, height)
    overlay.show_channel_info("20　四川卫视")
    overlay.set_numeric_input("13")
    overlay.show_volume(55, False)
    baseline = overlay.grab().toImage()
    digits = overlay._numeric_rect(width, theme)
    lower_half = QRect(0, height // 2, width, height // 2)
    row = theme.px(80)
    edge = next(x for x in range(width // 2, 0, -1) if baseline.pixelColor(x, row).alpha())
    assert edge < width // 3
    def label_bounds(frame):
        # Qt can cache antialiased edges differently between repaints.
        # Compare the actual extent of the white text, not the grey edges.
        image = frame.copy(0, 0, edge - theme.px(10), theme.px(150))
        rows = [y for y in range(image.height())
                if 255 in image.constBits()[y * image.bytesPerLine():(y + 1) * image.bytesPerLine():4]]
        return min(rows), max(rows)

    expected = label_bounds(baseline)
    for text in ("正在换台…", "缓冲中…", "正在重连…", "主源失败，正在尝试备用源…", "39 台不存在"):
        overlay.show_message(text)
        frame = overlay.grab().toImage()
        assert frame.copy(digits) == baseline.copy(digits)
        assert frame.copy(lower_half) == baseline.copy(lower_half)
        assert all(abs(y - old) <= 1 for y, old in zip(label_bounds(frame), expected))
        # No gap between the two dark panels and white glyphs right of the original edge.
        assert frame.pixelColor(edge + 1, row).alpha() >= 150
        strip = frame.copy(edge + theme.px(10), theme.px(44), width // 3, theme.px(80))
        assert 255 in strip.constBits()[::4]
    overlay.show_playback_notice("已暂停", 1000)
    paused = overlay.grab().toImage()
    assert paused.copy(lower_half) != baseline.copy(lower_half)
    assert overlay.message_text == "39 台不存在"
    overlay.close()


@pytest.mark.parametrize("width,height", [(1280, 720), (1920, 1080), (2560, 1600), (3840, 2160)])
def test_channel_label_and_status_render_identical_glyphs_on_same_baseline(qt_app, width, height):
    overlay = OsdOverlay()
    overlay.resize(width, height)
    theme = make_theme(width, height)
    text = "正在换台…"
    overlay.show_channel_info(text)
    overlay.show_message(text)
    image = overlay.grab().toImage()
    metrics = QFontMetrics(theme.font(theme.channel_font_px))
    left, top = theme.px(48) + theme.px(22), theme.px(44) + theme.px(12)
    span = metrics.horizontalAdvance(text)
    label = image.copy(left, top, span, metrics.height())
    status = image.copy(left + span + theme.px(40), top, span, metrics.height())
    assert 255 in label.constBits()[::4]
    assert status == label
    overlay.close()


def test_late_channel_status_and_repeated_switches_do_not_leave_old_text(qt_app):
    overlay = OsdOverlay()
    overlay.show_channel_info("20　四川卫视", 30)
    QTest.qWait(70)
    assert not overlay.channel_info_visible
    overlay.show_message("缓冲中…")
    assert overlay.channel_info_text == "20　四川卫视"
    overlay.show_message("")
    assert not overlay.channel_info_visible
    overlay.show_message("39 台不存在", 30)
    assert overlay.channel_info_text == "20　四川卫视"
    QTest.qWait(70)
    assert not overlay.channel_info_visible and not overlay.message_text
    overlay.show_message("正在重连…", 30)
    overlay.show_channel_info("21　湖南卫视")
    assert not overlay.message_text and not overlay._message_timer.isActive()
    overlay.show_message("正在换台…")
    QTest.qWait(70)
    assert overlay.channel_info_text == "21　湖南卫视" and overlay.message_text == "正在换台…"
    overlay.clear_all()
    overlay.show_message("暂无频道信息", 30)
    assert not overlay.channel_info_visible
    overlay.close()


def test_channel_label_restarts_on_picture_and_info_key(qt_app, tmp_path):
    channels = [channel(n) for n in (1, 2, 3)]
    ctl, player, clock, _, _ = build_controller(
        tmp_path, channels, settings=Settings(fullscreen=False, osd_timeout_ms=30, channel_info_timeout_ms=155)
    )
    window = MainWindow(ctl.settings, DEFAULT_KEYBINDINGS, quiet_logger())
    window.attach_controller(ctl)
    overlay = window.overlay
    ctl.start()
    assert overlay.channel_info_text == channels[0].display_label()
    assert overlay.message_text == "正在加载…"
    QTest.keyClick(window, Qt.Key.Key_Down)
    QTest.keyClick(window, Qt.Key.Key_Down)
    clock.advance(200)
    assert overlay.channel_info_text == channels[2].display_label()
    QTest.qWait(190)
    assert overlay.channel_info_text == channels[2].display_label()
    player.start_playing()
    assert not overlay.message_text
    QTest.qWait(105)
    assert overlay.channel_info_text == channels[2].display_label()
    QTest.qWait(125)
    assert not overlay.channel_info_visible
    QTest.keyClick(window, Qt.Key.Key_I)
    assert overlay.channel_info_text == channels[2].display_label()
    assert overlay._channel_timer.interval() == 155
    QTest.keyClick(window, Qt.Key.Key_Right)
    assert overlay._volume_timer.interval() == 2000
    window.close()


def test_overlay_osd_timeouts_and_state(qt_app):
    overlay = OsdOverlay()
    assert not overlay.channel_info_visible
    overlay.show_channel_info("01\u3000CCTV-1 综合", 30)
    assert overlay.channel_info_visible
    assert overlay.channel_info_text == "01\u3000CCTV-1 综合"
    QTest.qWait(70)
    assert not overlay.channel_info_visible
    overlay.show_volume(60, False, 30)
    assert overlay.volume_visible
    QTest.qWait(70)
    assert not overlay.volume_visible
    overlay.show_volume(0, True, 1000)
    overlay.set_numeric_input("13")
    assert overlay.numeric_text == "13"
    overlay.set_numeric_input("")
    assert overlay.numeric_text == ""
    overlay.show_message("该频道不存在", 30)
    assert overlay.message_text == "该频道不存在"
    QTest.qWait(70)
    assert overlay.message_text == ""
    # Persistent status remains until explicitly cleared/replaced.
    overlay.show_message("频道暂不可用，按 R 重试或按上下键换台", 0)
    QTest.qWait(80)
    assert overlay.message_text.startswith("频道暂不可用")
    overlay.show_message("", 0)
    assert overlay.message_text == ""
    overlay.show_guide("guide text")
    assert overlay.guide_text == "guide text"
    overlay.hide_guide()
    assert overlay.guide_text == ""
    overlay.clear_all()
    assert not overlay.volume_visible and not overlay.menu_visible
    overlay.close()


def test_overlay_renders_all_elements_offscreen(qt_app):
    overlay = OsdOverlay()
    overlay.resize(1280, 720)
    channels = [channel(n) for n in (1, 5, 8, 20)]
    overlay.show_menu(channels, 2)
    overlay.set_menu_selection(1)
    assert overlay.menu_visible
    assert overlay.menu_state.selected_index == 1
    overlay.show_channel_info("05\u3000测试频道5", 5000)
    overlay.show_volume(60, False, 5000)
    overlay.set_numeric_input("20")
    overlay.show_message("缓冲中…", 0)
    image = QImage(1280, 720, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        overlay.render(painter, QPoint(0, 0))
    finally:
        painter.end()
    # Something was painted: menu panel and OSD text/boxes make pixels visible.
    non_transparent = sum(
        1
        for y in range(0, 720, 40)
        for x in range(0, 1280, 40)
        if QColor(image.pixel(x, y)).alpha() > 0
    )
    assert non_transparent > 20
    overlay.hide_menu()
    assert not overlay.menu_visible
    overlay.clear_all()
    overlay.close()


@pytest.mark.parametrize(
    "width,height", [(1366, 768), (1920, 1080), (3840, 2160)]
)
def test_overlay_renders_at_target_resolutions(qt_app, width, height):
    overlay = OsdOverlay()
    overlay.resize(width, height)
    channels = [Channel(n, f"测试频道{n}", sources=["https://e.test/a.m3u8"]) for n in range(1, 31)]
    overlay.show_menu(channels, 25)
    overlay.show_channel_info("25\u3000测试频道25", 5000)
    overlay.show_volume(60, False, 5000)
    overlay.set_numeric_input("25")
    overlay.show_message("缓冲中…", 0)
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        overlay.render(painter, QPoint(0, 0))
    finally:
        painter.end()
    theme = make_theme(width, height)
    assert theme.menu_width == int(round(width * 0.30))
    rows = visible_row_count(height, theme)
    assert overlay.menu_state.scroll_offset <= 25 < overlay.menu_state.scroll_offset + rows
    # All elements fit inside the target surface.
    assert theme.menu_width < width and theme.digits_font_px < height
    non_transparent = sum(
        1
        for y in range(0, height, max(1, height // 24))
        for x in range(0, width, max(1, width // 32))
        if QColor(image.pixel(x, y)).alpha() > 0
    )
    assert non_transparent > 20
    overlay.clear_all()
    overlay.close()


def test_main_window_keyboard_forwarding_and_shutdown(qt_app, tmp_path):
    channels = [channel(1), channel(2), channel(20)]
    settings = Settings(fullscreen=False, volume=50)
    controller, player, clock, store, rec = build_controller(
        tmp_path, channels, settings=settings
    )
    window = MainWindow(controller.settings, DEFAULT_KEYBINDINGS, quiet_logger())
    window.attach_controller(controller)
    window.show_initial()
    assert window.video_widget_id() != 0
    controller.start()
    player.start_playing()
    QTest.qWait(20)
    assert window.overlay.isVisible()
    assert window.isFullScreen()
    assert window.overlay.geometry() == window.screen().geometry()

    def send_key(key, text="", modifiers=Qt.KeyboardModifier.NoModifier, autorep=False):
        event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text, autorep, 1)
        window.keyPressEvent(event)

    # Volume Right -> 51 and OSD visible.
    send_key(Qt.Key.Key_Right)
    assert controller.settings.volume == 51
    assert window.overlay.volume_visible
    # Numeric direct input + Enter selects channel 20.
    send_key(Qt.Key.Key_2, "2")
    send_key(Qt.Key.Key_0, "0")
    assert controller.numeric_digits == "20"
    assert window.overlay.numeric_text == "20"
    send_key(Qt.Key.Key_Return, "\r")
    assert player.loads[-1][0].endswith("/20.m3u8")
    player.start_playing()
    assert controller.current_channel.number == 20
    # Channel info OSD text uses the Chinese display label.
    assert window.overlay.channel_info_visible
    # Auto-repeat digits are ignored.
    send_key(Qt.Key.Key_3, "3", autorep=True)
    assert controller.numeric_digits == ""
    # Enter opens menu, Down/Up move highlight, and Enter confirms.
    send_key(Qt.Key.Key_Return, "\r")
    assert controller.menu_open and window.overlay.menu_visible
    assert controller.menu_index == 2  # positioned at current channel 20
    send_key(Qt.Key.Key_Up)
    assert controller.menu_index == 1
    send_key(Qt.Key.Key_Down)
    assert controller.menu_index == 2
    send_key(Qt.Key.Key_Return)
    assert not controller.menu_open and not window.overlay.menu_visible
    # Mute and Ctrl+Q (closes window and shuts down).
    send_key(Qt.Key.Key_M, "m")
    assert controller.settings.muted is True
    send_key(Qt.Key.Key_Q, "\x11", Qt.KeyboardModifier.ControlModifier)
    QTest.qWait(20)
    assert not window.isVisible()
    assert player.released is True
    assert controller._shutdown is True


@pytest.mark.parametrize("state", ["loading", "playing", "menu", "digits", "both"])
def test_escape_cancels_input_before_restoring_window_without_reloading(qt_app, tmp_path, state):
    controller, player, clock, store, rec = build_controller(tmp_path, [channel(1), channel(13)])
    store.keybindings_path.write_text('{"Escape":"quit","F":"fullscreen"}')
    window = MainWindow(controller.settings, store.load_keybindings(), quiet_logger())
    window.attach_controller(controller)
    window.show_initial()
    controller.start()
    try:
        if state != "loading":
            player.start_playing()
        QTest.keyClick(window, Qt.Key.Key_F)
        assert window.isFullScreen()
        if state in ("menu", "both"):
            QTest.keyClick(window, Qt.Key.Key_Return)
            assert controller.menu_open
        if state in ("digits", "both"):
            QTest.keyClick(window, Qt.Key.Key_1)
            QTest.keyClick(window, Qt.Key.Key_3)
            assert controller.numeric_digits == "13"
        original = list(player.loads)
        if state in ("menu", "digits", "both"):
            QTest.keyClick(window, Qt.Key.Key_Escape)
            assert not controller.menu_open and not controller.numeric_digits
            assert not window.overlay.menu_visible and not window.overlay.numeric_text
            window.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                           Qt.KeyboardModifier.NoModifier, "", True, 1))
            assert window.isFullScreen()
            clock.advance(controller.settings.numeric_input_timeout_ms + 1)
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert not window.isFullScreen() and not window.isMaximized()
        bounds = window.geometry()
        assert window.screen().availableGeometry().contains(bounds)
        assert window.cursor().shape() == Qt.CursorShape.ArrowCursor
        # Holding the first Esc across the window transition must not quit.
        window.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                       Qt.KeyboardModifier.NoModifier, "", True, 1))
        QTest.qWait(70)
        assert rec.quit == 0 and not player.released and player.loads == original
        assert window.isVisible() and window.overlay.isVisible()
        assert window.geometry() == bounds and window.overlay.geometry() == bounds
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert not window.isVisible() and not window.overlay.isVisible()
        assert player.released and controller._shutdown and clock.pending() == 0
        assert store.load_settings().last_channel == 1
    finally:
        window.close()
    assert player.released and clock.pending() == 0


@pytest.mark.parametrize("keys", [(), (Qt.Key.Key_Return,), (Qt.Key.Key_1,),
                                  (Qt.Key.Key_Return, Qt.Key.Key_1)])
def test_windowed_escape_cancels_pending_input_then_saves_and_closes(qt_app, tmp_path, keys):
    ctl, player, clock, store, _ = build_controller(
        tmp_path, [channel(1), channel(13)], background_saves=True,
    )
    window = MainWindow(ctl.settings, store.load_keybindings(), quiet_logger())
    window.attach_controller(ctl)
    window.show_initial()
    ctl.start()
    try:
        player.start_playing()
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert window.isVisible() and not window.isFullScreen()
        if keys:
            for key in keys:
                QTest.keyClick(window, key)
            assert ctl.menu_open or ctl.numeric_digits
            QTest.keyClick(window, Qt.Key.Key_Escape)
            clock.advance(ctl.settings.numeric_input_timeout_ms + 1)
            assert not ctl.menu_open and not ctl.numeric_digits
            assert window.isVisible() and not window.isFullScreen() and not player.released
            QTest.keyClick(window, Qt.Key.Key_Right)
            QTest.keyClick(window, Qt.Key.Key_M)
        # No double-tap timer. Both very fast taps and a later press work.
        QTest.keyClick(window, Qt.Key.Key_Escape)
        assert player.released and not window.isVisible() and clock.pending() == 0
        saved = store.load_settings()
        assert saved.fullscreen and saved.last_channel == 1
        assert saved.muted == bool(keys) and saved.volume == (51 if keys else 50)
    finally:
        window.close()


def test_maximize_and_restore_round_trip_preserves_custom_geometry(qt_app):
    window = MainWindow(Settings(), DEFAULT_KEYBINDINGS)
    window.show_initial()
    try:
        QTest.keyClick(window, Qt.Key.Key_Escape)
        area = window.screen().availableGeometry()
        custom = QRect(area.x() + 44, area.y() + 61, area.width() // 2, area.height() // 2)
        window.setGeometry(custom)
        QTest.qWait(90)
        for _ in range(3):
            window.showMaximized()
            QTest.qWait(60)
            assert window.isFullScreen() and window.overlay.geometry() == window.screen().geometry()
            assert window.video_container.cursor().shape() == Qt.CursorShape.BlankCursor
            QTest.keyClick(window, Qt.Key.Key_Escape)
            QTest.qWait(80)
            assert window.geometry() == custom and window.overlay.geometry() == custom
            assert not window.isFullScreen() and not window.isMaximized()
            assert window.video_container.cursor().shape() == Qt.CursorShape.ArrowCursor
        window.showMinimized()
        qt_app.processEvents()
        assert not window.overlay.isVisible()
        window.showNormal()
        window.activateWindow()
        QTest.qWait(150)
        assert not window.isFullScreen() and window.geometry() == custom
    finally:
        window.close()


def test_escape_cancels_queued_maximize_before_the_next_event_loop(qt_app):
    window = MainWindow(Settings(), DEFAULT_KEYBINDINGS)
    window.show_initial()
    try:
        QTest.keyClick(window, Qt.Key.Key_Escape)
        window.showMaximized()
        QTest.keyClick(window, Qt.Key.Key_Escape)
        QTest.qWait(100)
        assert window.isVisible() and not window.isFullScreen() and not window.isMaximized()
    finally:
        window.close()


def test_main_window_guide_and_no_sources(qt_app, tmp_path):
    controller, player, clock, store, rec = build_controller(
        tmp_path, [channel(1, sources=[])], settings=Settings(fullscreen=False)
    )
    window = MainWindow(controller.settings, DEFAULT_KEYBINDINGS, quiet_logger())
    window.attach_controller(controller)
    window.show_initial()
    controller.start()
    QTest.qWait(20)
    assert window.overlay.guide_text
    assert "bash run.sh --import-playlist" in window.overlay.guide_text
    window.close()
    assert controller._shutdown is True
    assert player.released is True


def test_native_reveal_cannot_remove_the_next_switch_cover(qt_app):
    from minttv.controller import STATE_LOADING, STATE_PLAYING, STATE_WEB

    window = MainWindow(Settings(), DEFAULT_KEYBINDINGS, quiet_logger())
    window._hold_picture()
    window._on_playback_state(STATE_PLAYING)
    assert window._native_reveal.isActive() and window.overlay._cover_video
    window._hold_picture()
    window._on_playback_state(STATE_LOADING)
    QTest.qWait(75)
    assert window.overlay._cover_video
    window._on_playback_state(STATE_WEB)
    assert not window.overlay._cover_video
    window._hold_picture()
    window._on_playback_state(STATE_PLAYING)
    QTest.qWait(75)
    assert not window.overlay._cover_video
    window.close()


def test_automatic_browser_recovery_holds_picture_until_ready(qt_app):
    from PySide6.QtCore import QObject, Signal
    from minttv.controller import STATE_WEB

    class EmbeddedBrowser(QObject):
        cover_changed = Signal(bool)
        embedded = is_open = True

        def transition_in_foreground(self, main_window):
            return False

    window = MainWindow(Settings(), DEFAULT_KEYBINDINGS, quiet_logger())
    browser = EmbeddedBrowser()
    window.attach_official_browser(browser)
    window._on_playback_state(STATE_WEB)
    browser.cover_changed.emit(True)
    assert window._switch_cover and window.overlay._cover_video
    browser.cover_changed.emit(False)
    assert window.overlay._cover_video
    window._on_playback_state(STATE_WEB)
    assert not window.overlay._cover_video
    window.close()


def test_warm_native_preview_is_opaque_and_late_frames_are_ignored(qt_app, tmp_path):
    from minttv.controller import STATE_LOADING, STATE_PLAYING

    ctl, _, _, _, _ = build_controller(tmp_path, [channel(1)])
    window = MainWindow(ctl.settings, DEFAULT_KEYBINDINGS, quiet_logger())
    window.attach_controller(ctl)
    window.overlay.resize(160, 90)
    raw = dict(format="bgr0", data=b"\x20\x60\x90\x00" * 16 * 9, w=16, h=9, stride=64)
    assert window._video_pixmap({"format": "bgr0"}).isNull()
    assert window._video_pixmap(dict(raw, h=22)).isNull()
    window._hold_picture()
    window._on_playback_state(STATE_PLAYING)
    window._show_preview(ctl.current_request_id + 1, raw)
    assert window._native_reveal.interval() == 45
    assert window.overlay._hold_frame.isNull()
    window._show_preview(ctl.current_request_id, raw)
    assert window._native_reveal.interval() == 95
    assert window.overlay.grab().toImage().pixelColor(80, 45) == QColor("#906020")
    window._on_playback_state(STATE_LOADING)
    window._show_preview(ctl.current_request_id, dict(raw, data=bytes(16 * 9 * 4)))
    assert window.overlay.grab().toImage().pixelColor(80, 45) == QColor("#906020")
    window.close()


def test_switch_cover_displays_the_previous_picture(qt_app):
    from PySide6.QtGui import QColor, QPixmap
    from minttv.ui.osd import OsdOverlay

    overlay = OsdOverlay()
    overlay.resize(160, 90)
    previous = QPixmap(160, 90)
    previous.fill(QColor("#396e50"))
    overlay.hold_frame(previous)
    overlay.cover_video(True)
    assert overlay.grab().toImage().pixelColor(80, 45) == QColor("#396e50")
    overlay.close()
