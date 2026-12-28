"""libmpv-backed player embedded into a Qt widget window."""

from __future__ import annotations

import logging
import sys
import threading
from typing import Any

from PySide6.QtCore import Signal

from minttv.core.logger import safe_text, sanitize_url
from minttv.player.base import PlayerBase

# Short look-ahead, bounded peak, no gain chasing below the noise gate.
# The weakest regional speech measured around -45 dBFS before normalisation.
AUDIO_FILTER = "dynaudnorm=f=150:g=5:p=0.90:m=18:r=0.14:t=0.003:b=1"


class MPVPlayer(PlayerBase):
    """One long-lived mpv instance; switching channels calls ``loadfile``.

    mpv callbacks run on mpv's event thread.  They only update guarded state
    and emit Qt signals; the controller receives them on the GUI thread.
    """

    preview = Signal(int, object)

    def __init__(
        self,
        wid: int,
        *,
        hardware_decoding: str = "auto-safe",
        logger: logging.Logger | None = None,
        extra_options: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        try:
            import mpv  # type: ignore
        except Exception as exc:  # pragma: no cover - import error is fatal
            raise RuntimeError(f"无法加载 python-mpv：{exc}") from exc
        self._mpv_module = mpv
        self._logger = logger or logging.getLogger("minttv.player")
        self._lock = threading.RLock()
        self._active_request: int | None = None
        self._active_entry_id: int | None = None
        self._awaiting_start = False
        self._started_for_request = False
        self._stopping = False
        self._released = False
        self._paused = False
        self._last_buffering = False
        self._drop_counts = {"frame-drop-count": 0, "decoder-frame-drop-count": 0}

        options: dict[str, Any] = {
            "wid": int(wid),
            "vo": "gpu",
            "hwdec": hardware_decoding,
            "idle": "yes",
            "keep_open": "no",  # maps to mpv option keep-open
            "pause": False,
            "input_default_bindings": False,
            "input_vo_keyboard": False,
            "osc": False,
            "osd_level": 0,
            "ytdl": False,
            "terminal": False,
            "audio_display": False,
            "aid": "auto",
            "audio_channels": "stereo",
            "audio_spdif": "",
            "af": f"lavfi=[{AUDIO_FILTER}]",
            "force_window": False,
        }
        self._surface = None
        self._software_decode = False
        if sys.platform == "win32" and not (extra_options or {}).get("vo"):
            # A hidden Win32 --wid child can wait on the parent message loop
            # when changing video drivers. Use libmpv's render API instead.
            options.pop("wid")
            options["vo"] = "libmpv"
            from minttv.player.qt_video import software_decode_only

            self._software_decode = software_decode_only()
            if self._software_decode:
                options["hwdec"] = "no"
        if extra_options:
            options.update(extra_options)

        try:
            self._mpv = mpv.MPV(
                loglevel="warn",
                log_handler=self._on_mpv_log,
                **options,
            )
            if options["vo"] == "libmpv":
                from minttv.player.qt_video import VideoSurface

                self._surface = VideoSurface(mpv, self._mpv)
        except Exception as exc:
            if hasattr(self, "_mpv"):
                self._mpv.terminate()
            raise RuntimeError(f"无法初始化 mpv：{safe_text(exc)}") from exc

        self._mpv.event_callback("start-file")(self._on_start_file)
        self._mpv.event_callback("end-file")(self._on_end_file)
        self._mpv.event_callback("playback-restart")(self._on_playback_restart)
        try:
            self._mpv.observe_property("paused-for-cache", self._on_paused_for_cache)
        except Exception as exc:  # pragma: no cover
            self._logger.debug("Could not observe paused-for-cache: %s", safe_text(exc))
        for name in self._drop_counts:
            try:
                self._mpv.observe_property(name, self._on_drop_count)
            except Exception as exc:
                self._logger.debug("Could not observe %s: %s", name, safe_text(exc))
        self._logger.info(
            "mpv initialized (wid=%s, hwdec=%s)", int(wid), options["hwdec"]
        )

    # -- mpv thread callbacks -------------------------------------------
    @property
    def dropped_frames(self) -> int:
        # Read the last notifications without blocking the UI on an mpv call.
        with self._lock:
            return sum(self._drop_counts.values())

    def _on_drop_count(self, name, count):
        with self._lock:
            if not self._released and name in self._drop_counts:
                self._drop_counts[name] = max(0, count) if isinstance(count, int) else 0

    def _on_mpv_log(self, level: str, prefix: str, text: str) -> None:
        try:
            self._logger.debug("mpv[%s] %s: %s", level, prefix, safe_text(text))
        except Exception:  # pragma: no cover - logging must never break playback
            pass

    def _on_start_file(self, event: Any) -> None:
        try:
            entry_id = int(getattr(event.data, "playlist_entry_id", 0))
        except Exception:
            entry_id = 0
        with self._lock:
            req = self._active_request
            if req is None or self._stopping:
                return
            self._awaiting_start = False
            self._active_entry_id = entry_id
        self._logger.debug("mpv start-file request=%s entry=%s", req, entry_id)

    def _on_playback_restart(self, event: Any) -> None:
        with self._lock:
            if self._released or self._stopping:
                return
            req = self._active_request
            if req is None or self._awaiting_start or self._started_for_request:
                return
            self._started_for_request = True
        self._logger.debug("mpv playback-restart request=%s", req)
        self.playback_started.emit(req)

    def _on_end_file(self, event: Any) -> None:
        data = getattr(event, "data", None)
        reason = int(getattr(data, "reason", -1))
        error_code = int(getattr(data, "error", 0))
        try:
            entry_id = int(getattr(data, "playlist_entry_id", 0))
        except Exception:
            entry_id = 0
        mpv_module = self._mpv_module
        end_file = mpv_module.MpvEventEndFile
        with self._lock:
            if self._released or self._stopping:
                return
            req = self._active_request
            if req is None:
                return
            # Events belonging to a previous load arrive before the new
            # file's start-file; ignore them until the new file starts.
            if self._awaiting_start:
                return
            if (
                self._active_entry_id is not None
                and self._active_entry_id != 0
                and entry_id not in (0, self._active_entry_id)
            ):
                return
            if reason == end_file.ERROR:
                self._active_request = None
                self._active_entry_id = None
            elif reason == end_file.EOF:
                self._active_request = None
                self._active_entry_id = None
        if reason == end_file.ERROR:
            message = safe_text(self._error_string(error_code))
            self._logger.warning(
                "mpv failed to play request=%s: %s", req, message
            )
            self.load_failed.emit(req, message)
        elif reason == end_file.EOF:
            self._logger.info("mpv end of file request=%s", req)
            self.end_of_file.emit(req)
        else:
            # ABORTED/REDIRECT/RESTARTED do not fail the active request on
            # their own; a redirect is followed by a new start-file.
            self._logger.debug(
                "mpv end-file request=%s reason=%s error=%s", req, reason, error_code
            )

    def _on_paused_for_cache(self, name: str, value: Any) -> None:
        if value is None:
            return
        buffering = bool(value)
        with self._lock:
            if self._released:
                return
            req = self._active_request
            if req is None:
                return
            if buffering is self._last_buffering:
                return
            self._last_buffering = buffering
        self.buffering_changed.emit(req, buffering)

    def _error_string(self, code: int) -> str:
        try:
            text = self._mpv_module._mpv_error_string(int(code))
            if isinstance(text, bytes):
                text = text.decode("utf-8", errors="replace")
            if text:
                return str(text)
        except Exception:
            pass
        return f"mpv error {code}"

    # -- public PlaybackBackend API --------------------------------------
    def load(self, url: str, request_id: int) -> None:
        with self._lock:
            if self._released:
                return
            self._active_request = request_id
            self._active_entry_id = None
            self._awaiting_start = True
            self._started_for_request = False
            self._stopping = False
            self._paused = False
            self._last_buffering = False
        self._logger.info(
            "Loading request=%s url=%s", request_id, sanitize_url(url)
        )
        try:
            self._mpv.command("loadfile", url, "replace")
            try:
                self._mpv.pause = False
            except Exception:
                pass
        except Exception as exc:
            self._logger.error(
                "mpv loadfile failed request=%s: %s", request_id, safe_text(exc)
            )
            with self._lock:
                if self._active_request == request_id:
                    self._active_request = None
                    self._awaiting_start = False
            self.load_failed.emit(request_id, safe_text(exc))

    def stop(self) -> None:
        with self._lock:
            if self._released:
                return
            self._active_request = None
            self._active_entry_id = None
            self._awaiting_start = False
            self._started_for_request = False
            self._stopping = True
            self._paused = False
        try:
            self._mpv.command("stop")
        except Exception as exc:
            self._logger.debug("mpv stop failed: %s", safe_text(exc))

    @property
    def video_surface(self):
        return self._surface

    def current_image(self):
        """Snapshot only our own decoded picture, never the desktop or OSD."""
        if self._surface is not None and self._surface.frame is not None:
            return self._surface.frame.opaque_copy()
        return None

    def request_preview(self, request: int) -> None:
        if self._surface is not None:
            # Qt repaints the current decoded picture as soon as it is shown.
            return
        # The native surface can be unmapped on standby. Show its decoded
        # picture while X11 handles Expose, without waiting for a screenshot.
        def completed(error, result):
            if not error and not self._released:
                self.preview.emit(request, result)

        try:
            self._mpv.command_async("screenshot-raw", "video", callback=completed)
        except Exception:
            pass  # The normal native reveal timer remains in force.

    def audio_ready(self) -> bool:
        # Sample presence, not amplitude. Silence between programmes, volume
        # zero and the mute key must not cause a station change.
        try:
            params = self._mpv.audio_out_params
            return bool(params and params.get("samplerate"))
        except (AttributeError, RuntimeError, ValueError, OSError):
            return False

    def set_volume(self, volume: int) -> None:
        value = max(0, min(100, int(volume)))
        with self._lock:
            if self._released:
                return
            try:
                self._mpv.volume = value
            except Exception as exc:
                self._logger.debug("mpv volume update failed: %s", safe_text(exc))

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            if self._released:
                return
            try:
                self._mpv.mute = bool(muted)
            except Exception as exc:
                self._logger.debug("mpv mute update failed: %s", safe_text(exc))

    def set_hardware_decoding(self, mode: str) -> None:
        if self._software_decode:
            mode = "no"
        with self._lock:
            if self._released:
                return
            try:
                self._mpv.hwdec = mode
                self._logger.info("mpv hwdec set to %s", mode)
            except Exception as exc:
                self._logger.debug("mpv hwdec update failed: %s", safe_text(exc))

    def set_paused(self, paused: bool) -> bool | None:
        with self._lock:
            if self._released:
                return None
            try:
                self._mpv.pause = bool(paused)
                self._paused = bool(paused)
                return self._paused
            except Exception as exc:
                self._logger.debug("mpv pause failed: %s", safe_text(exc))
                return None

    def toggle_pause(self) -> bool | None:
        with self._lock:
            if self._released:
                return None
            try:
                current = bool(self._mpv.pause)
            except Exception:
                current = self._paused
            return self.set_paused(not current)

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            self._active_request = None
            self._active_entry_id = None
            self._stopping = True
        try:
            self._mpv.command("stop")
        except Exception:
            pass
        if self._surface is not None:
            self._surface.release()
            self._surface = None
        try:
            self._mpv.terminate()
        except Exception as exc:  # pragma: no cover
            self._logger.warning("mpv terminate failed: %s", safe_text(exc))
        self._logger.info("mpv released")
