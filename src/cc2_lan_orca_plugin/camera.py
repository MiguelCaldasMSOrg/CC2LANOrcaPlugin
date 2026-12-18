import re
from collections.abc import Iterator
from http.client import HTTPConnection
from threading import Event
from time import monotonic
from urllib.parse import urlsplit

from .lan import LanError, open_http_get
from .net import IoGuard

_PORT = 8080
DEFAULT_PATH = "/video"
# Elegoo's own panel asks the printer for the stream URL (method 1042). Set this to False to always
# use DEFAULT_PATH, which is what earlier versions did.
ASK_PRINTER_FOR_STREAM = True
_OPEN_SECONDS = 8.0
_IDLE_SECONDS = 3.0
_READ_SIZE = 32 * 1024
_MAX_FRAME_BYTES = 2 * 1024 * 1024
_MAX_PART_HEADERS = 4096
_FRAME_DEADLINE = 5.0
_MAX_FRAMES_PER_SECOND = 120
_MAX_BYTES_PER_SECOND = 48 * 1024 * 1024
_BOUNDARY = re.compile(r"[A-Za-z0-9_.-]{1,70}")
_TARGET = re.compile(r"/[A-Za-z0-9_./%=&+-]{0,200}(\?[A-Za-z0-9_./%=&+-]{0,100})?")


def stream_path(address: str, url: object) -> str | None:
    """The request target for a stream URL the printer reported, or None unless it is the printer's own MJPEG service."""
    if not isinstance(url, str) or not 0 < len(url) <= 300 or not url.isprintable():
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "http" or parts.hostname != address or port != _PORT
        or parts.username is not None or parts.password is not None or parts.fragment
    ):
        return None
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return target if _TARGET.fullmatch(target) else None


def open_camera(address: str, cancel: Event | None = None, path: str = DEFAULT_PATH) -> HTTPConnection:
    guard = IoGuard(cancel or Event(), seconds=_OPEN_SECONDS, idle=_IDLE_SECONDS)
    return open_http_get(address, _PORT, path, {"Accept": "multipart/x-mixed-replace"}, guard)


def _read_jpeg(part: bytes) -> bytes:
    if part.startswith(b"\r\n"):
        part = part[2:]
    elif part.startswith(b"\n"):
        part = part[1:]
    headers, separator, body = part.partition(b"\r\n\r\n")
    if not separator:
        headers, separator, body = part.partition(b"\n\n")

    frame = body.rstrip(b"\r\n")
    if (
        not separator
        or len(headers) > _MAX_PART_HEADERS
        or not frame.startswith(b"\xff\xd8")
        or not frame.endswith(b"\xff\xd9")
    ):
        raise LanError("The camera sent an invalid MJPEG frame.")
    if len(frame) > _MAX_FRAME_BYTES:
        raise LanError("The camera frame exceeded the preview size limit.")
    return frame


def iter_frames(connection: HTTPConnection, cancel: Event) -> Iterator[bytes]:
    with connection.getresponse() as response:
        if response.status != 200:
            raise LanError(f"The camera stream returned HTTP {response.status}.")
        boundary = response.headers.get_boundary()
        if response.headers.get_content_type() != "multipart/x-mixed-replace" or not boundary or not _BOUNDARY.fullmatch(boundary):
            raise LanError("The printer did not return an MJPEG stream on port 8080.")
        guard = getattr(connection, "guard", None)
        if guard is not None:
            guard.rearm(_FRAME_DEADLINE)

        marker = b"\n--" + boundary.encode("ascii")
        buffer = bytearray(b"\n")
        started = False
        cursor = 0
        deadline = monotonic() + _FRAME_DEADLINE
        window, window_frames, window_bytes = monotonic(), 0, 0

        while not cancel.is_set():
            chunk = response.read1(_READ_SIZE)
            if not chunk:
                raise LanError("The printer ended the camera stream.")
            if cancel.is_set():
                return
            buffer.extend(chunk)
            while not cancel.is_set():
                index = buffer.find(marker, cursor)
                if index < 0:
                    cursor = max(0, len(buffer) - len(marker) + 1)
                    break
                end = index + len(marker)
                tail = bytes(buffer[end:end + 2])
                if not tail or tail in (b"\r", b"-"):
                    cursor = index
                    break
                if tail != b"--" and not tail.startswith((b"\r\n", b"\n")):
                    cursor = end
                    continue
                if started:
                    now = monotonic()
                    if now - window >= 1.0:
                        window, window_frames, window_bytes = now, 0, 0
                    window_frames += 1
                    window_bytes += index
                    if window_frames > _MAX_FRAMES_PER_SECOND or window_bytes > _MAX_BYTES_PER_SECOND:
                        raise LanError("The camera is sending frames faster than a real camera would.")
                frame = _read_jpeg(bytes(buffer[:index])) if started else None
                del buffer[:end]
                started = True
                cursor = 0
                if frame is not None:
                    yield frame
                    # The next frame gets its own absolute deadline, which also bounds a peer that
                    # drips a chunk header or part headers one byte at a time.
                    deadline = monotonic() + _FRAME_DEADLINE
                    if guard is not None:
                        guard.rearm(_FRAME_DEADLINE)
                if tail == b"--":
                    return

            if len(buffer) > _MAX_FRAME_BYTES + _MAX_PART_HEADERS + len(marker) + 4:
                raise LanError("The camera frame exceeded the preview size limit.")
            if monotonic() >= deadline:
                raise LanError("The camera did not send a complete frame in time.")
