import json
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from enum import IntEnum
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address, IPv4Network
from itertools import count
from secrets import randbelow
from socket import IPPROTO_TCP, TCP_NODELAY
from threading import Event, Lock, Thread, current_thread, local
from time import monotonic
from urllib.parse import urlencode

from paho.mqtt import client as mqtt

from .errors import (  # noqa: F401  (re-exported: the rest of the package imports these from here)
    BedLevelingMissing, Disconnected, LanError, PrinterRejected, ReplyError, ReplyTimeout, rejection,
)
from .net import GuardedSocket, IoGuard, connect_socket, shutdown_and_drain

_PRIVATE_NETWORKS = tuple(
    IPv4Network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_SERIAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_HTTP_PORT = 80
_MQTT_PORT = 1883
_TIMEOUT = 3.0
_REGISTRATION_INTERVAL = 3.0
_REGISTRATION_ATTEMPTS = 4
_INFO_SECONDS = 8.0
_HEARTBEAT_SECONDS = 10.0
_KEEPALIVE_SECONDS = 30
_MAX_INFO_BYTES = 64 * 1024
_MAX_REPLY_BYTES = 4 * 1024 * 1024
_MAX_PACKET_BYTES = 8 * 1024 * 1024
_REQUEST_SPACING = 2.0
_MAX_UNACKED = 10
_PRIORITY_SPACING = 1.0
_TIMEOUT_BACKOFF = 5.0
_QUEUE_SECONDS = 30.0
_IO_TICK = 0.05


class Method(IntEnum):
    ATTRIBUTES = 1001
    STATUS = 1002
    START = 1020
    PAUSE = 1021
    STOP = 1022
    RESUME = 1023
    FEED = 1024
    RETRACT = 1025
    HOME = 1026
    MOVE = 1027
    TEMPERATURE = 1028
    LIGHT = 1029
    FANS = 1030
    SPEED = 1031
    LEVEL = 1032
    VIBRATION = 1033
    PID = 1034
    SELF_CHECK = 1035
    HISTORY = 1036
    DELETE_HISTORY = 1038
    CAMERA_URL = 1042
    RENAME = 1043
    FILES = 1044
    FILE_DETAIL = 1046
    DELETE_FILE = 1047
    EXPORT_TIMELAPSE = 1051
    SET_EXTERNAL_FILAMENT = 1055
    EXTERNAL_FILAMENT = 1061
    CANVAS_LOAD = 2001
    CANVAS_UNLOAD = 2002
    SET_CANVAS_FILAMENT = 2003
    SET_AUTO_REFILL = 2004
    CANVAS = 2005


# Acknowledgement limits in seconds. The vendor LAN panel allows 5s by default, 60s for
# pause/resume/stop, 300s for feed/retract and Canvas load/unload, 50s to home, 25s to move
# and 30s for file and history lists; a few calls keep the plugin's own value. Home waits 120s:
# a real printer takes about 50s to home all axes and acknowledges only when it has finished.
_ACK_SECONDS = {
    Method.STATUS: 8.0, Method.ATTRIBUTES: 8.0, Method.START: 15.0,
    Method.PAUSE: 60.0, Method.STOP: 60.0, Method.RESUME: 60.0,
    Method.FEED: 300.0, Method.RETRACT: 300.0,
    Method.CANVAS_LOAD: 300.0, Method.CANVAS_UNLOAD: 300.0,
    Method.HOME: 120.0, Method.MOVE: 25.0,
    Method.LEVEL: 15.0, Method.VIBRATION: 15.0, Method.PID: 15.0, Method.SELF_CHECK: 15.0,
    Method.FILES: 30.0, Method.HISTORY: 30.0, Method.FILE_DETAIL: 10.0,
    Method.DELETE_FILE: 10.0, Method.DELETE_HISTORY: 10.0, Method.EXPORT_TIMELAPSE: 15.0,
    Method.CAMERA_URL: 5.0,
}
_DEFAULT_ACK_SECONDS = 8.0


def ack_timeout(method: Method) -> float:
    return _ACK_SECONDS.get(method, _DEFAULT_ACK_SECONDS)


def validate_address(address: object) -> str:
    address_error = "Enter the printer's private IPv4 address, without a port or URL."
    if not isinstance(address, str):
        raise LanError(address_error)
    try:
        ip = IPv4Address(address.strip())
    except ValueError:
        raise LanError(address_error) from None
    if not any(ip in network for network in _PRIVATE_NETWORKS):
        raise LanError(address_error)
    return str(ip)


def validate_target(address: object, access_code: object) -> tuple[str, str]:
    ip = validate_address(address)
    if (
        not isinstance(access_code, str)
        or not 1 <= len(access_code) <= 64
        or not all("!" <= char <= "~" for char in access_code)
    ):
        raise LanError("Enter the printer's LAN access code without spaces or control characters.")
    return ip, access_code


class LanConnection(HTTPConnection):
    """An HTTP connection whose every socket call honours a deadline and can be cancelled."""

    def __init__(self, address: str, port: int, guard: IoGuard):
        super().__init__(validate_address(address), port, timeout=guard.idle)
        self.guard = guard

    def connect(self) -> None:
        sys.audit("http.client.connect", self, self.host, self.port)
        sock = connect_socket(self.host, self.port, self.guard, factory=lambda: GuardedSocket(self.guard))
        try:
            sock.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
        except OSError:
            pass
        self.sock = sock


def open_http_get(
    address: str, port: int, path: str, headers: dict[str, str], guard: IoGuard | None = None,
) -> LanConnection:
    connection = LanConnection(address, port, guard or IoGuard(Event(), seconds=_INFO_SECONDS))
    try:
        connection.request("GET", path, headers=headers)
    except (OSError, HTTPException, Disconnected):
        connection.close()
        raise
    return connection


def info_guard(cancel: Event) -> IoGuard:
    """The deadline and cancellation for the short system-information request."""
    return IoGuard(cancel, seconds=_INFO_SECONDS)


def open_system_info(address: str, access_code: str, guard: IoGuard | None = None) -> LanConnection:
    return open_http_get(
        address,
        _HTTP_PORT,
        "/system/info?" + urlencode({"X-Token": access_code}),
        {"Accept": "application/json", "X-Token": access_code},
        guard,
    )


def _json_object(body: bytes, limit: int) -> dict | None:
    if len(body) > limit:
        return None
    try:
        result = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return result if isinstance(result, dict) else None


def read_serial(connection: HTTPConnection) -> str:
    with connection.getresponse() as response:
        if response.status in (401, 403):
            raise LanError("The printer rejected the LAN access code.")
        if response.status != 200:
            raise LanError(f"Printer LAN check failed (HTTP {response.status}).")
        body = response.read(_MAX_INFO_BYTES + 1)

    info = _json_object(body, _MAX_INFO_BYTES)
    if info is None or type(info.get("error_code")) is not int:
        raise LanError("The printer did not return valid system information.")
    if info["error_code"] != 0:
        raise LanError("The printer declined the LAN check. Verify LAN mode and the access code.")
    details = info.get("system_info")
    serial = details.get("sn") if isinstance(details, dict) else None
    if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
        raise LanError("The printer did not return a usable serial number.")
    return serial


class _DirectClient(mqtt.Client):
    """A paho client that connects straight to the printer.

    It never consults a proxy (an mqtt_proxy variable or a PySocks default would otherwise
    receive the access code), binds no source address, can be interrupted while connecting,
    and refuses a packet larger than the plugin could ever use before buffering any of it.
    These overrides rely on paho-mqtt 2.1.0 internals, which is why the dependency is pinned.
    """

    def __init__(self, cancel: Event, **kwargs):
        super().__init__(mqtt.CallbackAPIVersion.VERSION2, **kwargs)
        self._cc2_cancel = cancel
        self._cc2_goodbye = False

    def _get_proxy(self):
        return None

    def _create_socket_connection(self):
        return connect_socket(self._host, self._port, IoGuard(self._cc2_cancel), seconds=_TIMEOUT)

    def _sock_recv(self, bufsize: int) -> bytes:
        if bufsize > _MAX_PACKET_BYTES:
            raise ConnectionError("The printer sent an oversized MQTT packet.")
        return super()._sock_recv(bufsize)

    def say_goodbye(self) -> None:
        """Send DISCONNECT and end the connection cleanly (see _sock_close)."""
        self._cc2_goodbye = True
        self.disconnect()

    def _sock_close(self) -> None:
        # paho writes DISCONNECT and closes at once, which on Windows resets the connection whenever a reply
        # arrived unread in the meantime, and the printer can lose the DISCONNECT. After an orderly goodbye the
        # connection is wound down first; a lost connection is closed as before.
        sock = self._sock
        if sock is not None and self._cc2_goodbye:
            shutdown_and_drain(sock)
        super()._sock_close()


class _Pending:
    def __init__(self, method: Method, params: dict, timeout: float, priority: bool, sequence: int):
        self.method = method
        self.params = params
        self.timeout = timeout
        self.priority = priority
        self.sequence = sequence
        self.queued = monotonic()
        self.id = 0
        self.expires = 0.0
        self.done = Event()
        self.reply: dict | None = None
        self.error: Exception | None = None

    def finish(self, reply: dict | None = None, error: Exception | None = None) -> None:
        if not self.done.is_set():
            self.reply, self.error = reply, error
            self.done.set()


class MqttSession:
    """The printer's MQTT session.

    After register() returns, a single I/O thread owns the paho client. Any thread can call
    request(): the I/O thread sends requests in order, at most one every _REQUEST_SPACING
    seconds (control requests jump the queue), matches replies by id and enforces each
    request's acknowledgement limit, so one slow acknowledgement never blocks other requests.
    """

    def __init__(self, cancel: Event):
        self._cancel = cancel
        self._client_id = f"1_PC_{1000 + randbelow(9000)}"
        self._registration_id = f"{self._client_id}_req"
        self._client = _DirectClient(
            cancel, client_id=self._client_id, protocol=mqtt.MQTTv311, reconnect_on_failure=False,
        )
        self._client.on_connect = self._on_connect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_publish = self._on_publish
        self._client.on_message = self._on_message
        self._connack = None
        self._subscription_ok = None
        self._registration_reply = None
        self._unacked: set[int] = set()
        self._request_id = randbelow(1_000_000_000)
        self._request_topic = ""
        self._reply_topic = ""
        self._registration_topic = ""
        self._next_heartbeat = 0.0
        self._lock = Lock()
        self._outbox: list[_Pending] = []
        self._pending: dict[int, _Pending] = {}
        self._sequence = count()
        self._last_send = float("-inf")
        self._hold_until = 0.0
        self._failure: Exception | None = None
        self._ready = False
        self._opened = Event()
        self._closing = Event()
        self._thread: Thread | None = None
        self._torn_down = False
        self._urgency = local()

    @contextmanager
    def urgent(self) -> Iterator[None]:
        """Send this thread's requests ahead of routine ones (used for pause, resume and stop)."""
        previous = getattr(self._urgency, "on", False)
        self._urgency.on = True
        try:
            yield
        finally:
            self._urgency.on = previous

    def connect(self, address: str, access_code: str) -> None:
        address, access_code = validate_target(address, access_code)
        self._client.username_pw_set("elegoo", access_code)
        code = self._client.connect(address, _MQTT_PORT, keepalive=_KEEPALIVE_SECONDS)
        if code != mqtt.MQTT_ERR_SUCCESS:
            raise LanError("Could not open the printer's MQTT connection.")

    def register(self, serial: str) -> None:
        device_topic = f"elegoo/{serial}"
        client_topic = f"{device_topic}/{self._client_id}"
        self._registration_topic = f"{device_topic}/{self._registration_id}/register_response"
        self._request_topic = f"{client_topic}/api_request"
        self._reply_topic = f"{client_topic}/api_response"
        thread = Thread(target=self._run, args=(device_topic,), name="cc2-mqtt", daemon=True)
        try:
            thread.start()
        except PermissionError:
            self._teardown()
            raise LanError("OrcaSlicer denied this plugin permission to run background threads.") from None
        except (RuntimeError, OSError):
            self._teardown()
            raise LanError("OrcaSlicer could not start the plugin's MQTT worker thread.") from None
        self._thread = thread
        self._opened.wait()
        if self._failure is not None:
            raise self._failure

    def close(self) -> None:
        self._closing.set()
        thread = self._thread
        if thread is None:
            self._teardown()
        elif thread is not current_thread():
            thread.join(timeout=2.0)

    def request(
        self, method: Method, params: dict | None = None, *, timeout: float | None = None, priority: bool = False,
        cancel: Event | None = None,
    ) -> dict:
        """Send one request and wait for its reply.

        `cancel` abandons the wait and withdraws a request that has not been sent yet. A request already on
        the wire is not recalled, so only read-only requests are cancelled this way.
        """
        if cancel is not None and cancel.is_set():
            raise Disconnected
        pending = _Pending(
            method, {} if params is None else params, ack_timeout(method) if timeout is None else timeout,
            priority or getattr(self._urgency, "on", False), next(self._sequence),
        )
        with self._lock:
            if self._failure is not None:
                raise self._failure
            if not self._ready:
                raise LanError("Establish LAN registration before requesting printer data.")
            self._outbox.append(pending)
        limit = monotonic() + pending.timeout + _QUEUE_SECONDS + 5
        while not pending.done.wait(0.1):
            if cancel is not None and cancel.is_set():
                self._withdraw(pending)
                raise Disconnected
            if monotonic() >= limit:
                self._withdraw(pending)
                raise ReplyTimeout("The printer did not acknowledge the request.")
        if pending.error is not None:
            raise pending.error
        result = (pending.reply or {}).get("result")
        if not isinstance(result, dict) or type(result.get("error_code")) is not int:
            raise ReplyError("The printer sent an invalid request result.")
        if result["error_code"] != 0:
            raise rejection(result["error_code"])
        return result

    def _withdraw(self, pending: _Pending) -> None:
        with self._lock:
            if pending in self._outbox:
                self._outbox.remove(pending)
            self._pending.pop(pending.id, None)

    def _run(self, device_topic: str) -> None:
        try:
            self._handshake(device_topic)
            with self._lock:
                self._ready = True
            self._opened.set()
            while not self._closing.is_set():
                now = monotonic()
                self._expire(now)
                self._dispatch(now)
                self._heartbeat(now)
                self._pump(_IO_TICK)
        except (LanError, Disconnected, OSError) as error:
            self._fail(error)
        except Exception:
            self._fail(LanError("The printer's MQTT connection failed unexpectedly."))
        finally:
            self._finish()

    def _handshake(self, device_topic: str) -> None:
        self._wait_for(lambda: self._connack is not None, LanError("The printer's MQTT broker did not answer."))
        topics = (self._reply_topic, self._registration_topic)
        code, _ = self._client.subscribe([(topic, 1) for topic in topics])
        if code != mqtt.MQTT_ERR_SUCCESS:
            raise LanError("Could not subscribe to the printer's reply topics.")
        self._wait_for(
            lambda: self._subscription_ok is not None,
            LanError("The printer did not acknowledge the MQTT subscriptions."),
        )
        if not self._subscription_ok:
            raise LanError("The printer refused the MQTT subscriptions.")

        registration = {"client_id": self._client_id, "request_id": self._registration_id}
        # A printer that has just booted can accept the MQTT connection before it listens for
        # registrations, so the request is repeated; a repeat of one that did land is answered
        # "already registered", which is a success.
        for _ in range(_REGISTRATION_ATTEMPTS):
            self._publish(f"{device_topic}/api_register", registration)
            self._last_send = monotonic()
            if self._poll(lambda: self._registration_reply is not None, _REGISTRATION_INTERVAL):
                break
        else:
            raise LanError("The printer did not acknowledge LAN registration.")
        error = self._registration_reply.get("error")
        if error not in ("ok", "already registered"):
            if isinstance(error, str) and "too many clients" in error:
                raise LanError("The printer refused LAN registration: too many connected clients.")
            raise LanError("The printer refused LAN registration.")
        self._next_heartbeat = monotonic() + _HEARTBEAT_SECONDS

    def _poll(self, ready: Callable[[], bool], seconds: float) -> bool:
        deadline = monotonic() + seconds
        while not ready():
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            self._pump(min(_IO_TICK, remaining))
        return True

    def _wait_for(self, ready: Callable[[], bool], failure: LanError, *, timeout: float = _TIMEOUT) -> None:
        if not self._poll(ready, timeout):
            raise failure

    def _pump(self, timeout: float) -> None:
        if self._cancel.is_set():
            raise Disconnected
        rc = self._client.loop(timeout=timeout)
        if self._connack is not None and self._connack.is_failure:
            raise LanError("The printer refused MQTT authentication. Verify its LAN access code.")
        if rc != mqtt.MQTT_ERR_SUCCESS:
            raise LanError("The printer's MQTT connection was lost.")

    def _heartbeat(self, now: float) -> None:
        if now >= self._next_heartbeat:
            self._publish(self._request_topic, {"type": "PING"})
            self._next_heartbeat = now + _HEARTBEAT_SECONDS

    def _expire(self, now: float) -> None:
        late: list[tuple[_Pending, str]] = []
        with self._lock:
            for ident, pending in list(self._pending.items()):
                if now >= pending.expires:
                    del self._pending[ident]
                    late.append((pending, "The printer did not acknowledge the request."))
            for pending in list(self._outbox):
                if now - pending.queued >= _QUEUE_SECONDS:
                    self._outbox.remove(pending)
                    late.append((pending, "The printer did not accept the request in time."))
            if late:
                self._hold_until = now + _TIMEOUT_BACKOFF
        for pending, message in late:
            pending.finish(error=ReplyTimeout(message))

    def _dispatch(self, now: float) -> None:
        with self._lock:
            if not self._outbox:
                return
            pending = min(self._outbox, key=lambda item: (not item.priority, item.sequence))
            gap = _PRIORITY_SPACING if pending.priority else _REQUEST_SPACING
            if now < self._last_send + gap or (not pending.priority and now < self._hold_until):
                return
            self._outbox.remove(pending)
            self._request_id += 1
            pending.id = self._request_id
            pending.expires = now + pending.timeout
            self._pending[pending.id] = pending
        try:
            self._publish(
                self._request_topic, {"id": pending.id, "method": pending.method.value, "params": pending.params},
            )
        except LanError as error:
            with self._lock:
                self._pending.pop(pending.id, None)
            pending.finish(error=error)
            raise
        self._last_send = monotonic()

    def _publish(self, topic: str, payload: dict) -> None:
        if self._cancel.is_set():
            raise Disconnected
        # paho queues a QoS 1 publish internally once its in-flight window is full and would send it
        # later, after the caller has already been told the request timed out. Never get that far.
        if len(self._unacked) >= _MAX_UNACKED:
            raise LanError("The printer stopped acknowledging MQTT messages.")
        info = self._client.publish(topic, json.dumps(payload), qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise LanError("Could not send the MQTT request to the printer.")
        self._unacked.add(info.mid)

    def _fail(self, error: Exception) -> None:
        with self._lock:
            if self._failure is None:
                self._failure = error

    def _finish(self) -> None:
        self._fail(Disconnected())
        with self._lock:
            waiting = [*self._pending.values(), *self._outbox]
            self._pending.clear()
            self._outbox.clear()
            error = self._failure
        for pending in waiting:
            pending.finish(error=error)
        self._teardown()
        self._opened.set()

    def _teardown(self) -> None:
        if self._torn_down:
            return
        self._torn_down = True
        try:
            with suppress(Exception):
                self._client.say_goodbye()
        finally:
            self._client._reset_sockets()
            self._client.username_pw_set(None)
            self._client.on_connect = None
            self._client.on_subscribe = None
            self._client.on_publish = None
            self._client.on_message = None

    def _on_connect(self, _client, _userdata, _flags, reason_code, _properties):
        self._connack = reason_code

    def _on_subscribe(self, _client, _userdata, _mid, reasons, _properties):
        self._subscription_ok = len(reasons) == 2 and not any(reason.is_failure for reason in reasons)

    def _on_publish(self, _client, _userdata, mid, _reason, _properties):
        self._unacked.discard(mid)

    def _on_message(self, _client, _userdata, message):
        if message.retain:
            return
        if message.topic == self._registration_topic:
            if self._registration_reply is not None:
                return
            reply = _json_object(message.payload, _MAX_REPLY_BYTES)
            if reply is not None and reply.get("client_id") == self._client_id:
                self._registration_reply = reply
        elif message.topic == self._reply_topic:
            with self._lock:
                if not self._pending:
                    return
            reply = _json_object(message.payload, _MAX_REPLY_BYTES)
            if reply is None or type(reply.get("id")) is not int:
                return
            with self._lock:
                pending = self._pending.get(reply["id"])
                if pending is None or reply.get("method", pending.method.value) != pending.method.value:
                    return
                del self._pending[reply["id"]]
            pending.finish(reply=reply)
