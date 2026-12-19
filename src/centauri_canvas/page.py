import errno
import os
import re
import sys
from base64 import b64encode
from collections.abc import Callable
from contextlib import closing, nullcontext, suppress
from dataclasses import dataclass
from hashlib import sha256
from html import escape
from http.client import HTTPException
from pathlib import PurePosixPath
from queue import Empty, Full, Queue
from secrets import token_hex
from tempfile import TemporaryFile
from threading import Event, Lock, Thread
from time import monotonic
from typing import BinaryIO

import orca

from . import camera, device, jobs, lan, slicer, transfer
from .camera import iter_frames, open_camera
from .errors import BedLevelingMissing, PrinterRejected, describe
from .lan import (
    Disconnected, LanError, Method, MqttSession, ReplyError, info_guard, open_system_info, read_serial,
    validate_address, validate_target,
)
from .materials import FILAMENTS
from .net import ConnectTimeout
from .telemetry import Action, action_guard, not_ready_reason, read_snapshot, run_action
from .text import clean_text, shorten

_STATUS_INTERVAL = 5.0
_MAX_MISSED_STATUS = 3
_CANVAS_RETRY = 60.0
_PREVIEW_FRAME_INTERVAL = 0.25
_PAGE_TIMEOUT = 150.0
_COMMAND_BACKLOG = 64
_CONTROL_BACKLOG = 8
_WORKER_IDLE = 1.0
TITLE = "Elegoo Centauri Carbon 2 with Canvas LAN"
_PAGE_LOST = f"The {TITLE} tab stopped responding or was disabled, so the printer connection was closed."
_PANEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel.html")
_NO_ROUTE = frozenset({errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN})
_CONFIRMATIONS = {
    Action.PAUSE: "Pause the current print?",
    Action.STOP: "Stop the current print? This cancels the print on the printer.",
    Action.RESUME: "Resume the paused print?",
    Action.REFILL_ON: "Enable Canvas auto-refill on the printer?",
    Action.REFILL_OFF: "Disable Canvas auto-refill on the printer?",
}
_CONTROL_ACTIONS = frozenset({Action.PAUSE, Action.RESUME, Action.STOP})
_UPLOAD_POLL_SECONDS = 20.0
_UPLOAD_POLL_INTERVAL = 2.0
_UPLOAD_LIST = "Choose the file in the list under Upload, files, and printing."
_UPLOAD_NOT_WATCHING = (
    "OrcaSlicer finished an upload, but this tab was not watching when it began, so the plugin cannot tell which "
    f"file it was. {_UPLOAD_LIST}"
)
_UPLOAD_NONE = f"OrcaSlicer finished an upload, but the printer's file list shows no new G-code file. {_UPLOAD_LIST}"
_UPLOAD_SEVERAL = (
    "OrcaSlicer finished an upload, but the printer's file list shows several new or changed G-code files, so the "
    f"plugin cannot tell which one it was. {_UPLOAD_LIST}"
)


@dataclass(frozen=True)
class _UploadEvent:
    """What the lifecycle handler hands to the worker: which upload event, how it ended, OrcaSlicer's error text."""

    started: bool
    ok: bool
    failed: bool
    message: str


@dataclass(frozen=True)
class Work:
    run: Callable[[MqttSession], dict]
    release: Callable[[], None] | None = None


class _Bound:
    """A view of the session whose requests are abandoned as soon as `cancel` is set."""

    def __init__(self, session: MqttSession, cancel: Event):
        self._session = session
        self._cancel = cancel

    def request(self, method: Method, params: dict | None = None, **kwargs) -> dict:
        kwargs.setdefault("cancel", self._cancel)
        return self._session.request(method, params, **kwargs)

    def urgent(self):
        return self._session.urgent()


def _connection_error(error: Exception, port: int | None = None) -> str:
    if isinstance(error, LanError):
        return str(error)
    if isinstance(error, PermissionError):
        return (
            "OrcaSlicer blocked network access to the printer. If a permission prompt appeared, allow it and "
            "select Connect again. Otherwise check this plugin's permissions in OrcaSlicer."
        )
    if isinstance(error, ConnectTimeout):
        return (
            f"Nothing answered on port {error.port} of the printer. Check that LAN Only is on and the printer is "
            "awake, and that this computer can reach it: some routers isolate Wi-Fi clients "
            "(guest, IoT and Wi-Fi 7 MLO networks often do)."
        )
    if isinstance(error, TimeoutError):
        return "The printer accepted the connection but did not answer in time. Check its LAN settings and try again."
    if isinstance(error, ConnectionRefusedError):
        return f"The printer refused the connection{f' on port {port}' if port else ''}. Check that LAN Only is on."
    if isinstance(error, OSError) and error.errno in _NO_ROUTE:
        return "There is no network route to the printer. Check its IP address and that this computer is on the same network."
    return "Could not reach the printer. Check LAN mode and access to ports 80 and 1883."


def _read_panel() -> str:
    """The tab's HTML, read by path.

    importlib.resources would read the same file, but its first call imports several standard-library
    modules. OrcaSlicer's bundled Python has no cached bytecode for them, so Python would write it from
    inside the plugin, and OrcaSlicer's audit hook answers that with a broad file-write permission prompt.
    """
    try:
        with open(_PANEL_PATH, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        from importlib.resources import files  # a loader that is not file based

        return files(__package__).joinpath("panel.html").read_text(encoding="utf-8")


_CSP_OFF_VARIABLE = "CENTAURI_CANVAS_DISABLE_CSP"
_INLINE_SCRIPT = re.compile(r"<script>(.*?)</script>", re.S)


def _content_security_policy(html: str) -> str:
    """A policy that lets only the page's own inline script run and blocks every network request."""
    hashes = " ".join(
        f"'sha256-{b64encode(sha256(script.encode('utf-8')).digest()).decode('ascii')}'"
        for script in _INLINE_SCRIPT.findall(html)
    ) or "'none'"
    return "; ".join((
        "default-src 'none'", f"script-src {hashes}", "style-src 'unsafe-inline'", "img-src data: blob:",
        "media-src blob:", "connect-src 'none'", "form-action 'none'", "base-uri 'none'", "frame-src 'none'",
        "object-src 'none'",
    ))


def _panel_html() -> str:
    html = _read_panel()
    options = "".join(
        f'<option value="{escape(name)}" data-type="{escape(item.type)}" data-code="{item.code}" '
        f'data-min="{item.minimum}" data-max="{item.maximum}">{escape(name)}</option>'
        for name, item in FILAMENTS.items()
    )
    html = html.replace("<!--materials-->", options)
    if os.environ.get(_CSP_OFF_VARIABLE) == "1":
        return html
    meta = f'<meta http-equiv="Content-Security-Policy" content="{_content_security_policy(html)}">'
    return html.replace('<meta charset="utf-8">', f'<meta charset="utf-8">\n  {meta}', 1)


def _scrub(value):
    if isinstance(value, str):
        return clean_text(value, 4096)
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    return value


class ConnectionPage(orca.pages.PagesPluginCapabilityBase):
    def __init__(self):
        super().__init__()
        self._lock = Lock()
        self._commands: Queue[Callable[[], None]] = Queue(maxsize=_COMMAND_BACKLOG)
        self._control_commands: Queue[Callable[[], None]] = Queue(maxsize=_CONTROL_BACKLOG)
        self._worker: Thread | None = None
        self._control_worker: Thread | None = None
        self._stopping = Event()
        self._stop_epoch = 0
        self._cancel: Event | None = None
        self._session: MqttSession | None = None
        self._access_code: str | None = None
        self._end_reason: str | None = None
        self._running = 0
        self._controls: set[Action] = set()
        self._z_floor = device.ZFloor()
        self._poll_now = False
        self._page_seen = monotonic()
        self._storage_dir: str | None = None
        self._upload: transfer.UploadStage | None = None
        self._upload_id = ""
        self._transfer_cancel: Event | None = None
        self._upload_baseline: tuple[Event, dict[str, tuple]] | None = None
        self._download: BinaryIO | None = None
        self._camera_cancel: Event | None = None
        self._camera_sequence = 0
        self._camera_frame: tuple[int, str] | None = None
        self._state = {
            "address": "",
            "phase": "disconnected",
            "message": "Connect to the printer to view its LAN status.",
            "snapshot": None,
            "stale": False,
            "action_pending": False,
            "controls_pending": [],
            "notice": "",
            "files": None,
            "file_detail": None,
            "level_offer": None,
            "history": [],
            "attributes": None,
            "filament": None,
            "slicer_sync": None,
            "upload": None,
            "uploaded": None,
            "observed_upload": None,
            "download": None,
            "transfer_busy": False,
            "camera_phase": "stopped",
            "camera_message": "Start the camera to view the local feed.",
        }

    def get_name(self):
        return TITLE

    def get_ui(self):
        # The host calls this with the plugin's context; resolving the storage folder here keeps
        # that (small) filesystem call out of the script-message handler.
        with suppress(LanError):
            self._resolve_storage()
        return _panel_html()

    def on_unload(self):
        self._stopping.set()
        self._disconnect()
        self._stop_camera()

    def on_lifecycle_event(self, event, ctx):
        # OrcaSlicer raises upload events on its upload thread and waits for this call, so it only writes one
        # log line and queues a record. The printer is read and the tab told from the commands worker, and
        # nothing at all is queued while the tab is not connected.
        try:
            started = event == orca.LifecycleEvent.UploadStarted
            if not started and event != orca.LifecycleEvent.UploadFinished:
                return
            code = ctx.code
            ok, failed = code == orca.LifecycleEvtCode.Ok, code == orca.LifecycleEvtCode.Error
            self._log_upload_event(started, "Ok" if ok else "Error" if failed else "Warn")
            if self._stopping.is_set() or self._state["phase"] != "connected":
                return
            record = _UploadEvent(started, ok, failed, clean_text(ctx.msg, 300) if failed else "")
            self._enqueue(lambda: self._observe_upload(record))
        except Exception as error:
            with suppress(Exception):
                self._note(error)

    @staticmethod
    def _log_upload_event(started: bool, code: str) -> None:
        # Only the event and its code: whether OrcaSlicer's upload events reach this plugin is what the log
        # answers, and the file name and path stay out of it.
        if sys.stderr is not None:
            sys.stderr.write(
                f"{TITLE}: OrcaSlicer upload event {'UploadStarted' if started else 'UploadFinished'}, code {code}\n"
            )

    def _observe_upload(self, record: _UploadEvent) -> None:
        """Read the printer's file list around an upload made with OrcaSlicer's own Print button and offer the new file.

        Runs on the commands worker and only reads. The file is inspected and shown in the tab; a print starts
        only when the user chooses it there, through the usual mapping, native confirmation and readiness checks.
        """
        with self._lock:
            session, owner = self._session, self._cancel
            if self._state["phase"] != "connected" or session is None or owner is None:
                return
            baseline, self._upload_baseline = self._upload_baseline, None
            idle = not (self._state["action_pending"] or self._upload is not None or self._transfer_cancel is not None)
        lane = _Bound(session, owner)
        try:
            if not record.started:
                self._offer_upload(lane, owner, record, baseline)
            elif idle:
                marks = jobs.file_marks(jobs.scan_files(lane, "local"))
                with self._lock:
                    if owner is self._cancel and not owner.is_set():
                        self._upload_baseline = owner, marks
        except Disconnected:
            return
        except (LanError, OSError, HTTPException) as error:
            # A baseline that could not be read is reported when the upload finishes, not in the middle of it.
            if not record.started:
                self._offer(owner, notice=_connection_error(error))

    def _offer_upload(
        self, lane: _Bound, owner: Event, record: _UploadEvent, baseline: tuple[Event, dict[str, tuple]] | None,
    ) -> None:
        if not record.ok:
            if record.failed:
                self._offer(owner, notice=(
                    f"OrcaSlicer reported an upload error: {record.message}" if record.message
                    else "OrcaSlicer reported that the upload failed."
                ))
            return
        if baseline is None or baseline[0] is not owner:
            self._offer(owner, notice=_UPLOAD_NOT_WATCHING)
            return
        found = self._poll_for_new_file(lane, owner, baseline[1])
        if len(found) != 1:
            self._offer(owner, notice=_UPLOAD_SEVERAL if found else _UPLOAD_NONE)
            return
        try:
            detail = jobs.inspect_file(lane, "local", found[0]["path"])
        except (LanError, OSError, HTTPException) as error:
            self._offer(owner, uploaded=found[0]["name"], files=None, notice=_connection_error(error))
            return
        name = shorten(detail["name"])
        offered = self._offer(
            owner, uploaded=detail["name"], files=None, file_detail=detail,
            observed_upload={"path": detail["path"], "name": detail["name"]},
            notice=f"OrcaSlicer uploaded {name}. Choose the filament and start it under Upload, files, and printing.",
        )
        if offered:
            self._notify_upload(name)

    @staticmethod
    def _poll_for_new_file(lane: _Bound, owner: Event, before: dict[str, tuple]) -> list[dict]:
        """Read the list again until a sliced file is new or changed, for at most `_UPLOAD_POLL_SECONDS`."""
        deadline = monotonic() + _UPLOAD_POLL_SECONDS
        while True:
            found = jobs.new_or_changed(before, jobs.scan_files(lane, "local"))
            if found or monotonic() >= deadline:
                return found
            if owner.wait(_UPLOAD_POLL_INTERVAL):
                raise Disconnected

    def _offer(self, owner: Event, **changes) -> bool:
        """Tell the tab what became of an observed upload, unless the session it was read through has ended."""
        with self._lock:
            if owner is not self._cancel or owner.is_set():
                return False
            self._emit(**changes)
            return True

    @staticmethod
    def _notify_upload(name: str) -> None:
        # One OrcaSlicer notification, from a plugin thread and outside the page lock. It names the printer-side
        # file and carries no path.
        with suppress(Exception):
            ui = orca.host.ui
            ui.push_notification(
                ui.NotificationLevel.RegularNotificationLevel,
                f"{name} was uploaded to the printer. Open the {TITLE} tab to choose filament and start.",
            )

    # The host calls on_message on its UI thread: it only routes. Network access, native
    # dialogs and file work all happen on plugin threads.
    def on_message(self, data):
        self._page_seen = monotonic()
        if not isinstance(data, dict) or not isinstance(action := data.get("action"), str):
            return
        try:
            self._route(action, data)
        except Exception as error:
            self._note(error)
            self._update(notice="The plugin hit an unexpected error. See the OrcaSlicer Python log.")

    def _route(self, action: str, data: dict) -> None:
        if action == "ready":
            self._update()
        elif action == "alive":
            return
        elif action == "connect":
            self._connect(data.get("address"), data.get("accessCode"))
        elif action == "disconnect":
            self._disconnect()
        elif action == "start-camera":
            self._start_camera(data.get("address"))
        elif action == "stop-camera":
            self._stop_camera()
        elif action == "camera-frame":
            self._send_camera_frame(data.get("after"))
        elif action == "cancel-transfer":
            self._cancel_transfer()
        elif action in ("operation", "upload-begin", "upload-chunk", "upload-end", "download-chunk"):
            self._enqueue(lambda: self._handle(action, data))
        else:
            try:
                control = Action(action)
            except ValueError:
                self._update(notice="That printer action is not supported.")
                return
            # Pause, resume and stop have their own worker so nothing queued for staging or a
            # dialog on the general worker can hold them back.
            self._enqueue(lambda: self._confirm_control(control), control=control in _CONTROL_ACTIONS)

    def _handle(self, action: str, data: dict) -> None:
        if action == "operation":
            self._operation(data)
        elif action == "upload-begin":
            self._stage_upload(data)
        elif action == "upload-chunk":
            self._receive_upload(data)
        elif action == "upload-end":
            self._finish_upload(data.get("id"))
        elif action == "download-chunk":
            self._send_download(data)

    def _emit(self, **changes) -> None:
        self._state.update(changes)
        self._post(self._state.copy())

    def _update(self, **changes) -> None:
        with self._lock:
            self._emit(**changes)

    def _post(self, payload: dict) -> None:
        try:
            self.post_message(payload)
        except Exception:
            with suppress(Exception):
                self.post_message(_scrub(payload))

    @staticmethod
    def _note(error: BaseException) -> None:
        if sys.stderr is not None:
            sys.stderr.write(f"{TITLE}: unexpected {describe(error)}\n")

    def _page_lost(self) -> bool:
        return monotonic() - self._page_seen > _PAGE_TIMEOUT

    def _resolve_storage(self) -> str:
        if self._storage_dir is None:
            try:
                self._storage_dir = str(orca.host.plugin.storage())
            except Exception:
                raise LanError("OrcaSlicer could not provide the plugin's storage folder.") from None
        return self._storage_dir

    def _enqueue(self, task: Callable[[], None], *, control: bool = False) -> None:
        queue = self._control_commands if control else self._commands
        with self._lock:
            worker = self._control_worker if control else self._worker
            if worker is None or not worker.is_alive():
                worker = Thread(
                    target=self._run_commands, args=(queue,), name="cc2-controls" if control else "cc2-commands",
                    daemon=True,
                )
                problem = self._start(worker)
                if problem:
                    self._emit(notice=problem)
                    return
                if control:
                    self._control_worker = worker
                else:
                    self._worker = worker
            # Queued under the lock, which an idle worker also holds when it retires, so the task is never stranded.
            try:
                queue.put_nowait(task)
            except Full:
                self._emit(notice="The plugin is busy. Try again in a moment.")

    def _run_commands(self, queue: Queue) -> None:
        """Run queued tasks in order. The worker ends on unload, or when idle after the page was lost."""
        while not self._stopping.is_set():
            try:
                task = queue.get(timeout=_WORKER_IDLE)
            except Empty:
                lost = self._page_lost()
                with self._lock:
                    if lost and queue.empty():
                        if queue is self._control_commands:
                            self._control_worker = None
                        else:
                            self._worker = None
                        return
                continue
            try:
                task()
            except Exception as error:
                self._note(error)
                self._update(notice="The plugin hit an unexpected error. See the OrcaSlicer Python log.")
            finally:
                queue.task_done()

    @staticmethod
    def _start(thread: Thread) -> str | None:
        try:
            thread.start()
        except PermissionError:
            return "OrcaSlicer denied this plugin permission to run background threads."
        except (RuntimeError, OSError):
            return "OrcaSlicer could not start a plugin worker thread."
        return None

    def _disconnect(self, reason: str = "Disconnected.") -> None:
        with self._lock:
            cancel = self._cancel
            if cancel is None:
                return
            transfer_cancel = self._transfer_cancel
            if self._end_reason is None:
                self._end_reason = reason
            self._emit(phase="disconnecting", message="Disconnecting...", snapshot=None, notice="")
        cancel.set()
        if transfer_cancel is not None:
            transfer_cancel.set()

    def _closed(self, cancel: Event, message: str) -> None:
        with self._lock:
            if cancel is not self._cancel:
                return
            text = self._end_reason or message
            if self._running:
                text += " Check the printer before repeating the last control."
            transfer_cancel = self._transfer_cancel
            self._cancel = None
            self._session = None
            self._access_code = None
            self._end_reason = None
            self._running = 0
            self._controls.clear()
            self._z_floor = device.ZFloor()
            self._transfer_cancel = None
            self._upload_baseline = None
            files_to_close = [self._upload, self._download]
            self._upload = None
            self._download = None
            self._emit(
                phase="disconnected", message=text, snapshot=None, stale=False, action_pending=False,
                controls_pending=[], files=None, file_detail=None, level_offer=None, history=[],
                attributes=None, filament=None, slicer_sync=None, upload=None, uploaded=None,
                observed_upload=None, download=None, transfer_busy=False,
            )
        cancel.set()
        if transfer_cancel is not None:
            transfer_cancel.set()
        # Closing a file can wait on a stalled disk, so it never happens while the page lock is held.
        for item in files_to_close:
            if item is not None:
                with suppress(OSError, ValueError):
                    item.close()

    def _check_address(self, address: str) -> None:
        if (self._cancel is not None or self._camera_cancel is not None) and address != self._state["address"]:
            raise LanError("Disconnect the printer and stop the camera before changing the IP address.")

    def _connect(self, address: object, access_code: object) -> None:
        with self._lock:
            if self._cancel is not None:
                return
            try:
                ip, code = validate_target(address, access_code)
                self._check_address(ip)
            except LanError as error:
                self._emit(message=str(error))
                return
            cancel = self._cancel = Event()
            self._access_code = code
            self._end_reason = None
            self._emit(address=ip, phase="connecting", message="Connecting over the LAN...", notice="")
        problem = self._start(Thread(target=self._monitor, args=(ip, code, cancel), name="cc2-monitor", daemon=True))
        if problem:
            self._closed(cancel, problem)

    def _monitor(self, ip: str, code: str, cancel: Event) -> None:
        message = "The LAN session ended unexpectedly. See the OrcaSlicer Python log."
        session = None
        port = lan._HTTP_PORT
        try:
            with closing(open_system_info(ip, code, info_guard(cancel))) as connection:
                serial = read_serial(connection)
            port = lan._MQTT_PORT
            session = MqttSession(cancel)
            session.connect(ip, code)
            session.register(serial)
            with self._lock:
                if cancel is not self._cancel:
                    raise Disconnected
                self._session = session
            self._poll_loop(session, cancel)
            message = "Disconnected."
        except Disconnected:
            message = "Disconnected."
        except (LanError, OSError, HTTPException) as error:
            message = _connection_error(error, port)
        except Exception as error:
            self._note(error)
        finally:
            cancel.set()
            try:
                if session is not None:
                    session.close()
            finally:
                self._closed(cancel, message)

    def _poll_loop(self, session: MqttSession, cancel: Event) -> None:
        next_status = 0.0
        canvas_after = 0.0
        canvas_error = ""
        missed = 0
        while not cancel.is_set():
            if self._page_lost():
                self._disconnect(_PAGE_LOST)
                return
            if monotonic() >= next_status or self._poll_now:
                self._poll_now = False
                # A printer that never answers the Canvas request would otherwise stretch every
                # poll by its acknowledgement time, so a failed request is not repeated for a while.
                with_canvas = monotonic() >= canvas_after
                try:
                    snapshot = read_snapshot(session, include_canvas=with_canvas)
                except PrinterRejected:
                    raise
                except ReplyError:
                    missed += 1
                    if missed >= _MAX_MISSED_STATUS:
                        raise LanError("The printer stopped answering status requests.") from None
                    self._update(stale=True, message="The printer did not answer the last status request. Retrying...")
                else:
                    missed = 0
                    if with_canvas or snapshot["canvas"] is not None:
                        canvas_error = snapshot["canvas_error"]
                        canvas_after = monotonic() + _CANVAS_RETRY if canvas_error else 0.0
                    else:
                        snapshot = {**snapshot, "canvas_error": canvas_error}
                    with self._lock:
                        if not cancel.is_set():
                            self._emit(
                                phase="connected", message="Connected directly to the printer.",
                                snapshot=snapshot, stale=False,
                            )
                next_status = monotonic() + _STATUS_INTERVAL
            cancel.wait(0.1)

    def _start_camera(self, address: object) -> None:
        with self._lock:
            if self._camera_cancel is not None:
                return
            try:
                ip = validate_address(address)
                self._check_address(ip)
            except LanError as error:
                self._emit(camera_message=str(error))
                return
            cancel = self._camera_cancel = Event()
            self._emit(address=ip, camera_phase="starting", camera_message="Opening the local camera...")
        problem = self._start(Thread(target=self._camera_worker, args=(ip, cancel), name="cc2-camera", daemon=True))
        if problem:
            self._camera_closed(cancel, problem)

    def _stop_camera(self) -> None:
        with self._lock:
            cancel = self._camera_cancel
            if cancel is None:
                return
            self._camera_frame = None
            self._emit(camera_phase="stopping", camera_message="Stopping the camera...")
        cancel.set()

    def _camera_closed(self, cancel: Event, message: str) -> None:
        with self._lock:
            if cancel is not self._camera_cancel:
                return
            self._camera_cancel = None
            self._camera_frame = None
            self._emit(camera_phase="stopped", camera_message=message)

    def _send_camera_frame(self, after: object) -> None:
        with self._lock:
            frame = self._camera_frame
            if frame is None or (type(after) is int and after == frame[0]):
                self._post({"kind": "camera-frame"})
            else:
                self._post({"kind": "camera-frame", "sequence": frame[0], "jpeg": frame[1]})

    def _camera_path(self, ip: str, cancel: Event) -> str:
        """The stream path the printer reports (method 1042) when connected, else the default."""
        with self._lock:
            session = self._session if self._state["phase"] == "connected" and self._state["address"] == ip else None
        if session is None or not camera.ASK_PRINTER_FOR_STREAM:
            return camera.DEFAULT_PATH
        try:
            reported = session.request(Method.CAMERA_URL, cancel=cancel).get("url")
        except LanError:
            return camera.DEFAULT_PATH
        except Disconnected:
            if cancel.is_set():
                raise
            return camera.DEFAULT_PATH
        return camera.stream_path(ip, reported) or camera.DEFAULT_PATH

    def _camera_worker(self, ip: str, cancel: Event) -> None:
        message = "The camera stopped unexpectedly. See the OrcaSlicer Python log."
        try:
            next_frame = 0.0
            path = self._camera_path(ip, cancel)
            with closing(open_camera(ip, cancel, path)) as connection, closing(iter_frames(connection, cancel)) as frames:
                for jpeg in frames:
                    if self._page_lost():
                        cancel.set()
                        message = _PAGE_LOST
                        break
                    now = monotonic()
                    if now < next_frame:
                        continue
                    encoded = b64encode(jpeg).decode("ascii")
                    with self._lock:
                        if cancel.is_set():
                            break
                        self._camera_sequence += 1
                        self._camera_frame = self._camera_sequence, encoded
                        if self._state["camera_phase"] != "live":
                            self._emit(camera_phase="live", camera_message="Live camera over LAN.")
                    next_frame = now + _PREVIEW_FRAME_INTERVAL
            if message == _PAGE_LOST:
                pass
            elif cancel.is_set():
                message = "Camera preview stopped."
            else:
                message = "The printer ended the camera stream."
        except Disconnected:
            message = "Camera preview stopped."
        except (LanError, HTTPException, OSError) as error:
            message = "Camera preview stopped." if cancel.is_set() else self._camera_error(error)
        except Exception as error:
            self._note(error)
        finally:
            self._camera_closed(cancel, message)

    @staticmethod
    def _camera_error(error: Exception) -> str:
        if isinstance(error, LanError):
            return str(error)
        if isinstance(error, PermissionError):
            return (
                "OrcaSlicer blocked network access to the camera. If a permission prompt appeared, allow it "
                "and select Start camera again."
            )
        if isinstance(error, TimeoutError):
            return "The camera timed out. Check that the camera is fitted and available in LAN mode."
        return "Cannot reach the local camera on port 8080. Availability depends on camera hardware and firmware."

    def _confirm(self, prompt: str) -> str | None:
        try:
            return orca.host.ui.message(prompt, title=TITLE, buttons="yes_no", icon="warning")
        except Exception:
            return None

    def _confirm_control(self, action: Action) -> None:
        with self._lock:
            snapshot = self._state["snapshot"]
            if snapshot is None:
                self._emit(notice="Connect to the printer before sending a control.")
                return
            guard = action_guard(snapshot, action)
            if guard is None:
                self._emit(notice="This control is not available in the current printer state.")
                return

        epoch = self._stop_epoch

        def run(session: MqttSession) -> dict:
            # A stop confirmed after this command was must not be followed by a late pause or resume.
            run_action(session, action, guard, lambda: action == Action.STOP or epoch == self._stop_epoch)
            return {"notice": "Printer acknowledged the command."}

        self._submit(Work(run), _CONFIRMATIONS[action], control=action if action in _CONTROL_ACTIONS else None)

    def _submit(
        self, work: Work, prompt: str = "", *, control: Action | None = None, transfer_cancel: Event | None = None,
    ) -> bool:
        """Ask for native confirmation unless there is no prompt, then run the work on its lane. Runs on the commands worker.

        Pause, resume and stop use their own lane so they stay available while a transfer or a long
        acknowledgement is in progress. Everything else shares one lane, one operation at a time.
        """
        with self._lock:
            session, cancel = self._session, self._cancel
            if self._state["phase"] != "connected" or session is None or cancel is None:
                self._emit(notice="Connect to the printer before sending a command.")
                return False
            if control is not None:
                if control in self._controls or (control != Action.STOP and self._controls):
                    self._emit(notice="A pause, resume or stop request is still waiting for the printer.")
                    return False
                self._controls.add(control)
                self._emit(controls_pending=sorted(item.value for item in self._controls))
            else:
                if (
                    self._state["action_pending"] or self._upload is not None
                    or self._transfer_cancel is not transfer_cancel
                ):
                    if not self._state["action_pending"]:
                        self._emit(notice="Connect to the printer and finish any current transfer before continuing.")
                    return False
                self._emit(action_pending=True, notice="")
        choice = self._confirm(prompt) if prompt else "yes"
        with self._lock:
            if cancel is not self._cancel or self._state["phase"] != "connected":
                return False
            if choice != "yes":
                changes = {
                    "notice": "No command was sent." if choice is not None else "OrcaSlicer could not confirm the command.",
                }
                if control is not None:
                    self._controls.discard(control)
                    changes["controls_pending"] = sorted(item.value for item in self._controls)
                else:
                    changes["action_pending"] = False
                self._emit(**changes)
                return False
            if control == Action.STOP:
                self._stop_epoch += 1
            self._running += 1
        problem = self._start(Thread(
            target=self._execute, args=(work, session, cancel, control, transfer_cancel), name="cc2-work", daemon=True,
        ))
        if problem:
            self._finish_work(work, cancel, control, {"notice": problem})
        return True

    def _execute(
        self, work: Work, session: MqttSession, cancel: Event, control: Action | None,
        transfer_cancel: Event | None = None,
    ) -> None:
        changes: dict = {}
        if cancel.is_set():
            # The session ended after the user confirmed, so nothing may run on its behalf.
            self._finish_work(work, cancel, control, changes)
            return
        try:
            urgency = session.urgent() if control is not None and hasattr(session, "urgent") else nullcontext()
            lane = _Bound(session, transfer_cancel) if transfer_cancel is not None else session
            with urgency:
                changes = work.run(lane)
        except Disconnected:
            if not cancel.is_set():
                changes = {"notice": "The transfer was canceled."}
        except (LanError, OSError, HTTPException) as error:
            changes = {"notice": _connection_error(error)}
        except Exception as error:
            self._note(error)
            changes = {"notice": "The operation failed unexpectedly. See the OrcaSlicer Python log."}
        self._finish_work(work, cancel, control, changes)

    def _finish_work(self, work: Work, cancel: Event, control: Action | None, changes: dict) -> None:
        if work.release is not None:
            try:
                work.release()
            except Exception as error:
                self._note(error)
        with self._lock:
            if cancel is not self._cancel:
                return
            self._running = max(0, self._running - 1)
            if control is not None:
                self._controls.discard(control)
                changes = {**changes, "controls_pending": sorted(item.value for item in self._controls)}
            else:
                changes = {**changes, "action_pending": False}
            self._poll_now = True
            self._emit(**changes)

    def _operation(self, data: dict) -> None:
        name = data.get("operation")
        if not isinstance(name, str):
            return
        with self._lock:
            selected = self._state["file_detail"]
            snapshot = self._state["snapshot"]
            history = self._state["history"]
            address = self._state["address"]
            level_offer = self._state["level_offer"]
        prompt = ""
        try:
            if name == "list-files":
                run = lambda session: {"files": jobs.list_files(session, data), "file_detail": None}
            elif name == "inspect-file":
                storage = jobs.storage_name(data.get("storage"))
                path = jobs.file_path(data.get("path"), storage)
                run = lambda session: {"file_detail": jobs.inspect_file(session, storage, path)}
            elif name == "attributes":
                run = lambda session: {"attributes": device.attributes(session)}
            elif name == "external-filament":
                run = lambda session: {"filament": device.external_filament(session)}
            elif name == "history":
                run = lambda session: {"history": jobs.history(session)}
            elif name == "sync-options":
                self._sync_options(data, snapshot)
                return
            elif name == "sync-assign":
                self._sync_assign(data, snapshot)
                return
            elif name == "generate-video":
                entry = jobs.current_history_row(history, data.get("id"))
                if not entry or entry["video_status"] != 1 or not entry["video"]:
                    raise LanError("The selected print does not have a time-lapse ready for generation.")
                media_name = transfer.local_media_name(entry["video"], address)
                prompt = f"Generate the recorded time-lapse for {shorten(entry['name'])} on the printer?"

                def run(session):
                    if jobs.current_history_row(jobs.history(session), entry["id"]) != entry:
                        raise ReplyError("The print history changed. Reload it before generating a video.")
                    if reason := not_ready_reason(read_snapshot(session, include_canvas=False), allow_finished=True):
                        raise ReplyError(f"{reason} No time-lapse was requested.")
                    session.request(Method.EXPORT_TIMELAPSE, {"url": media_name})
                    return {"notice": "The printer accepted time-lapse generation. Reload history when it finishes."}
            elif name == "delete-history":
                entry = jobs.current_history_row(history, data.get("id"))
                if not entry:
                    raise LanError("Load and select a print history entry first.")
                prompt = (
                    f"Delete the history entry for {shorten(entry['name'])} on the printer? "
                    "This removes only the history record; a generated time-lapse file can stay on the printer."
                )

                def run(session):
                    return {"history": jobs.delete_history(session, entry), "notice": "The printer acknowledged history deletion."}
            elif name in ("download-file", "download-video"):
                self._start_download(name, data)
                return
            elif name == "start-print":
                if not selected or not selected["printable"]:
                    raise LanError("Inspect a sliced printer file before starting it.")
                if selected["path"] != data.get("file"):
                    raise LanError("The inspected file changed. Review it before starting.")
                if data.get("force_level", False) is True and level_offer != selected["path"]:
                    raise LanError("Forced bed leveling is offered only after the printer reports missing leveling data.")
                prompt = jobs.start_prompt(selected, data, snapshot)

                def run(session):
                    try:
                        jobs.start_stored_print(session, selected, data)
                    except BedLevelingMissing as error:
                        return {"notice": str(error), "level_offer": selected["path"]}
                    return {
                        "notice": "The printer accepted the start request. Watch the printer for progress.",
                        "level_offer": None,
                    }
            elif name == "delete-file":
                if not selected or selected["path"] != data.get("file"):
                    raise LanError("Inspect the file before deleting it.")
                prompt = (
                    f"Delete {shorten(selected['name'])} ({jobs.storage_label(selected['storage'])}: "
                    f"{shorten(selected['path'], 80)}) from printer storage? This cannot be undone."
                )

                def run(session):
                    jobs.delete_file(session, selected)
                    return {"file_detail": None, "files": None, "notice": "The printer acknowledged file deletion."}
            else:
                control = device.make_control(name, data)
                expected_job = snapshot["job"]["filename"] if snapshot else ""
                prompt = control.prompt

                def run(session):
                    device.execute_control(session, control, expected_job, self._z_floor)
                    changes = {"notice": "Printer acknowledged the command."}
                    if control.method == Method.RENAME:
                        changes["attributes"] = None
                    if control.method == Method.SET_EXTERNAL_FILAMENT:
                        changes["filament"] = None
                    return changes
        except LanError as error:
            self._update(notice=str(error))
            return
        self._submit(Work(run), prompt)

    def _sync_options(self, data: dict, snapshot: dict | None) -> None:
        tray = slicer.canvas_tray(snapshot, data.get("canvas"), data.get("tray"))
        try:
            options = slicer.matching_presets(orca.host, tray)
        except Exception:
            raise LanError("OrcaSlicer could not read the active project's filament presets.") from None
        self._update(slicer_sync={
            **options, "canvas": data["canvas"], "tray_id": data["tray"], "material": tray["material"],
        }, notice="")

    def _sync_assign(self, data: dict, snapshot: dict | None) -> None:
        with self._lock:
            options = self._state["slicer_sync"]
        slot = data.get("slot")
        selected = data.get("preset")
        if not options or type(slot) is not int or not 1 <= slot <= len(options["slots"]) or selected not in options["presets"]:
            raise LanError("Choose a project filament slot and an existing matching OrcaSlicer preset.")
        tray = slicer.canvas_tray(snapshot, options["canvas"], options["tray_id"])
        if tray["material"] != options["material"]:
            raise LanError("Canvas material changed. Find matching presets again.")
        try:
            current = slicer.matching_presets(orca.host, tray)
        except Exception:
            raise LanError("OrcaSlicer could not read the active project's filament presets.") from None
        if current != {"slots": options["slots"], "presets": options["presets"]}:
            raise LanError("The OrcaSlicer filament list changed. Find matching presets again.")

        def run(_session):
            slicer.assign_filament_preset(orca.host, slot, selected)
            return {"slicer_sync": None, "notice": f"OrcaSlicer assigned the selected preset to filament slot {slot}."}

        self._submit(
            Work(run),
            f"Assign {shorten(selected)} to OrcaSlicer filament slot {slot}? This does not change Canvas or project colors.",
        )

    def _transfer_context(self) -> tuple[str, str, Event]:
        cancel = self._cancel
        if (
            cancel is None or self._state["phase"] != "connected" or self._access_code is None
            or self._state["action_pending"] or self._transfer_cancel is not None
        ):
            raise LanError("Connect to the CC2 and finish the current operation before transferring a file.")
        return self._state["address"], self._access_code, cancel

    def _stage_upload(self, data: dict) -> None:
        stage_file = None
        try:
            size = data.get("size")
            if type(size) is not int or not 0 < size <= transfer.UPLOAD_LIMIT:
                raise LanError("Choose a nonempty sliced file no larger than 512MiB.")
            filename = transfer.new_upload_name(data.get("name"))
            with self._lock:
                _, _, owner = self._transfer_context()
                if self._upload is not None:
                    raise LanError("An upload is already being prepared.")
            choice = self._confirm(
                f"Upload {shorten(data['name'])} ({size:,} bytes) to the printer's internal storage? "
                "It is stored under a new unique name and no print is started."
            )
            if choice != "yes":
                self._update(notice="No command was sent." if choice is not None else "OrcaSlicer could not confirm the command.")
                return
            stage_file = TemporaryFile(mode="w+b", dir=self._resolve_storage())
            with self._lock:
                _, _, current = self._transfer_context()
                if current is not owner or self._upload is not None:
                    raise LanError("The connection changed before the upload could start.")
                self._upload = transfer.UploadStage(stage_file, filename, size)
                self._upload_id = token_hex(8)
                self._emit(upload={"id": self._upload_id, "phase": "staging", "bytes": 0, "total": size}, notice="")
        except (LanError, OSError, RuntimeError) as error:
            if stage_file is not None:
                stage_file.close()
            message = str(error) if isinstance(error, LanError) else "OrcaSlicer could not stage the selected file."
            self._update(notice=message)

    def _receive_upload(self, data: dict) -> None:
        with self._lock:
            stage, upload_id = self._upload, self._upload_id
        if stage is None or data.get("id") != upload_id:
            return
        try:
            # The write can wait on a slow disk, so it never happens while the page lock is held.
            offset = stage.append(data.get("offset"), data.get("data"))
        except (LanError, OSError, ValueError) as error:
            with self._lock:
                if self._upload is stage:
                    self._upload = None
                    self._emit(
                        upload=None, notice=str(error) if isinstance(error, LanError) else "Could not stage the next chunk.",
                    )
            with suppress(OSError, ValueError):
                stage.close()
            return
        with self._lock:
            if self._upload is not stage:
                return
            state = {"id": upload_id, "phase": "staging", "bytes": offset, "total": stage.size}
            self._state["upload"] = state
            self._post({"kind": "upload-ack", "upload": state})

    def _finish_upload(self, upload_id: object) -> None:
        refused = False
        with self._lock:
            stage = self._upload
            if stage is None or upload_id != self._upload_id:
                return
            self._upload = None
            try:
                ip, code, owner = self._transfer_context()
                if stage.received != stage.size:
                    raise LanError("The sliced file was not received completely.")
            except LanError as error:
                self._emit(upload=None, notice=str(error))
                refused = True
            else:
                self._transfer_cancel = stage.cancel
                self._emit(upload={"phase": "sending", "bytes": 0, "total": stage.size}, transfer_busy=True)
        if refused:
            with suppress(OSError, ValueError):
                stage.close()
            return
        link = {"connection": None}

        def progress(offset: int) -> None:
            with self._lock:
                if self._cancel is not owner or self._transfer_cancel is not stage.cancel:
                    return
                self._emit(upload={"phase": "sending", "bytes": offset, "total": stage.size})

        def run(session: MqttSession) -> dict:
            if reason := not_ready_reason(read_snapshot(session, include_canvas=False), allow_finished=True):
                raise ReplyError(f"{reason} Nothing was uploaded.")
            link["connection"] = transfer.open_transfer(ip, stage.cancel)
            transfer.upload(link["connection"], code, stage, progress)
            return {"uploaded": stage.filename, "files": None, "notice": "Upload complete. No print was started."}

        def release() -> None:
            try:
                if link["connection"] is not None:
                    link["connection"].close()
            finally:
                try:
                    stage.close()
                finally:
                    self._end_transfer(owner)

        if not self._submit(Work(run, release), transfer_cancel=stage.cancel):
            release()

    def _cancel_transfer(self) -> None:
        with self._lock:
            stage, self._upload = self._upload, None
            cancel = self._transfer_cancel
            if stage is not None:
                self._emit(upload=None, notice="Upload canceled before sending any bytes to the printer.")
            if cancel is not None:
                self._emit(notice="Canceling the transfer. Check printer storage for a partial upload.")
        if cancel is not None:
            cancel.set()
        if stage is not None:
            self._enqueue(stage.close)

    def _end_transfer(self, owner: Event) -> None:
        with self._lock:
            if self._cancel is owner:
                self._transfer_cancel = None
                self._emit(upload=None, transfer_busy=False)

    def _start_download(self, name: str, data: dict) -> None:
        with self._lock:
            ip, code, owner = self._transfer_context()
            if self._upload is not None:
                raise LanError("Finish the upload before downloading a file.")
            selected = self._state["file_detail"]
            video = None
            if name == "download-file":
                if not selected or data.get("file") != selected["path"]:
                    raise LanError("Inspect a printer file before downloading it.")
                running = self._state["snapshot"]
                if running and running["state_code"] == 2 and running["job"]["filename"] and (
                    PurePosixPath(running["job"]["filename"]).name == selected["name"]
                ):
                    raise LanError("The printer does not send the file it is printing. Download it after the print ends.")
                path = transfer.file_download_path(selected["storage"], selected["path"])
                filename = transfer.download_name(selected["name"])
            else:
                video = jobs.current_history_row(self._state["history"], data.get("id"))
                if not video or not video["video"] or video["video_status"] != 2:
                    raise LanError("The printer has not reported a generated time-lapse for this job.")
                media_name = transfer.local_media_name(video["video"], ip)
                if not media_name.lower().endswith(".mp4"):
                    raise LanError("The printer did not report a local MP4.")
                path = transfer.file_download_path("local", media_name)
                filename = "cc2-timelapse.mp4"
            cancel = self._transfer_cancel = Event()
            self._emit(transfer_busy=True, download=None)
            previous, self._download = self._download, None
        if previous is not None:
            with suppress(OSError, ValueError):
                previous.close()
        target = None
        keep_file = False
        link = {"connection": None}

        def release() -> None:
            try:
                if link["connection"] is not None:
                    link["connection"].close()
            finally:
                try:
                    if not keep_file and target is not None:
                        target.close()
                finally:
                    self._end_transfer(owner)

        try:
            target = TemporaryFile(mode="w+b", dir=self._resolve_storage())
        except (LanError, OSError, RuntimeError) as error:
            self._end_transfer(owner)
            self._update(notice=str(error) if isinstance(error, LanError) else "OrcaSlicer could not stage the download.")
            return

        def run(session: MqttSession) -> dict:
            nonlocal keep_file
            if video and (reason := not_ready_reason(read_snapshot(session, include_canvas=False), allow_finished=True)):
                raise ReplyError(f"{reason} The time-lapse was not downloaded.")
            link["connection"] = transfer.open_transfer(ip, cancel)
            try:
                for chunk in transfer.download_chunks(link["connection"], code, path, cancel):
                    target.write(chunk)
            except TimeoutError:
                raise LanError(
                    "The printer did not send the file. It may no longer exist, or the printer may be using it."
                ) from None
            ready = {"id": token_hex(8), "filename": filename, "bytes": target.tell(), "video": video is not None}
            with self._lock:
                if cancel.is_set() or self._cancel is not owner:
                    raise Disconnected
                self._download = target
                keep_file = True
                self._emit(download=ready)
            return {"notice": "The local file is ready to preview or save."}

        if not self._submit(Work(run, release), transfer_cancel=cancel):
            release()

    def _send_download(self, data: dict) -> None:
        with self._lock:
            info = self._state["download"]
            file = self._download
            offset = data.get("offset")
            if not info or file is None or data.get("id") != info["id"]:
                return
            if type(offset) is not int or not 0 <= offset < info["bytes"] or offset % transfer.UPLOAD_INPUT_CHUNK:
                return
        try:
            file.seek(offset)
            chunk = b64encode(file.read(transfer.UPLOAD_INPUT_CHUNK)).decode("ascii")
        except (OSError, ValueError):
            with self._lock:
                if self._download is file:
                    self._download = None
                    self._emit(download=None, notice="Could not read the temporary download.")
            with suppress(OSError, ValueError):
                file.close()
            return
        with self._lock:
            if self._download is file:
                self._post({"kind": "download-chunk", "id": info["id"], "offset": offset, "data": chunk})
