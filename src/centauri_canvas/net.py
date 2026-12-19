"""Cancellable, deadline-bound sockets for the printer's local services.

Every wait is cut into short slices that re-check the cancel flag and the deadlines, so Disconnect and
Cancel take effect within a fraction of a second on every platform (shutting a socket down from
another thread does not wake a blocked reader on Windows).
"""

import errno
import os
import select
import socket
from collections.abc import Callable
from threading import Event
from time import monotonic

from .errors import Disconnected

CONNECT_SECONDS = 3.0
IDLE_SECONDS = 5.0
LINGER_SECONDS = 0.3
_SLICE = 0.1
_LINGER_READ = 4096
_CONNECT_PENDING = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, 10035, 10036}


class ConnectTimeout(TimeoutError):
    """Nothing answered the TCP connection attempt: an unreachable host, a silent firewall or a service that is off."""

    def __init__(self, port: int) -> None:
        super().__init__("The printer did not accept the connection in time.")
        self.port = port


class IoGuard:
    """Cancellation plus an absolute deadline for one network operation."""

    def __init__(self, cancel: Event, *, seconds: float | None = None, idle: float = IDLE_SECONDS) -> None:
        self.cancel = cancel
        self.idle = idle
        self._deadline = None if seconds is None else monotonic() + seconds

    def rearm(self, seconds: float | None) -> None:
        self._deadline = None if seconds is None else monotonic() + seconds

    def remaining(self) -> float | None:
        return None if self._deadline is None else self._deadline - monotonic()

    def timeout(self) -> float:
        """How long the next socket call may block; raises once cancelled or out of time."""
        if self.cancel.is_set():
            raise Disconnected
        timeout = self.idle
        remaining = self.remaining()
        if remaining is not None:
            if remaining <= 0:
                raise TimeoutError("The printer did not finish in time.")
            timeout = min(timeout, remaining)
        return timeout


class GuardedSocket(socket.socket):
    """A TCP socket whose blocking calls honour an IoGuard and give up after its idle limit."""

    def __init__(self, guard: IoGuard) -> None:
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self._guard = guard

    def _slice(self, idle_deadline: float) -> float:
        timeout = self._guard.timeout()
        left = idle_deadline - monotonic()
        if left <= 0:
            raise TimeoutError("The printer stopped responding.")
        return min(_SLICE, timeout, left)

    def recv(self, bufsize, flags=0):
        idle_deadline = monotonic() + self._guard.idle
        while True:
            super().settimeout(self._slice(idle_deadline))
            try:
                return super().recv(bufsize, flags)
            except TimeoutError:
                continue

    def recv_into(self, buffer, nbytes=0, flags=0):
        idle_deadline = monotonic() + self._guard.idle
        while True:
            super().settimeout(self._slice(idle_deadline))
            try:
                return super().recv_into(buffer, nbytes, flags)
            except TimeoutError:
                continue

    def send(self, data, flags=0):
        idle_deadline = monotonic() + self._guard.idle
        while True:
            super().settimeout(self._slice(idle_deadline))
            try:
                return super().send(data, flags)
            except TimeoutError:
                continue

    def sendall(self, data, flags=0):
        view = memoryview(data).cast("B")
        while view:
            view = view[self.send(view, flags):]


def connect_socket(
    address: str, port: int, guard: IoGuard, *, seconds: float = CONNECT_SECONDS,
    factory: Callable[[], socket.socket] | None = None,
) -> socket.socket:
    """Open a direct TCP connection that Disconnect can interrupt and that gives up on time.

    The connection is made without a source-address bind and without consulting any proxy.
    """
    deadline = monotonic() + seconds
    sock = factory() if factory is not None else socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        code = sock.connect_ex((address, port))
        if code and code not in _CONNECT_PENDING:
            raise OSError(code, os.strerror(code))
        while code:
            guard.timeout()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ConnectTimeout(port)
            _, writable, failed = select.select([], [sock], [sock], min(_SLICE, remaining))
            if writable or failed:
                code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if code:
                    raise OSError(code, os.strerror(code))
                break
        sock.setblocking(True)
        return sock
    except BaseException:
        sock.close()
        raise


def shutdown_and_drain(sock: socket.socket, seconds: float = LINGER_SECONDS) -> None:
    """Make the connection end with a FIN, not a reset, so that what was just sent is not lost.

    Closing a socket that still holds unread data makes the OS reset the connection, and the peer may then
    discard bytes it had received but not yet read, such as an MQTT DISCONNECT. The write side is shut down
    first, and whatever the peer still sends is read until it closes or `seconds` have passed.
    """
    deadline = monotonic() + seconds
    try:
        sock.shutdown(socket.SHUT_WR)
        while (left := deadline - monotonic()) > 0:
            readable, _, _ = select.select([sock], [], [], left)
            if readable and not sock.recv(_LINGER_READ):
                return
    except (OSError, ValueError):
        pass
