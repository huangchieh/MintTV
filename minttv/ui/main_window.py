"""Video window, fullscreen transitions, overlay and keyboard forwarding."""

from __future__ import annotations

import logging
from time import monotonic
from typing import Mapping

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, QTimer, Qt
from PySide6.QtGui import QGuiApplication, QImage, QKeyEvent, QPixmap
from PySide6.QtWidgets import QMainWindow, QWidget

from minttv.controller import STATE_FAILED, STATE_IDLE, STATE_LOADING, STATE_PLAYING, STATE_WEB
from minttv.core.settings import Settings
from minttv.input.actions import ActionType
from minttv.input.keyboard import key_event_to_action
from minttv.input.volume_keys import VolumeKeys
from minttv.ui.osd import OsdOverlay

_REPEATABLE_ACTIONS = (ActionType.CHANNEL_NEXT, ActionType.CHANNEL_PREVIOUS)


class MainWindow(QMainWindow):
    def __init__(
        self,
        settings: Settings,
        keybindings: Mapping[str, str],
        logger: logging.Logger | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.keybindings = dict(keybindings)
        self.logger = logger or logging.getLogger("minttv.ui")
        self.controller = None
        self._volume_keys = VolumeKeys(self)
        self._windows = QGuiApplication.platformName() == "windows"
        self._macos = QGuiApplication.platformName() == "cocoa"
        self._layered_video = self._windows or self._macos
        # Window mode is session-local. Never persist it in the startup settings.
        self._fullscreen_requested = True
        self._windowed_geometry = QRect()
        self._restore_until = 0.0
        self._last_resize_at = 0.0
        self._geometry_timer = QTimer(self, singleShot=True, interval=50)
        self._geometry_timer.timeout.connect(self._remember_window)
        self._fullscreen_timer = QTimer(self, singleShot=True)
        self._fullscreen_timer.timeout.connect(self._enter_fullscreen)
        self._overlay_shown = False
        self._browser = None
        self._covering_browser = False
        self._switch_cover = False
        self._holding_surface = False
        self._has_picture = False
        self._ready_label: str | None = None
        self._native_reveal = QTimer(self, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self._native_reveal.timeout.connect(self._reveal_picture)

        self.setWindowTitle("MintTV")
        self.setStyleSheet("QMainWindow { background-color: black; }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)

        self.video_container = QWidget(self)
        self.video_container.setObjectName("video")
        self.video_container.setStyleSheet("background-color: black;")
        self.video_container.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.video_container.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setCentralWidget(self.video_container)

        self._windows_cursor = None
        self.overlay = OsdOverlay(self if self._layered_video else None)
        if QGuiApplication.platformName() == "xcb":
            self.overlay.setWindowFlag(Qt.WindowType.X11BypassWindowManagerHint)
        if self._windows:
            from minttv.ui.windows_cursor import WindowsCursor

            self._windows_cursor = WindowsCursor(self)
        if self._layered_video:
            # An owned tool follows the player, including its macOS fullscreen Space.
            self.overlay.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
        if self._macos:
            # AppKit can retain a shadow of the first opaque parts of a
            # translucent panel even after Qt has cleared every pixel.
            self.overlay.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
            self.overlay.visibility_sync_requested.connect(self._sync_overlay)
        self._apply_cursor()

        # Keep geometry in sync while the window is moved/resized.
        self.video_container.installEventFilter(self)

    # -- host integration ------------------------------------------------
    def video_widget_id(self) -> int:
        return int(self.video_container.winId())

    def show_initial(self) -> None:
        self.overlay.show_startup()
        self._windowed_geometry = self._default_window_geometry()
        # Seed Qt's normal geometry before the very first fullscreen mapping.
        self.setGeometry(self._windowed_geometry)
        self.showFullScreen()
        self._sync_overlay()
        QTimer.singleShot(0, self._sync_overlay)
        QTimer.singleShot(80, self._sync_overlay)

    def attach_controller(self, controller) -> None:  # type: ignore[no-untyped-def]
        self.controller = controller
        self._volume_keys.triggered.connect(controller.handle_action)
        if hasattr(controller.player, "preview"):
            controller.player.preview.connect(self._show_preview, Qt.ConnectionType.QueuedConnection)
        controller.channel_info.connect(self._on_channel_info)
        controller.channel_activated.connect(self._on_channel_activated)
        controller.status_message.connect(self.overlay.show_message)
        controller.playback_notice.connect(self.overlay.show_playback_notice)
        controller.volume_osd.connect(self._on_volume_osd)
        controller.numeric_input_changed.connect(self.overlay.set_numeric_input)
        controller.menu_visibility_changed.connect(self._on_menu_visibility)
        controller.menu_selection_changed.connect(self.overlay.set_menu_selection)
        controller.playback_state_changed.connect(self._on_playback_state)
        controller.switch_started.connect(self._hold_picture)
        controller.guide_required.connect(self.overlay.show_guide)
        controller.escape_requested.connect(self._handle_escape)
        controller.quit_requested.connect(self.close)
        controller.channels_changed.connect(self._on_channels_changed)

    def attach_official_browser(self, browser) -> None:
        self._browser = browser
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        browser.cover_changed.connect(self._cover_browser)
        self._overlay_tracking = QTimer(self, interval=60)
        self._overlay_tracking.timeout.connect(self._sync_overlay)
        self._overlay_tracking.start()
        if self._layered_video:
            self._apply_cursor()
        self._sync_overlay()

    def _cover_browser(self, visible: bool) -> None:
        if (visible and self._has_picture and not self._switch_cover
                and getattr(self._browser, "embedded", False)):
            # Automatic recovery can reopen the player without a key press.
            self._hold_picture()
        self._covering_browser = visible
        self.overlay.cover_video((visible or self._switch_cover) and not self._holding_surface)
        self._sync_overlay()
        if visible:
            if not self._switch_cover:
                self.overlay.repaint()
        elif self._browser is not None and not self._browser.is_open:
            self.restore_focus_after_browser()

    @staticmethod
    def _video_pixmap(raw) -> QPixmap:
        if isinstance(raw, QImage):
            return QPixmap.fromImage(raw)
        if not isinstance(raw, dict) or raw.get("format") != "bgr0":
            return QPixmap()
        width, height, stride = raw.get("w"), raw.get("h"), raw.get("stride")
        if (not all(isinstance(n, int) and n > 0 for n in (width, height, stride))
                or stride < width * 4 or not isinstance(raw.get("data"), bytes)
                or len(raw["data"]) < height * stride):
            return QPixmap()
        # mpv's BGR0 has padding where Qt/X11 require opaque alpha. Force
        # the high byte to 255 before painting on the translucent overlay.
        image = QImage(raw["data"], width, height, stride, QImage.Format.Format_ARGB32)
        return QPixmap.fromImage(image.convertToFormat(QImage.Format.Format_RGB32))

    def _show_preview(self, request: int, raw) -> None:
        if self._native_reveal.isActive() and request == self.controller.current_request_id:
            frame = self._video_pixmap(raw)
            if not frame.isNull():
                self.overlay.hold_frame(frame)
                self.overlay.repaint()
                # The new station is already visible. Keep its decoded frame
                # over the remapped surface through one more video refresh:
                # X11 can still expose the outgoing channel for a single scan.
                self._native_reveal.start(95)

    def _hold_picture(self) -> None:
        self._native_reveal.stop()
        self._ready_label = None
        if self._switch_cover:
            # A held frame is already on screen. Queue OSD changes instead of
            # repainting the same full-resolution frame for every repeat.
            self.overlay.update()
            return
        if self._layered_video and self._has_picture:
            # Native video layers stay in place. An opaque OSD here would
            # cover the paused WebView or the retained libmpv picture.
            for backend in (self._browser, getattr(self.controller, "player", None)):
                if hasattr(backend, "hold_picture") and backend.hold_picture():
                    self._switch_cover = self._holding_surface = True
                    self.overlay.update()
                    return
        frame = QPixmap()
        if (self._has_picture and self.screen()
                and (self._browser is None or self._browser.transition_in_foreground(int(self.winId())))):
            # Grab the video layer alone. A desktop snapshot would also freeze
            # the previous channel label, menu and digits under the new OSD.
            visible = getattr(self._browser, "visible", None)
            if visible is not None and visible.screen.front is not None:
                frame = QPixmap.fromImage(visible.screen.held_frame())
            elif getattr(self._browser, "is_open", False) and not getattr(self._browser, "embedded", False):
                bounds = self.screen().geometry()
                frame = self.screen().grabWindow(0, bounds.x(), bounds.y(), bounds.width(), bounds.height())
            else:
                player = getattr(self.controller, "player", None)
                if hasattr(player, "video_frame"):
                    frame = self._video_pixmap(player.video_frame())
                if frame.isNull() and not self._layered_video:
                    frame = self.screen().grabWindow(self.video_widget_id())
        self.overlay.hold_frame(frame)
        self._switch_cover = True
        self.overlay.cover_video(True)
        self._sync_overlay()
        self.overlay.repaint()

    # -- controller signal handlers -------------------------------------
    def _on_channel_info(self, channel) -> None:  # type: ignore[no-untyped-def]
        self.overlay.show_channel_info(
            channel.display_label(), self.settings.channel_info_timeout_ms
        )

    def _on_channel_activated(self, channel) -> None:  # type: ignore[no-untyped-def]
        self._ready_label = channel.display_label()
        self.overlay.hide_guide()

    def _on_volume_osd(self, volume: int, muted: bool) -> None:
        self.overlay.show_volume(
            volume, muted, self.settings.volume_osd_timeout_ms
        )

    def _on_menu_visibility(self, visible: bool) -> None:
        if visible and self.controller is not None:
            self.overlay.show_menu(
                self.controller.menu_channels, self.controller.menu_index
            )
        else:
            self.overlay.hide_menu()

    def _on_playback_state(self, state: str) -> None:
        self._native_reveal.stop()
        if state == STATE_LOADING:
            self.overlay.show_playback_notice("", 0)
            if self._switch_cover and self.overlay.channel_info_text:
                # A cold start may exceed the entire display interval.
                self.overlay.show_channel_info(self.overlay.channel_info_text, 0)
            return
        self._has_picture = state in {STATE_PLAYING, STATE_WEB}
        if state in {STATE_PLAYING, STATE_WEB}:
            self.overlay.hide_guide()
            self.overlay.show_message("", 0)
        elif state in (STATE_IDLE, STATE_FAILED):
            if self.overlay.channel_info_text:
                self.overlay.show_channel_info(
                    self.overlay.channel_info_text, self.settings.channel_info_timeout_ms
                )
            if state == STATE_IDLE:
                self.restore_focus_after_browser()
        if self._layered_video and state == STATE_WEB:
            player = getattr(self.controller, "player", None)
            if hasattr(player, "clear_picture"):
                player.clear_picture()
        if state == STATE_PLAYING and self._switch_cover and not self._layered_video:
            # mpv can be decoding while its native surface is unmapped. Give
            # X11 a video frame to handle Expose before removing the cover.
            self._native_reveal.start(45)
        elif state == STATE_FAILED:
            self._switch_cover = True
            self.overlay.cover_video(not self._holding_surface)
        else:
            self._reveal_picture()

    def _reveal_picture(self) -> None:
        if self._holding_surface and hasattr(self._browser, "release_picture"):
            self._browser.release_picture()
        self._holding_surface = False
        self._switch_cover = False
        self.overlay.cover_video(self._covering_browser)
        if not self._covering_browser:
            self.overlay.hold_frame(QPixmap())
            if self._ready_label is not None and self._has_picture:
                self.overlay.show_channel_info(self._ready_label, self.settings.channel_info_timeout_ms)
                self._ready_label = None
                self.overlay.repaint()

    def restore_focus_after_browser(self) -> None:
        QTimer.singleShot(0, self._focus_main)

    def _on_channels_changed(self) -> None:
        # If the menu is open while channels are reloaded, refresh it.
        if self.controller is not None and self.controller.menu_open:
            self.overlay.show_menu(
                self.controller.menu_channels, self.controller.menu_index
            )

    # -- fullscreen / cursor / overlay geometry --------------------------
    def _default_window_geometry(self) -> QRect:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:  # pragma: no cover
            return QRect(0, 0, 1280, 720)
        area = screen.availableGeometry()
        size = QSize(1280, 720)
        # Leave room for native borders and the title bar on small desktops.
        limit = QSize(max(1, area.width() - 120), max(1, area.height() - 120))
        if size.width() > limit.width() or size.height() > limit.height():
            size.scale(limit, Qt.AspectRatioMode.KeepAspectRatio)
        rect = QRect(QPoint(), size)
        rect.moveCenter(area.center())
        return rect

    def _remember_window(self) -> None:
        if (self.isVisible() and not self._fullscreen_requested
                and not (self.isMaximized() or self.isFullScreen() or self.isMinimized())):
            # A delayed native resize can deliver the old maximized bounds
            # *after* showNormal and setGeometry both succeeded. Reject that
            # one reply while restoring, without ignoring real moves/resizes.
            # Use the resize time. Painting video can delay the geometry timer
            # until after the restore interval has elapsed.
            if self._last_resize_at < self._restore_until and self.screen() is not None:
                frame = self.frameGeometry()
                area = self.screen().availableGeometry()
                if (frame.width() >= area.width() and frame.height() >= area.height()
                        and self.geometry() != self._windowed_geometry):
                    self._restore_until = 0.0
                    self.overlay.hide()
                    self.setGeometry(self._windowed_geometry)
                    self._sync_overlay()
                    return
            self._windowed_geometry = self.geometry()

    def _handle_escape(self) -> None:
        # Each press acts on the current mode, including a pending maximize.
        # Closing uses the same save and shutdown path as the title-bar button.
        if not self._fullscreen_requested and (self._macos or not (self.isFullScreen() or self.isMaximized())):
            self.close()
            return
        self._fullscreen_timer.stop()
        self._fullscreen_requested = False
        # A monitor may have been removed while the player was fullscreen.
        screen = self.screen()
        rect = self._windowed_geometry
        if not rect.isValid() or (screen and not screen.availableGeometry().contains(rect.center())):
            rect = self._default_window_geometry()
        # Remap the owned tool window so its previous fullscreen bounds
        # cannot pin the OSD to the monitor origin after the player moves.
        if self._windows:
            self.overlay.hide()
        self.showNormal()
        if self.geometry() != rect:
            self.setGeometry(rect)
        if self._windows:
            self._windowed_geometry = rect
            self._restore_until = monotonic() + .25
        self._apply_cursor()
        self._sync_overlay()

    def _enter_fullscreen(self) -> None:
        # Native maximize/restore notifications can arrive inside a resize.
        # Complete the transition only after Qt has processed the notification.
        if (self._fullscreen_requested and self.isVisible() and not self.isMinimized()
                and not self.isFullScreen()):
            if self._windows:
                self.overlay.hide()
            self.showFullScreen()

    def _apply_cursor(self) -> None:
        hide = self.isFullScreen()
        if self._layered_video:
            hide = (self.isFullScreen() and self.isVisible() and self.isActiveWindow()
                    and not self.isMinimized())
        cursor = Qt.CursorShape.BlankCursor if hide else Qt.CursorShape.ArrowCursor
        self.setCursor(cursor)
        self.video_container.setCursor(cursor)
        self.overlay.setCursor(cursor)
        if self._layered_video and hasattr(self._browser, "set_cursor_hidden"):
            self._browser.set_cursor_hidden(hide)
        if self._windows_cursor is not None:
            if hide:
                self._windows_cursor.start(int(self.winId()), int(self.overlay.winId()))
            else:
                self._windows_cursor.stop()

    def _sync_overlay(self) -> None:
        if self._macos and not self.overlay.has_content:
            # The browser's periodic geometry sync must not reopen an empty OSD.
            if self.overlay.isVisible():
                self.overlay.hide()
            return
        foreground = self._browser is None or self._browser.transition_in_foreground(int(self.winId()))
        if (not self.isVisible() or self.isMinimized() or not foreground
                or (self._layered_video and not self.isActiveWindow())):
            if self.overlay.isVisible():
                self.overlay.hide()
            return
        external = self._browser and not getattr(self._browser, "embedded", False)
        if self.isFullScreen() or (external and (self._covering_browser or self._browser.is_open)):
            # On X11 the window manager may offset always-on-top utility
            # windows relative to a fullscreen window; anchor the overlay to
            # the full screen geometry to stay pixel-aligned.
            screen = self.screen() or QGuiApplication.primaryScreen()
            if screen is not None:
                rect = screen.geometry()
            else:  # pragma: no cover
                top_left = self.video_container.mapToGlobal(QPoint(0, 0))
                rect = QRect(top_left, self.video_container.size())
        else:
            top_left = self.video_container.mapToGlobal(QPoint(0, 0))
            rect = QRect(top_left, self.video_container.size())
        if rect.width() <= 0 or rect.height() <= 0:
            return
        relocate = self.overlay.geometry() != rect
        if relocate:
            self.overlay.setGeometry(rect)
        newly_shown = not self.overlay.isVisible()
        if newly_shown:
            self.overlay.show()
            self._overlay_shown = True
        if newly_shown or relocate or self._covering_browser:
            self.overlay.raise_()

    # -- Qt events -------------------------------------------------------
    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self._apply_cursor()
        self._sync_overlay()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        QTimer.singleShot(0, self._sync_overlay)
        QTimer.singleShot(80, self._sync_overlay)
        QTimer.singleShot(120, self._focus_main)

    def _focus_main(self) -> None:
        if not self.isVisible() or self.isMinimized():
            return
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def hideEvent(self, event) -> None:
        self._volume_keys.stop()
        self.overlay.hide()
        if self._windows_cursor is not None:
            self._windows_cursor.stop()
        super().hideEvent(event)

    def eventFilter(self, obj, event) -> bool:
        # The native child can finish resizing after the top-level window.
        if obj is self.video_container and event.type() == QEvent.Type.Resize:
            if hasattr(self._browser, "reposition"):
                self._browser.reposition()
            self._sync_overlay()
        return super().eventFilter(obj, event)

    def moveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().moveEvent(event)
        self._geometry_timer.start()
        self._sync_overlay()

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._windows:
            self._last_resize_at = monotonic()
        super().resizeEvent(event)
        # X11 can deliver the maximized dimensions *before* the state change
        # and even report them as normalGeometry(). Save only settled bounds.
        self._geometry_timer.start()

    def changeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and not self.isMinimized():
            old = event.oldState()
            if self._macos and not old & Qt.WindowState.WindowMinimized:
                # The green traffic light can enter or leave fullscreen without
                # passing through WindowMaximized. Keep Esc in sync with it.
                if self.isFullScreen() or old & Qt.WindowState.WindowFullScreen:
                    self._fullscreen_requested = self.isFullScreen()
            if (self.isMaximized() and not self.isFullScreen()
                    and not old & (Qt.WindowState.WindowFullScreen | Qt.WindowState.WindowMaximized)):
                # Both the native button and title-bar double-click come here.
                self._geometry_timer.stop()
                self._fullscreen_requested = True
                self._fullscreen_timer.start(0)
            elif old & Qt.WindowState.WindowMinimized and self._fullscreen_requested:
                self._fullscreen_timer.start(0)
            elif old & Qt.WindowState.WindowMaximized and not self.isFullScreen():
                # A matching native restore can still be queued after Esc.
                self._fullscreen_timer.stop()
                self._fullscreen_requested = False
        if event.type() in (QEvent.Type.ActivationChange, QEvent.Type.WindowStateChange):
            if not self.isActiveWindow() or self.isMinimized():
                self._volume_keys.stop()
            self._apply_cursor()
            QTimer.singleShot(0, self._sync_overlay)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        action = key_event_to_action(event, self.keybindings)
        if action is None:
            super().keyPressEvent(event)
            return
        if event.isAutoRepeat() and action.type not in _REPEATABLE_ACTIONS:
            event.accept()
            return
        event.accept()
        if self.controller is None:
            if action.type is ActionType.QUIT:
                self.close()
            elif action.type is ActionType.ESCAPE:
                self._handle_escape()
            return
        if not self._volume_keys.press(event.key(), action):
            self.controller.handle_action(action)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == self._volume_keys.key:
            # X11 can send a synthetic release/press pair for each OS repeat.
            if not event.isAutoRepeat():
                self._volume_keys.release(event.key())
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self._volume_keys.stop()
        super().focusOutEvent(event)

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._volume_keys.stop()
        self._fullscreen_timer.stop()
        self._geometry_timer.stop()
        self._native_reveal.stop()
        if self._windows_cursor is not None:
            self._windows_cursor.stop()
        if self._browser is not None:
            self._overlay_tracking.stop()
        if self.controller is not None:
            try:
                self.controller.shutdown()
            except Exception as exc:  # pragma: no cover
                self.logger.error("Error during shutdown: %s", exc)
        try:
            self.overlay.close()
        except Exception:
            pass
        event.accept()
