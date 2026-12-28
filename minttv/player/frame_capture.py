"""Capture complete images from a private Xvfb without blocking the UI.

Xvfb can write to its framebuffer during a Qt resize/blit. Instead, ask the
server to copy into a private back buffer and wait for its reply on a worker.
The front buffer is immutable, so repeated paints never see the next write.
"""
from __future__ import annotations

import ctypes as C
import logging
from queue import Queue
from time import sleep

from PySide6.QtCore import QThread, Signal
from Xlib import X, display, error
from Xlib.ext import damage
from Xlib.protocol import rq

_LOG = logging.getLogger("minttv.capture")


# python-xlib does not ship the MIT-SHM extension. These are the three
# protocol requests we need, sent on a dedicated authenticated connection.
class _Attach(rq.Request):
    _request = rq.Struct(rq.Card8("opcode"), rq.Opcode(1), rq.RequestLength(),
                         rq.Card32("segment"), rq.Card32("shmid"), rq.Pad(4))


class _Detach(rq.Request):
    _request = rq.Struct(rq.Card8("opcode"), rq.Opcode(2), rq.RequestLength(),
                         rq.Card32("segment"))


class _GetImage(rq.ReplyRequest):
    _request = rq.Struct(rq.Card8("opcode"), rq.Opcode(4), rq.RequestLength(),
                         rq.Drawable("drawable"), rq.Pad(4),  # origin (0, 0)
                         rq.Card16("width"), rq.Card16("height"), rq.Card32("mask"),
                         rq.Card8("format"), rq.Pad(3), rq.Card32("segment"), rq.Pad(4))
    _reply = rq.Struct(rq.ReplyCode(), rq.Card8("depth"), rq.Card16("sequence_number"),
                       rq.ReplyLength(), rq.Card32("visual"), rq.Card32("size"), rq.Pad(16))


class _SharedBuffer:
    """Linux System V segment accessible only to this user and private Xvfb."""

    def __init__(self, connection, size):
        extension = connection.query_extension("MIT-SHM")
        if not extension or not extension.present:
            raise OSError("MIT-SHM not supported")
        self.opcode = extension.major_opcode
        self.display = connection.display
        self.size = size
        self.lib = C.CDLL(None, use_errno=True)
        self.lib.shmget.argtypes = [C.c_int, C.c_size_t, C.c_int]
        self.lib.shmat.argtypes = [C.c_int, C.c_void_p, C.c_int]
        self.lib.shmat.restype = C.c_void_p
        self.lib.shmctl.argtypes = [C.c_int, C.c_int, C.c_void_p]
        self.lib.shmdt.argtypes = [C.c_void_p]
        shmid = self.lib.shmget(0, size, 0o600)  # IPC_PRIVATE always allocates a new segment.
        if shmid < 0:
            raise OSError(C.get_errno(), "shmget failed")
        self.address = self.lib.shmat(shmid, None, 0)
        # Linux allows Xvfb to attach after IPC_RMID while our mapping exists.
        # This also guarantees cleanup on abrupt termination.
        removed = self.lib.shmctl(shmid, 0, None)
        if self.address in (None, C.c_void_p(-1).value):
            raise OSError("shmat failed")
        self.segment = self.display.allocate_resource_id()
        try:
            if removed != 0:
                raise OSError(C.get_errno(), "shmctl failed")
            catcher = error.CatchError()
            _Attach(display=self.display, opcode=self.opcode, segment=self.segment,
                    shmid=shmid, onerror=catcher)
            connection.sync()
            if catcher.get_error():
                raise OSError("Xvfb rejected MIT-SHM attach")
        except Exception:
            self.lib.shmdt(self.address)
            self.display.free_resource_id(self.segment)
            raise

    def snapshot(self, root, width, height):
        reply = _GetImage(display=self.display, opcode=self.opcode, drawable=root,
                          width=width, height=height, mask=0xffffffff, format=X.ZPixmap,
                          segment=self.segment)
        if reply.depth != 24 or reply.size != self.size:
            raise ValueError("Unexpected X11 image format")
        # A single copy to bytes transfers ownership to Qt. No native pointer
        # escapes the worker, even if the display is killed during a switch.
        return C.string_at(self.address, self.size)

    def close(self):
        try:
            _Detach(display=self.display, opcode=self.opcode, segment=self.segment,
                    onerror=error.CatchError())
            self.display.flush()
        finally:
            self.lib.shmdt(self.address)
            self.display.free_resource_id(self.segment)


class VideoStill:
    """A one-shot copy of MintTV's native mpv surface when leaving it.

    Qt's screen grab can include the OSD or another application on X11. Ask
    only for the pixels of our own mapped child. There is no periodic capture
    on this path. Normal mpv playback and the private browser are independent.
    """

    def __init__(self):
        self.connection = display.Display()
        self.use_shm = True

    def read(self, wid):
        window = self.connection.create_resource_object("window", wid)
        geometry = window.get_geometry()
        if geometry.depth != 24:
            return None
        width, height = geometry.width, geometry.height
        size = width * height * 4
        pixels = None
        if self.use_shm:
            try:
                segment = _SharedBuffer(self.connection, size)
                try:
                    pixels = segment.snapshot(window, width, height)
                finally:
                    segment.close()
            except (ValueError, AttributeError, OSError, error.XError):
                self.use_shm = False
        if pixels is None:
            pixels = window.get_image(0, 0, width, height, X.ZPixmap, 0xffffffff).data
        return dict(format="bgr0", data=pixels, w=width, h=height, stride=width * 4)

    def close(self):
        self.connection.close()


class _Snapshots:
    """Read the private fullscreen window after the last tiled XPutImage.

    Without MIT-SHM Firefox can upload one frame in many strips. The compositor
    may publish the strips early. A DAMAGE notification between the start of
    the quiet interval and GetImage invalidates that snapshot. Only the
    capture thread waits. Hidden windows have no outstanding subscription.
    """

    def __init__(self, connection):
        self.connection = connection
        self.root = connection.screen().root
        self.active = connection.intern_atom("_NET_ACTIVE_WINDOW")
        self.damage = connection.has_extension("DAMAGE")
        if self.damage:
            connection.damage_query_version()

    def snapshot(self, width, height):
        if self.damage:
            active = self.root.get_full_property(self.active, X.AnyPropertyType)
            if active is not None and len(active.value) and active.value[0]:
                window = self.connection.create_resource_object("window", int(active.value[0]))
                try:
                    geometry = window.get_geometry()
                    if (geometry.width, geometry.height) == (width, height) and geometry.depth in (24, 32):
                        return self._stable(window, width, height)
                except error.XError:
                    # The page may be replacing its fullscreen window.
                    return None
        return self.root.get_image(0, 0, width, height, X.ZPixmap, 0xffffffff)

    def _stable(self, window, width, height):
        connection = self.connection
        watch = window.damage_create(damage.DamageReportNonEmpty)
        try:
            connection.sync()
            while connection.pending_events():
                connection.next_event()
            for _ in range(5):
                connection.damage_subtract(watch)
                connection.flush()
                sleep(.003)
                connection.sync()
                if connection.pending_events():
                    while connection.pending_events():
                        connection.next_event()
                    continue
                frame = window.get_image(0, 0, width, height, X.ZPixmap, 0xffffffff)
                # Events arriving after the server completed GetImage cannot
                # change its reply, even during a long socket transfer.
                dirty = False
                while connection.pending_events():
                    event = connection.next_event()
                    if getattr(event, "damage", None) == watch and event.sequence_number != frame.sequence_number:
                        dirty = True
                if not dirty:
                    return frame
            return None
        finally:
            connection.damage_destroy(watch)


class CaptureThread(QThread):
    """One outstanding request at most. Hidden screens sleep between probes."""

    frame = Signal(int, object)
    failed = Signal()

    def __init__(self, connection, parent=None, *, use_shm=True):
        super().__init__(parent)
        self.connection = connection
        self.use_shm = use_shm
        self.backend = None
        screen = connection.screen()
        self.root = screen.root
        self.width, self.height = screen.width_in_pixels, screen.height_in_pixels
        info = connection.display.info
        if (screen.root_depth != 24 or info.image_byte_order != X.LSBFirst
                or not any(f.depth == 24 and f.bits_per_pixel == 32 for f in info.pixmap_formats)):
            raise ValueError("Unsupported private display format")
        self.requests = Queue()

    def stop(self):
        self.requestInterruption()
        self.requests.put(None)

    def run(self):
        size = self.width * self.height * 4
        back = snapshots = None
        try:
            if self.use_shm:
                try:
                    back = _SharedBuffer(self.connection, size)
                except (AttributeError, OSError, error.XError) as exc:
                    _LOG.warning("Using XGetImage instead of MIT-SHM: %s", exc)
            self.backend = "MIT-SHM" if back else "XGetImage"
            _LOG.info("Capture %sx%s via %s", self.width, self.height, self.backend)
            while (generation := self.requests.get()) is not None:
                if self.isInterruptionRequested():
                    break
                if back:
                    try:
                        data = back.snapshot(self.root, self.width, self.height)
                    except (ValueError, error.XError, OSError) as exc:
                        _LOG.warning("MIT-SHM failed, switching to XGetImage: %s", exc)
                        back.close()
                        self.backend = "XGetImage"
                        back = None
                if back is None:
                    if snapshots is None:
                        snapshots = _Snapshots(self.connection)
                    result = snapshots.snapshot(self.width, self.height)
                    if result is None:
                        self.frame.emit(generation, None)
                        continue
                    if result.depth not in (24, 32) or len(result.data) != size:
                        raise ValueError("Unexpected XGetImage result")
                    data = result.data
                    del result
                self.frame.emit(generation, data)
                del data
        except Exception:
            if not self.isInterruptionRequested():
                _LOG.exception("Private video capture failed")
                self.failed.emit()
        finally:
            try:
                if back:
                    back.close()
                self.connection.close()
            except (error.ConnectionClosedError, OSError):
                pass
