import re
from base64 import b64decode
from binascii import Error as Base64Error
from collections.abc import Callable, Iterator
from hashlib import md5
from http.client import HTTPConnection, HTTPException
from secrets import token_hex
from threading import Event
from time import monotonic
from typing import BinaryIO
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from .errors import reason
from .lan import Disconnected, LanConnection, LanError, PrinterRejected, _json_object, validate_address
from .net import IoGuard
from .text import clean_text

UPLOAD_LIMIT = 512 * 1024 * 1024
UPLOAD_INPUT_CHUNK = 256 * 1024
_HTTP_UPLOAD_CHUNK = 1024 * 1024
DOWNLOAD_LIMIT = 128 * 1024 * 1024
_HTTP_PORT = 80
_CONNECT_SECONDS = 6.0
_TRANSFER_IDLE_SECONDS = 30.0
_CHUNK_SECONDS = 120.0
_RESPONSE_SECONDS = 20.0
_DOWNLOAD_SECONDS = 30 * 60.0
_RATE_WINDOW_SECONDS = 30.0
_MIN_RATE = 4096
_MAX_ACK_BYTES = 16 * 1024


def new_upload_name(filename: object) -> str:
    if not isinstance(filename, str):
        raise LanError("Choose a sliced .gcode or .gcode.3mf file.")
    suffix = next((ext for ext in (".gcode.3mf", ".gcode") if filename.lower().endswith(ext)), None)
    if suffix is None:
        raise LanError("Choose a sliced .gcode or .gcode.3mf file.")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", filename[:-len(suffix)]).strip("_-")[:60] or "plate"
    return f"{stem}-{token_hex(8)}{suffix}"


class UploadStage:
    def __init__(self, file: BinaryIO, filename: str, size: int):
        self.file = file
        self.filename = filename
        self.size = size
        self.received = 0
        self.hash = md5(usedforsecurity=False)
        self.cancel = Event()

    def append(self, offset: object, encoded: object) -> int:
        if type(offset) is not int or offset != self.received or not isinstance(encoded, str):
            raise LanError("The upload data arrived out of order.")
        expected = min(UPLOAD_INPUT_CHUNK, self.size - self.received)
        if expected <= 0 or len(encoded) != ((expected + 2) // 3) * 4:
            raise LanError("The upload chunk has the wrong length.")
        try:
            data = b64decode(encoded, validate=True)
        except (ValueError, Base64Error):
            raise LanError("The upload chunk was not valid binary data.") from None
        if len(data) != expected or self.file.write(data) != expected:
            raise LanError("The upload could not stage the selected file.")
        self.hash.update(data)
        self.received += expected
        return self.received

    def close(self) -> None:
        self.file.close()


def open_transfer(address: str, cancel: Event) -> LanConnection:
    guard = IoGuard(cancel, seconds=_CONNECT_SECONDS, idle=_TRANSFER_IDLE_SECONDS)
    connection = LanConnection(validate_address(address), _HTTP_PORT, guard)
    try:
        connection.connect()
    except BaseException:
        connection.close()
        raise
    return connection


def _rearm(connection: HTTPConnection, seconds: float | None) -> None:
    guard = getattr(connection, "guard", None)
    if guard is not None:
        guard.rearm(seconds)


def upload(
    connection: HTTPConnection, access_code: str, stage: UploadStage, progress: Callable[[int], None],
) -> None:
    if stage.received != stage.size:
        raise LanError("The selected file was not received completely.")
    stage.file.seek(0)
    digest = stage.hash.hexdigest()
    offset = 0
    while offset < stage.size:
        if stage.cancel.is_set():
            raise Disconnected
        size = min(_HTTP_UPLOAD_CHUNK, stage.size - offset)
        data = stage.file.read(size)
        if len(data) != size:
            raise LanError("The staged G-code was not available.")
        _rearm(connection, _CHUNK_SECONDS)
        try:
            connection.request("PUT", "/upload", body=data, headers={
                "X-Token": access_code,
                "X-File-Name": stage.filename,
                "X-File-MD5": digest,
                "Content-Type": "application/octet-stream",
                "Content-Range": f"bytes {offset}-{offset + size - 1}/{stage.size}",
                "Accept": "application/json",
            })
            with connection.getresponse() as response:
                if response.status in (401, 403):
                    raise LanError("The printer rejected the LAN access code during the upload.")
                if response.status != 200:
                    raise LanError(f"Upload failed at byte {offset} (HTTP {response.status}); no print was started.")
                ack = _json_object(response.read(_MAX_ACK_BYTES + 1), _MAX_ACK_BYTES)
        except (OSError, HTTPException):
            if stage.cancel.is_set():
                raise Disconnected from None
            raise
        if ack is None or type(ack.get("error_code")) is not int:
            raise LanError("The printer did not confirm the upload chunk.")
        if ack["error_code"] != 0:
            code = ack["error_code"]
            why = reason(code)
            raise PrinterRejected(code, (
                f"The printer rejected the upload at byte {offset}"
                + (f": {why}" if why else "")
                + f" (code {code}). No print was started; a partial file may remain on the printer."
            ))
        offset += size
        progress(offset)


def local_media_name(url: object, address: str) -> str:
    if not isinstance(url, str) or not url or len(url) > 1024 or any(ord(char) < 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise LanError("The printer did not return a local media URL.")
    try:
        parsed = urlsplit(url)
        if parsed.netloc and (
            parsed.scheme != "http" or parsed.hostname != address or parsed.port not in (None, _HTTP_PORT)
            or parsed.username is not None or parsed.password is not None
        ):
            raise ValueError
        if (not parsed.netloc and parsed.scheme) or parsed.fragment:
            raise ValueError
        if parsed.query:
            params = parse_qs(parsed.query, max_num_fields=4)
            if parsed.path != "/download" or len(params.get("file_name", ())) != 1:
                raise ValueError
            decoded = params["file_name"][0]
        else:
            decoded = unquote(parsed.path) if parsed.netloc else parsed.path
        parts = decoded.removeprefix("/").split("/")
        if (
            any(char in decoded for char in "\\:%")
            or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
            or any(piece in ("", ".", "..") for piece in parts)
        ):
            raise ValueError
    except ValueError:
        raise LanError("The printer returned a media URL outside its local HTTP service.") from None
    return decoded


def file_download_path(storage: str, name: str) -> str:
    prefix = "/download" if storage == "local" else "/download/udisk"
    return f"{prefix}?file_name={quote(name, safe='')}"


_DOWNLOAD_SUFFIXES = (".gcode.3mf", ".gcode", ".mp4", ".jpg", ".png")
_RESERVED_NAMES = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))})


def download_name(name: object) -> str:
    """A safe file name to offer when saving a download.

    The printer chooses file names, so only a few expected extensions are kept as they are;
    anything else gets ".bin" so the saved file cannot pass for a document or program.
    """
    base = re.sub(r'[\\/:*?"<>|]', "_", clean_text(name, 255).replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    suffix = next((ext for ext in _DOWNLOAD_SUFFIXES if base.lower().endswith(ext)), "")
    stem = (base[: len(base) - len(suffix)] if suffix else base).strip(" .")[:80] or "printer-file"
    if stem.split(".")[0].lower() in _RESERVED_NAMES:
        stem = f"_{stem}"
    return f"{stem}{suffix or '.bin'}"


def download_chunks(
    connection: HTTPConnection, access_code: str, path: str, cancel: Event,
) -> Iterator[bytes]:
    _rearm(connection, _RESPONSE_SECONDS)
    try:
        connection.request(
            "GET", path + "&" + urlencode({"X-Token": access_code}),
            headers={"X-Token": access_code, "Accept": "application/octet-stream, video/mp4"},
        )
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise LanError("The printer rejected the LAN access code.")
            if response.status != 200 or response.headers.get_content_type() in ("text/html", "application/json"):
                raise LanError(f"The printer did not return a downloadable file (HTTP {response.status}).")
            length = response.getheader("Content-Length")
            if length is not None and (not length.isdecimal() or len(length) > 9 or not 0 < int(length) <= DOWNLOAD_LIMIT):
                raise LanError("The download exceeds the in-app limit or has no file content.")
            # The printer has been seen to send both Content-Length and chunked framing; the chunk
            # terminator already proves a chunked body is complete, so the header is not compared.
            expected = None if response.chunked or length is None else int(length)
            _rearm(connection, _DOWNLOAD_SECONDS)
            total = 0
            window_start, window_bytes = monotonic(), 0
            while not cancel.is_set():
                chunk = response.read1(UPLOAD_INPUT_CHUNK)
                if not chunk:
                    if total == 0 or (expected is not None and total != expected):
                        raise LanError("The printer did not return the complete file.")
                    return
                total += len(chunk)
                if total > DOWNLOAD_LIMIT:
                    raise LanError("The download exceeds the in-app limit.")
                window_bytes += len(chunk)
                elapsed = monotonic() - window_start
                if elapsed >= _RATE_WINDOW_SECONDS:
                    if window_bytes < _MIN_RATE * elapsed:
                        raise LanError("The printer is sending the file too slowly.")
                    window_start, window_bytes = monotonic(), 0
                yield chunk
            raise Disconnected
    except (OSError, HTTPException):
        if cancel.is_set():
            raise Disconnected from None
        raise
