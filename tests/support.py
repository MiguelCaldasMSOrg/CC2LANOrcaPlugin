"""Test doubles shared by the test modules.

* A strict stand-in for OrcaSlicer 2.5.4's embedded ``orca`` module. It mirrors the host's JSON
  conversion (lone surrogates cannot cross), validates the arguments the host validates, flags
  dialogs, network and file work done inside the script-message handler, flags a file descriptor
  opened by plugin code (the host answers that with a broad permission prompt), and can emulate
  the audit hook's treatment of network access from plugin threads.
* A recording fake MQTT session and a loopback fake printer (HTTP and MQTT) whose behaviour
  (slow or dropped acknowledgements, pushes, rate limiting, drip bodies) can be scripted.
"""

import enum
import json
import socket
import sys
import tempfile
import threading
import time
import types
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Network
from shutil import rmtree
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

HOST_DEFAULT_ANSWER = "no"
_FORBIDDEN_IN_CALLBACK = frozenset({
    "socket.__new__", "socket.connect", "socket.bind", "socket.getaddrinfo", "http.client.connect",
    "tempfile.mkstemp", "tempfile.mkdtemp", "os.remove",
})
_callback = threading.local()
violations: list[str] = []


def py_to_json(value, depth: int = 0):
    """The host's Python-to-JSON conversion (PluginJsonPy.hpp), with unknown types rejected."""
    if depth > 200:
        raise ValueError("Plugin value nested too deeply (possible cycle)")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if not -(2**63) <= value < 2**63:
            raise OverflowError("integer does not fit int64")
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        value.encode("utf-8")
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, dict):
        return {str(key): py_to_json(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [py_to_json(item, depth + 1) for item in value]
    raise TypeError(f"{type(value).__name__} is not JSON-compatible")


@dataclass
class Dialog:
    text: str
    title: str
    buttons: str
    icon: str
    thread: str


@dataclass
class Notification:
    level: object
    text: str
    hyper_text: str
    on_click: object
    thread: str


# The events and codes of orca.LifecycleEvent and orca.LifecycleEvtCode (wiki: lifecycle_events).
LIFECYCLE_EVENTS = (
    "NewProject", "ProjectOpened", "ProjectBeforeSave", "ProjectAfterSave", "ProjectClosed", "ProjectDirtyChanged",
    "SliceStarted", "SliceGeometryFinished", "GCodeExportStarted", "GCodeExportFinished", "SlicingJobComplete",
    "ObjectAdded", "ObjectDeleted", "ObjectTransformed", "ObjectChanged", "ObjectRenamed",
    "PlateCreated", "PlateDeleted", "PlateSelected", "PlateRenamed", "PresetSelected", "PresetSaved",
    "PrintStateChanged", "DeviceOnline", "DeviceOffline", "DeviceDiscovered", "DeviceSelected",
    "UploadStarted", "UploadFinished", "PrintJobStarted", "PrintJobFinished", "SendJobStarted", "SendJobFinished",
)
LifecycleEvent = enum.Enum("LifecycleEvent", LIFECYCLE_EVENTS)
LifecycleEvtCode = enum.Enum("LifecycleEvtCode", ("Ok", "Error", "Warn"))
NotificationLevel = enum.Enum("NotificationLevel", (
    "RegularNotificationLevel", "HintNotificationLevel", "ProgressBarNotificationLevel",
    "PrintInfoNotificationLevel", "PrintInfoShortNotificationLevel", "ImportantNotificationLevel",
    "WarningNotificationLevel", "SeriousWarningNotificationLevel", "ErrorNotificationLevel",
))


@dataclass(frozen=True)
class LifecycleEventContext:
    """Stands in for orca.LifecycleEventContext: read-only fields that keep their defaults when an event has no use for them."""

    name: str = ""
    code: object = LifecycleEvtCode.Ok
    msg: str = ""
    id: str = ""
    previous_name: str = ""
    device_id: str = ""
    job_id: str = ""
    source: str = ""
    index: int = -1
    dirty: bool = False


class _Dialogs:
    def __init__(self):
        self.calls: list[Dialog] = []
        self.answers: list = []
        self.default = HOST_DEFAULT_ANSWER

    def message(self, text, title="OrcaSlicer", buttons="ok", icon="info"):
        if not isinstance(text, str) or not isinstance(title, str):
            raise TypeError("message() takes text and title strings")
        if buttons not in ("ok", "ok_cancel", "yes_no", "yes_no_cancel") or icon not in ("info", "warning", "error", "question"):
            raise ValueError("unsupported message() buttons or icon")
        if getattr(_callback, "active", False):
            violations.append("a modal dialog was opened inside the script-message handler")
            raise AssertionError(violations[-1])
        self.calls.append(Dialog(text, title, buttons, icon, threading.current_thread().name))
        answer = self.answers.pop(0) if self.answers else self.default
        if callable(answer):
            answer = answer(text)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class _Registry:
    def __init__(self):
        self.reset()

    def reset(self):
        self.plugin_classes: list[type] = []
        self.permissions: dict = {}
        self.capabilities: list[type] = []
        self.discovering = False


registry = _Registry()


class _Base:
    def register_capabilities(self):
        raise NotImplementedError


class _PagesBase:
    """Stands in for orca.pages.PagesPluginCapabilityBase."""

    def __init__(self):
        self._sent: list[dict] = []
        self._sent_lock = threading.Lock()
        self.page_attached = True

    def get_type(self):
        return "Pages"

    def post_message(self, data):
        text = json.dumps(py_to_json(data))
        if not self.page_attached:
            return
        with self._sent_lock:
            self._sent.append(json.loads(text))

    @property
    def sent(self) -> list[dict]:
        with self._sent_lock:
            return list(self._sent)

    @property
    def states(self) -> list[dict]:
        return [message for message in self.sent if "phase" in message]

    @property
    def last_state(self) -> dict:
        return self.states[-1]


def _plugin(cls):
    if not isinstance(cls, type) or not issubclass(cls, _Base):
        raise ValueError("@orca.plugin must decorate a subclass of orca.base")
    if registry.plugin_classes:
        raise ValueError("a package may define only one plugin class")
    registry.plugin_classes.append(cls)
    return cls


def _request_permissions(*, fs_read=(), fs_readwrite=(), network_http=(), network_socket=(), process=(),
                         threading=False, network=()):
    if not registry.discovering:
        raise ValueError("request_permissions() called outside plugin discovery context")
    for name, values in (("fs_read", fs_read), ("fs_readwrite", fs_readwrite), ("network_http", network_http),
                         ("network_socket", network_socket), ("process", process)):
        if any(not value for value in values):
            raise ValueError(f"request_permissions({name}=...) does not accept empty values")
    hosts = []
    for url in network:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("request_permissions(network=...) requires an http:// or https:// URL with a host")
        hosts.append(f"{parts.scheme}://{parts.hostname}")
    requested = registry.permissions
    requested.setdefault("network_http", [])
    requested["network_http"] += [*network_http, *hosts]
    requested["network_socket"] = [*requested.get("network_socket", []), *network_socket]
    requested["threading"] = bool(threading) or requested.get("threading", False)
    audit.declare(hosts)


def _register_capability(cls):
    if not isinstance(cls, type) or not issubclass(cls, _PagesBase):
        raise ValueError("register_capability() needs a PluginCapability subclass")
    registry.capabilities.append(cls)


class _Presets:
    """A minimal filament preset catalogue with the host's real shapes."""

    def __init__(self, names, visible=None, slots=("Generic PLA",)):
        self.names = list(names)
        self.visible = set(self.names if visible is None else visible)
        self.slots = list(slots)

    def bundle(self):
        presets = self

        class Preset:
            def __init__(self, name):
                self.name = name
                self.is_compatible = True
                self.is_visible = name in presets.visible

            def config_value(self, key):
                return "PLA" if key == "filament_type" else None

        class Filaments:
            def preset_names(self):
                return list(presets.names)

            def find_preset(self, name):
                return Preset(name) if name in presets.names else None

        return types.SimpleNamespace(
            current_filament_preset_names=lambda: list(presets.slots), filaments=Filaments(),
        )

    def editor(self):
        presets = self

        class Transaction:
            def commit(self):
                return types.SimpleNamespace(ok=True)

        class Editor:
            def __init__(self):
                self.thread_names: list[str] = []

            def begin_update(self, slot_number, preset_name=""):
                self.thread_names.append(threading.current_thread().name)
                if getattr(_callback, "active", False):
                    violations.append("begin_update() was called inside the script-message handler")
                    raise AssertionError(violations[-1])
                if type(slot_number) is not int or not 1 <= slot_number <= len(presets.slots):
                    raise IndexError(f"Filament slot {slot_number} does not exist")
                if preset_name and (preset_name not in presets.names or preset_name not in presets.visible):
                    raise ValueError(f"{preset_name} is not offered by the filament preset selector")
                if preset_name:
                    presets.slots[slot_number - 1] = preset_name
                return Transaction()

        return Editor()


class _Host:
    def __init__(self):
        self.dialogs = _Dialogs()
        self.notifications: list[Notification] = []
        self.notification_error: Exception | None = None
        self.ui = types.SimpleNamespace(
            message=self.dialogs.message, push_notification=self._push_notification, NotificationLevel=NotificationLevel,
        )
        self.storage_dir: str | None = None
        self.storage_error: Exception | None = None
        self.storage_calls: list[tuple[str, bool]] = []
        self.presets = _Presets(["PLA Basic @CC2", "Generic PLA"])
        self.plugin = types.SimpleNamespace(storage=self._storage)
        self.preset = types.SimpleNamespace(filament=self.presets.editor())

    def _push_notification(self, notification_level, text, hyper_text="", on_click=None):
        if not isinstance(notification_level, NotificationLevel):
            raise TypeError("push_notification() takes an orca.host.ui.NotificationLevel")
        if not isinstance(text, str) or not isinstance(hyper_text, str):
            raise TypeError("push_notification() takes text and hyper_text strings")
        text.encode("utf-8")
        if on_click is not None and not callable(on_click):
            raise TypeError("on_click must be callable")
        if getattr(_callback, "active", False):
            violations.append("a notification was pushed inside the handler")
            raise AssertionError(violations[-1])
        if self.notification_error is not None:
            raise self.notification_error
        self.notifications.append(
            Notification(notification_level, text, hyper_text, on_click, threading.current_thread().name)
        )

    def _storage(self):
        self.storage_calls.append((threading.current_thread().name, getattr(_callback, "active", False)))
        if self.storage_error is not None:
            raise self.storage_error
        if self.storage_dir is None:
            # The real host creates this folder in C++, so it must not trip the callback detector.
            active, _callback.active = getattr(_callback, "active", False), False
            try:
                self.storage_dir = tempfile.mkdtemp(prefix="cc2-test-storage-")
            finally:
                _callback.active = active
        return self.storage_dir

    def preset_bundle(self):
        return self.presets.bundle()

    def reset(self):
        if self.storage_dir is not None:
            rmtree(self.storage_dir, ignore_errors=True)
        self.__init__()


host = _Host()
orca = types.ModuleType("orca")
orca.base = _Base
orca.plugin = _plugin
orca.request_permissions = _request_permissions
orca.register_capability = _register_capability
orca.pages = types.SimpleNamespace(PagesPluginCapabilityBase=_PagesBase)
orca.host = host
orca.LifecycleEvent = LifecycleEvent
orca.LifecycleEvtCode = LifecycleEvtCode
orca.LifecycleEventContext = LifecycleEventContext
for _member in LifecycleEvent:
    setattr(orca, _member.name, _member)  # the host also exports each event at module level
sys.modules["orca"] = orca


class HostAudit:
    """How OrcaSlicer's audit hook judges network events raised by plugin threads.

    Plugin threads are the ones named ``cc2-*``. An unapproved host is denied on such a thread and
    queued as an asynchronous prompt (``prompts``); ``approve`` is the user answering Yes.
    """

    def __init__(self):
        self.enabled = False
        self.grants: set[str] = set()
        self.prompts: list[str] = []
        self.denied: list[tuple[str, str]] = []

    def declare(self, urls):
        for url in urls:
            self.grants.add(urlsplit(url).hostname or url)

    def approve(self, hostname: str):
        self.grants.add(hostname)

    def reset(self):
        self.enabled = False
        self.grants.clear()
        self.prompts.clear()
        self.denied.clear()

    def judge(self, event, args):
        if event in ("socket.connect", "socket.bind"):
            target = args[1][0] if isinstance(args[1], tuple) else None
        elif event == "http.client.connect":
            target = args[1]
        elif event == "socket.getaddrinfo":
            target = args[0]
        elif event in ("socket.__new__", "http.client.send"):
            if self.grants:
                return
            target = "<none>"
        else:
            return
        if target in self.grants:
            return
        self.prompts.append(str(target))
        self.denied.append((event, str(target)))
        raise PermissionError("audit permission required")


audit = HostAudit()


def _in_plugin_code() -> bool:
    return getattr(_callback, "active", False) or threading.current_thread().name.startswith("cc2-")


def _audit_hook(event, args):
    if event == "open":
        # OrcaSlicer judges a path inside the plugin's storage folder, but a descriptor has no path, so
        # opening one makes the host ask the user for a broad, event-level grant (FsRead:open, FsReadWrite:open).
        if args and type(args[0]) is int and _in_plugin_code():
            violations.append("plugin code opened a file descriptor (OrcaSlicer would ask for an event-level grant)")
            raise PermissionError("audit permission required")
        if getattr(_callback, "active", False):
            violations.append("a file was opened inside the handler")
            raise AssertionError(violations[-1])
        return
    if event not in _FORBIDDEN_IN_CALLBACK and not (audit.enabled and event.startswith(("socket.", "http.client."))):
        return
    if getattr(_callback, "active", False) and event in _FORBIDDEN_IN_CALLBACK:
        violations.append(f"{event} inside the script-message handler")
        raise AssertionError(violations[-1])
    if audit.enabled and threading.current_thread().name.startswith("cc2-"):
        audit.judge(event, args)


sys.addaudithook(_audit_hook)


def deliver(tab, data: dict) -> None:
    """Call on_message as the host does: a JSON round trip, on the UI thread, inside the handler scope."""
    payload = json.loads(json.dumps(data))
    _callback.active = True
    try:
        tab.on_message(payload)
    finally:
        _callback.active = False


def deliver_event(tab, event, ctx=None) -> None:
    """Call on_lifecycle_event as the host does: on the thread that raised the event, inside the handler scope.

    The host logs and swallows an exception from the handler; here it is left to propagate, so a handler that
    raises fails its test.
    """
    _callback.active = True
    try:
        tab.on_lifecycle_event(event, LifecycleEventContext() if ctx is None else ctx)
    finally:
        _callback.active = False


def reset_host() -> None:
    """Reset the stub between tests; a handler-scope violation recorded during the test fails it here."""
    found = list(violations)
    host.reset()
    registry.reset()
    audit.reset()
    violations.clear()
    _callback.active = False
    if found:
        raise AssertionError("; ".join(found))


def load_plugin(plugin_class):
    """Run the plugin's registration the way the host does and return what it asked for."""
    registry.discovering = True
    try:
        plugin_class().register_capabilities()
    finally:
        registry.discovering = False
    return registry.permissions, list(registry.capabilities)


def wait_until(predicate: Callable[[], object], timeout: float = 5.0, message: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {message}")
        time.sleep(0.01)


def settle(tab, timeout: float = 5.0) -> None:
    """Wait until the page's command workers and every work thread have finished."""
    tab._commands.join()
    tab._control_commands.join()
    wait_until(
        lambda: tab._running == 0 and not tab._controls and not tab._state["action_pending"],
        timeout, "page work to finish",
    )


def plugin_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith("cc2-") and thread.is_alive()]


def wait_for_no_plugin_threads(timeout: float = 5.0) -> None:
    wait_until(lambda: not plugin_threads(), timeout, "plugin threads to exit")


def stop_tabs(*tabs) -> None:
    """Shut pages down the way the host does on unload, then wait for all of their threads."""
    for tab in tabs:
        tab._disconnect()
        tab._stop_camera()
        tab.on_unload()
    wait_for_no_plugin_threads(8)


@contextmanager
def fast_pacing(spacing: float = 0.0, priority: float = 0.0, backoff: float = 0.0):
    from centauri_canvas import lan

    with patch.object(lan, "_REQUEST_SPACING", spacing), patch.object(lan, "_PRIORITY_SPACING", priority), \
            patch.object(lan, "_TIMEOUT_BACKOFF", backoff):
        yield


LOOPBACK = (IPv4Network("127.0.0.0/8"),)


@dataclass
class Call:
    method: object
    params: dict
    urgent: bool
    thread: str


class FakeSession:
    """A recording stand-in for MqttSession with canned replies."""

    def __init__(self, replies: dict | None = None):
        self.calls: list[Call] = []
        self.replies = dict(replies or {})
        self.blockers: dict = {}
        self._lock = threading.Lock()
        self._urgency = threading.local()
        self.closed = False

    @contextmanager
    def urgent(self):
        previous = getattr(self._urgency, "on", False)
        self._urgency.on = True
        try:
            yield
        finally:
            self._urgency.on = previous

    def request(self, method, params=None, *, timeout=None, priority=False, cancel=None):
        if getattr(_callback, "active", False):
            violations.append("a printer request was made inside the handler")
            raise AssertionError(violations[-1])
        urgent = priority or getattr(self._urgency, "on", False)
        with self._lock:
            self.calls.append(Call(method, json.loads(json.dumps(params or {})), urgent, threading.current_thread().name))
        blocker = self.blockers.get(method)
        if blocker is not None:
            blocker.wait(10)
        reply = self.replies.get(method, {})
        if callable(reply):
            reply = reply(params or {})
        if isinstance(reply, BaseException):
            raise reply
        return {"error_code": 0, **reply}

    def methods(self) -> list:
        with self._lock:
            return [call.method for call in self.calls]

    def close(self):
        self.closed = True


# ---------------------------------------------------------------------------------------------
# Loopback fake printer

DROP = object()


@dataclass
class Delay:
    seconds: float
    reply: dict


@dataclass
class RateLimit:
    count: int = 3
    window: float = 2.0
    silence: float = 5.0


def encoded_string(value: str) -> bytes:
    data = value.encode()
    return len(data).to_bytes(2, "big") + data


def write_packet(peer, header: int, body: bytes) -> None:
    length = len(body)
    remaining = bytearray()
    while length >= 128:
        remaining.append((length % 128) | 128)
        length //= 128
    remaining.append(length)
    peer.sendall(bytes([header]) + bytes(remaining) + body)


def read_packet(stream):
    first = stream.read(1)
    if not first:
        raise EOFError
    length = 0
    for shift in range(0, 28, 7):
        encoded = stream.read(1)[0]
        length += (encoded & 127) << shift
        if encoded < 128:
            return first[0], stream.read(length)
    raise AssertionError("Invalid MQTT packet length")


IDLE_STATUS = {
    "machine_status": {"status": 1, "sub_status": 0},
    "tool_head": {"homed_axes": "xyz"},
    "external_device": {"camera": True},
    "extruder": {"target": 0, "temperature": 24},
    "heater_bed": {"target": 0, "temperature": 24},
    "fans": {"fan": {"speed": 0}},
    "gcode_move": {"x": 0, "y": 0, "z": 10},
    "canvas_info": {
        "auto_refill": False, "active_canvas_id": 0, "active_tray_id": 0,
        "canvas_list": [{"canvas_id": 0, "connected": 1, "tray_list": [
            {"tray_id": 0, "filament_type": "PLA", "filament_name": "PLA Basic", "filament_color": "#EF9797", "status": 2},
            {"tray_id": 1, "filament_type": "PLA", "filament_color": "#4860C4", "status": 1},
        ]}],
    },
}
PRINTING_STATUS = {
    **IDLE_STATUS,
    "machine_status": {"status": 2, "sub_status": 2075, "progress": 32},
    "print_status": {"filename": "test.gcode", "current_layer": 3, "total_layer": 12, "print_duration": 112},
}


class FakePrinter:
    """A CC2 on loopback: system info and transfers over HTTP, the LAN protocol over MQTT."""

    def __init__(self, address: str = "127.0.0.1", serial: str = "FAKE-CC2", code: str = "fake+code&123"):
        self.address = address
        self.serial = serial
        self.code = code
        self.requests: list[tuple[float, int, dict]] = []
        self.handlers: dict[int, object] = {}
        self.registration = "ok"
        self.pushes: list[dict] = []
        self.rate_limit: RateLimit | None = None
        self.rate_trips = 0
        self.clients = 0
        self.packets: list[int] = []
        self.info_mode = "normal"
        self.system_info: dict | None = None
        self.upload_mode = "normal"
        self.upload_error = 0
        self.upload_status = 200
        self.upload_location: str | None = None
        self.upload_chunks: list[tuple[dict, bytes]] = []
        self.registration_ignores = 0
        self.register_attempts = 0
        self.puback = True
        self.download_mode = "normal"
        self.download_body = b"G90\n" * 4096
        self.http_requests: list[tuple[str, str]] = []
        self._clients: list[tuple[socket.socket, str]] = []
        self._silent_until = 0.0
        self._recent: list[float] = []
        self._connections: list[socket.socket] = []
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        printer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def _token_ok(self):
                query = parse_qs(urlsplit(self.path).query)
                return self.headers.get("X-Token") == printer.code or query.get("X-Token") == [printer.code]

            def do_GET(self):
                printer.http_requests.append(("GET", self.path))
                path = urlsplit(self.path).path
                if path == "/system/info":
                    printer._system_info(self)
                elif path.startswith("/download"):
                    printer._download(self)
                else:
                    self.send_error(404)

            def do_PUT(self):
                printer.http_requests.append(("PUT", self.path))
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                printer.upload_chunks.append((dict(self.headers), body))
                if printer.upload_mode == "stall":
                    printer._stopping.wait(30)
                    return
                if printer.upload_status != 200:
                    self.send_response(printer.upload_status)
                    if printer.upload_location:
                        self.send_header("Location", printer.upload_location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                reply = json.dumps({"error_code": printer.upload_error, "offset": length}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        self.http = ThreadingHTTPServer((address, 0), Handler)
        self.http.daemon_threads = True
        self.http_port = self.http.server_port
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((address, 0))
        self.listener.listen(8)
        self.listener.settimeout(0.2)
        self.mqtt_port = self.listener.getsockname()[1]
        self._threads = [
            threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True),
            threading.Thread(target=self._accept, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    # HTTP behaviours -------------------------------------------------------------------------
    def _system_info(self, handler):
        if not handler._token_ok():
            handler.send_response(401)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        body = json.dumps(self.system_info or {"error_code": 0, "system_info": {"sn": self.serial}}).encode()
        if self.info_mode == "drip":
            handler.send_response(200)
            handler.send_header("Content-Length", "60000")
            handler.end_headers()
            try:
                while not self._stopping.is_set():
                    handler.wfile.write(b" ")
                    handler.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
            return
        if self.info_mode == "silent":
            self._stopping.wait(30)
            return
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def _download(self, handler):
        body = self.download_body
        handler.send_response(200)
        handler.send_header("Content-Type", "application/octet-stream")
        if self.download_mode == "drip":
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            try:
                while not self._stopping.is_set():
                    handler.wfile.write(b"x")
                    handler.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
            return
        if self.download_mode in ("chunked", "chunked-with-length", "chunked-wrong-length", "chunked-truncated"):
            declared = len(body) + (1234 if self.download_mode == "chunked-wrong-length" else 0)
            if self.download_mode != "chunked":
                handler.send_header("Content-Length", str(declared))
            handler.send_header("Transfer-Encoding", "chunked")
            handler.end_headers()
            pieces = [body[start:start + 4096] for start in range(0, len(body), 4096)]
            for piece in pieces[:2] if self.download_mode == "chunked-truncated" else pieces:
                handler.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
            if self.download_mode == "chunked-truncated":
                handler.close_connection = True
                return
            handler.wfile.write(b"0\r\n\r\n")
            return
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    # MQTT broker -----------------------------------------------------------------------------
    def _accept(self):
        while not self._stopping.is_set():
            try:
                peer, _ = self.listener.accept()
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                return
            self._connections.append(peer)
            threading.Thread(target=self._serve, args=(peer,), daemon=True).start()

    def _publish(self, peer, topic: str, payload: dict) -> None:
        body = encoded_string(topic) + json.dumps(payload).encode()
        with self._lock:
            try:
                write_packet(peer, 0x30, body)
            except OSError:
                pass

    def _serve(self, peer):
        client_id = ""
        try:
            with peer, peer.makefile("rb") as stream:
                while not self._stopping.is_set():
                    header, body = read_packet(stream)
                    self.packets.append(header)
                    kind = header & 0xF0
                    if kind == 0x10:
                        self.clients += 1
                        write_packet(peer, 0x20, b"\x00\x00" if self._credentials_ok(body) else b"\x00\x05")
                    elif kind == 0x80:
                        filters, position = 0, 2
                        while position < len(body):
                            position += 2 + int.from_bytes(body[position:position + 2], "big") + 1
                            filters += 1
                        write_packet(peer, 0x90, body[:2] + b"\x01" * filters)
                    elif kind == 0x30:
                        topic_end = 2 + int.from_bytes(body[:2], "big")
                        topic = body[2:topic_end].decode()
                        offset = topic_end
                        if header & 0x06:
                            if self.puback:
                                write_packet(peer, 0x40, body[topic_end:topic_end + 2])
                            offset += 2
                        try:
                            payload = json.loads(body[offset:])
                        except ValueError:
                            continue
                        client_id = self._on_publish(peer, topic, payload, client_id)
                    elif kind == 0xC0:
                        write_packet(peer, 0xD0, b"")
                    elif kind == 0xE0:
                        return
        except (EOFError, OSError, IndexError):
            pass

    def _credentials_ok(self, body: bytes) -> bool:
        return body.endswith(encoded_string("elegoo") + encoded_string(self.code))

    def _on_publish(self, peer, topic: str, payload: dict, client_id: str) -> str:
        if topic.endswith("/api_register"):
            client_id = payload["client_id"]
            self._clients.append((peer, client_id))
            self.register_attempts += 1
            if self.register_attempts <= self.registration_ignores:
                return client_id
            if self.registration != "silent":
                self._publish(
                    peer, f"elegoo/{self.serial}/{payload['request_id']}/register_response",
                    {"client_id": client_id, "error": self.registration},
                )
            return client_id
        if not topic.endswith("/api_request") or "method" not in payload:
            return client_id
        method, params, ident = payload["method"], payload.get("params", {}), payload["id"]
        now = time.monotonic()
        self.requests.append((now, method, params))
        reply_topic = topic[: -len("api_request")] + "api_response"
        if self.rate_limit is not None:
            self._recent = [moment for moment in self._recent if now - moment < self.rate_limit.window] + [now]
            if len(self._recent) >= self.rate_limit.count and now >= self._silent_until:
                self._silent_until = now + self.rate_limit.silence
                self.rate_trips += 1
            if now < self._silent_until:
                return client_id
        for push in self.pushes:
            message = dict(push)
            if message.get("id") == "same":
                message["id"] = ident
            self._publish(peer, reply_topic, message)
        action = self.handlers.get(method, self._default(method))
        result = action(params) if callable(action) else action
        if result is DROP:
            return client_id
        delay = 0.0
        if isinstance(result, Delay):
            delay, result = result.seconds, result.reply
        reply = {"id": ident, "method": method, "result": {"error_code": 0, **result}}
        if delay:
            timer = threading.Timer(delay, self._publish, args=(peer, reply_topic, reply))
            timer.daemon = True
            timer.start()
        else:
            self._publish(peer, reply_topic, reply)
        return client_id

    @staticmethod
    def _default(method: int):
        if method == 1002:
            return IDLE_STATUS
        if method == 2005:
            return {"canvas_info": IDLE_STATUS["canvas_info"]}
        return {}

    def inject(self, payload: dict) -> None:
        """Send an unsolicited message on the newest client's reply topic."""
        peer, client_id = self._clients[-1]
        self._publish(peer, f"elegoo/{self.serial}/{client_id}/api_response", payload)

    def count(self, method: int) -> int:
        return sum(1 for _, code, _ in self.requests if code == method)

    def drop_clients(self) -> None:
        """Close every MQTT connection but keep listening, as a printer that reboots or loses its link would."""
        for peer in list(self._connections):
            try:
                peer.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            peer.close()

    def close(self):
        self._stopping.set()
        for peer in list(self._connections):
            try:
                peer.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            peer.close()
        self.listener.close()
        self.http.shutdown()
        self.http.server_close()
        for thread in self._threads:
            thread.join(timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@contextmanager
def printer_endpoints(printer: FakePrinter):
    """Point the plugin's HTTP and MQTT ports at a fake printer and let it use loopback addresses."""
    from centauri_canvas import lan, transfer

    with patch.object(lan, "_HTTP_PORT", printer.http_port), patch.object(lan, "_MQTT_PORT", printer.mqtt_port), \
            patch.object(transfer, "_HTTP_PORT", printer.http_port), patch.object(lan, "_PRIVATE_NETWORKS", LOOPBACK):
        yield
