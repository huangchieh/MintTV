"""Direct channels for the macOS bundle, using Qt Multimedia's FFmpeg backend."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink

from minttv.player.base import PlayerBase


@dataclass
class _Picture:
    image: QImage
    keep_aspect = True


class _Surface(QObject):
    """Convert only the foreground video. A demoted decoder keeps one frame."""

    presented = Signal(int)

    def __init__(self, owner):
        super().__init__(owner)
        self.latest = None
        self.display = self.request = None
        self.draw = QTimer(self, singleShot=True, interval=0)
        self.draw.timeout.connect(self._draw)

    def select(self, display, request):
        self.display, self.request = display, request
        self.draw.start()

    def receive(self, frame):
        self.latest = QVideoFrame(frame)
        if self.display is not None and not self.draw.isActive():
            self.draw.start()

    def _draw(self):
        if self.display is None or self.latest is None:
            return
        image = self.latest.toImage()
        if image.isNull():
            return
        request, self.request = self.request, None
        self.display.present(_Picture(image), request is not None)
        if request is not None:
            self.presented.emit(request)

    def detach(self):
        self.draw.stop()
        self.display = self.request = None

    def clear(self):
        self.detach()
        self.latest = None


class MacMediaPlayer(PlayerBase):
    """One slot in RollingPlayer. Opening a URL never starts audible playback."""

    def __init__(self):
        super().__init__()
        self.video_surface = _Surface(self)
        self._volume = 50
        self._media = self._audio = self._sink = None
        self._started = False

    def load(self, url, request_id):
        self.stop()
        self._media = media = QMediaPlayer(self)
        self._audio = audio = QAudioOutput(media)
        self._sink = sink = QVideoSink(media)
        audio.setMuted(True)
        audio.setVolume(self._volume / 100)
        media.setAudioOutput(audio)
        media.setVideoSink(sink)

        def frame_available(frame):
            if self._media is not media or not frame.isValid():
                return
            self.video_surface.receive(frame)
            if not self._started:
                self._started = True
                self.playback_started.emit(request_id)

        def status_changed(status):
            if self._media is not media:
                return
            state = QMediaPlayer.MediaStatus
            if status == state.EndOfMedia:
                self.end_of_file.emit(request_id)
            elif status == state.StalledMedia:
                self.buffering_changed.emit(request_id, True)
            elif status == state.BufferedMedia:
                self.buffering_changed.emit(request_id, False)

        def failed(_error, detail):
            if self._media is media:
                # Qt's error string can contain a full user-supplied URL.
                self.load_failed.emit(request_id, f"media error: {_error.name}")

        sink.videoFrameChanged.connect(frame_available)
        media.mediaStatusChanged.connect(status_changed)
        media.errorOccurred.connect(failed)
        media.setSource(QUrl(url))
        if media is self._media:
            media.play()

    def audio_ready(self):
        return self._media is not None and self._media.hasAudio() and self._media.activeAudioTrack() >= 0

    def set_volume(self, volume):
        self._volume = max(0, min(100, int(volume)))
        if self._audio is not None:
            self._audio.setVolume(self._volume / 100)

    def set_muted(self, muted):
        if self._audio is not None:
            self._audio.setMuted(bool(muted))

    def is_paused(self):
        return self._media is not None and self._media.playbackState() == QMediaPlayer.PlaybackState.PausedState

    def set_paused(self, paused):
        if self._media is None:
            return None
        if paused:
            self._media.pause()
        else:
            self._media.play()
        return paused

    def toggle_pause(self):
        return self.set_paused(not self.is_paused())

    def stop(self):
        media, self._media = self._media, None
        if self._audio is not None:
            self._audio.setMuted(True)
        self._audio = self._sink = None
        self._started = False
        self.video_surface.clear()
        if media is not None:
            media.stop()
            media.setVideoSink(None)
            media.setAudioOutput(None)
            media.deleteLater()

    def release(self):
        self.stop()
        self.deleteLater()
