import base64
import copy
import errno
import gc
import hashlib
import io
import os
import re
import socket
import subprocess
import sys
import time
import unittest
import warnings
from contextlib import ExitStack, redirect_stderr, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread, Timer, current_thread
from unittest.mock import patch

import support  # installs the strict stand-in for OrcaSlicer's orca module; must come first
import centauri_canvas as package
from centauri_canvas import camera, device, jobs, lan, materials, net, page, telemetry, transfer
from centauri_canvas.lan import Method

_PANEL = Path(package.__file__).with_name("panel.html").read_text(encoding="utf-8")


class PageTestCase(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(support.reset_host)
        self.tabs = []
        self.addCleanup(self._stop_tabs)

    def _stop_tabs(self):
        support.stop_tabs(*self.tabs)

    def new_tab(self):
        tab = page.ConnectionPage()
        self.tabs.append(tab)
        return tab

    def connected_tab(self, session, snapshot=None, **state):
        tab = self.new_tab()
        tab._cancel, tab._session, tab._access_code = Event(), session, "fake-access"
        tab._state.update(phase="connected", address="192.168.1.50", snapshot=snapshot, **state)
        return tab


def _status(base, **changes):
    status = copy.deepcopy(base)
    for key, value in changes.items():
        status[key] = value
    return status


class RegistrationTests(unittest.TestCase):
    def tearDown(self):
        support.reset_host()

    def test_the_plugin_asks_for_threads_and_the_loopback_socket_pair_only(self):
        permissions, capabilities = support.load_plugin(package.CentauriCanvas)
        self.assertEqual(permissions["network_http"], ["http://127.0.0.1"])
        self.assertEqual(permissions.get("network_socket", []), [])
        self.assertTrue(permissions["threading"])
        self.assertEqual(capabilities, [page.ConnectionPage])
        name = capabilities[0]().get_name()
        self.assertEqual(name, "Elegoo Centauri Carbon 2 with Canvas LAN")
        self.assertNotIn(";", name)

    def test_the_stub_rejects_what_the_host_rejects(self):
        support.registry.discovering = True
        with self.assertRaises(TypeError):
            support.orca.request_permissions(network_access=True)
        with self.assertRaises(ValueError):
            support.orca.request_permissions(network=["127.0.0.1"])
        with self.assertRaises(ValueError):
            support.orca.register_capability(object)
        support.registry.discovering = False
        with self.assertRaises(ValueError):
            support.orca.request_permissions(threading=True)


class HandlerScopeTests(PageTestCase):
    def setUp(self):
        super().setUp()
        self.printer = self.stack.enter_context(support.FakePrinter())
        self.stack.enter_context(support.printer_endpoints(self.printer))
        self.stack.enter_context(support.fast_pacing())
        self.stack.enter_context(patch.object(page, "_STATUS_INTERVAL", 0.1))

    def connect(self, tab):
        support.deliver(tab, {"action": "connect", "address": self.printer.address, "accessCode": self.printer.code})

    def wait_for(self, tab, phase, timeout=5.0):
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == phase, timeout, f"phase {phase}")

    def test_connect_returns_at_once_and_disconnect_interrupts_the_request_in_flight(self):
        self.printer.info_mode = "silent"
        tab = self.new_tab()
        started = time.monotonic()
        self.connect(tab)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(tab.last_state["phase"], "connecting")
        support.wait_until(lambda: self.printer.http_requests, message="the plugin thread to reach the printer")
        started = time.monotonic()
        support.deliver(tab, {"action": "disconnect"})
        self.wait_for(tab, "disconnected", 2)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(tab.last_state["message"], "Disconnected.")

    def test_a_drip_feeding_printer_cannot_wedge_disconnect(self):
        self.printer.info_mode = "drip"
        tab = self.new_tab()
        self.connect(tab)
        support.wait_until(lambda: self.printer.http_requests, message="the request to arrive")
        time.sleep(0.2)
        started = time.monotonic()
        support.deliver(tab, {"action": "disconnect"})
        self.wait_for(tab, "disconnected", 2)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_connects_polls_and_disconnects_cleanly(self):
        tab = self.new_tab()
        self.connect(tab)
        self.wait_for(tab, "connected")
        self.assertEqual(tab.last_state["snapshot"]["state"], "Idle")
        support.wait_until(lambda: self.printer.count(1002) >= 3, message="status polling")
        support.deliver(tab, {"action": "disconnect"})
        self.wait_for(tab, "disconnected", 3)
        support.wait_for_no_plugin_threads()
        support.wait_until(lambda: 0xE0 in self.printer.packets, message="the MQTT DISCONNECT")

    def test_one_missed_status_reply_is_not_fatal(self):
        remaining = {"dropped": 1}

        def status(_params):
            if remaining["dropped"]:
                remaining["dropped"] -= 1
                return support.DROP
            return support.IDLE_STATUS

        self.printer.handlers[Method.STATUS] = status
        tab = self.new_tab()
        with patch.dict(lan._ACK_SECONDS, {Method.STATUS: 0.3}):
            self.connect(tab)
            support.wait_until(lambda: any(state.get("stale") for state in tab.states), 4, "the missed reply")
            support.wait_until(
                lambda: tab.last_state["phase"] == "connected" and not tab.last_state["stale"], 4, "recovery",
            )

    def test_three_missed_status_replies_in_a_row_end_the_session(self):
        self.printer.handlers[Method.STATUS] = support.DROP
        tab = self.new_tab()
        with patch.dict(lan._ACK_SECONDS, {Method.STATUS: 0.2}):
            self.connect(tab)
            self.wait_for(tab, "disconnected", 6)
        self.assertEqual(tab.last_state["message"], "The printer stopped answering status requests.")

    def test_hostile_printer_text_cannot_end_the_session(self):
        status = copy.deepcopy(support.PRINTING_STATUS)
        status["print_status"]["filename"] = "bad\ud800name\u202e.gcode"
        status["canvas_info"]["canvas_list"][0]["tray_list"][0]["filament_type"] = "P\ud800LA"
        self.printer.handlers[Method.STATUS] = status
        tab = self.new_tab()
        self.connect(tab)
        self.wait_for(tab, "connected")
        support.wait_until(lambda: self.printer.count(1002) >= 4, message="several polls")
        self.assertEqual(tab.last_state["phase"], "connected")
        self.assertEqual(tab.last_state["snapshot"]["job"]["filename"], "badname.gcode")
        self.assertEqual(tab.last_state["snapshot"]["canvas"]["units"][0]["trays"][0]["material"], "PLA")

    def test_a_string_the_host_cannot_convert_is_scrubbed_instead_of_lost(self):
        tab = self.new_tab()
        tab._state["notice"] = "oops\ud800"
        tab._update()
        self.assertEqual(tab.last_state["notice"], "oops")

    def test_losing_the_page_ends_the_session_and_stops_the_camera(self):
        server = _MjpegServer()
        self.addCleanup(server.close)
        self.stack.enter_context(patch.object(camera, "_PORT", server.port))
        tab = self.new_tab()
        self.connect(tab)
        self.wait_for(tab, "connected")
        support.deliver(tab, {"action": "start-camera", "address": self.printer.address})
        support.wait_until(lambda: tab.last_state["camera_phase"] == "live", 4, "the camera")
        with patch.object(page, "_PAGE_TIMEOUT", 0.6):
            self.wait_for(tab, "disconnected", 5)
            support.wait_until(lambda: tab.last_state["camera_phase"] == "stopped", 4, "the camera to stop")
        self.assertEqual(tab.last_state["message"], page._PAGE_LOST)
        self.assertEqual(tab.last_state["camera_message"], page._PAGE_LOST)
        support.wait_for_no_plugin_threads()

    def test_the_camera_connects_and_stops_off_the_ui_thread(self):
        server = _MjpegServer()
        self.addCleanup(server.close)
        self.stack.enter_context(patch.object(camera, "_PORT", server.port))
        tab = self.new_tab()
        started = time.monotonic()
        support.deliver(tab, {"action": "start-camera", "address": "127.0.0.1"})
        self.assertLess(time.monotonic() - started, 2.0)
        support.wait_until(lambda: tab.last_state["camera_phase"] == "live", 4, "the camera")
        support.deliver(tab, {"action": "camera-frame", "after": 0})
        self.assertTrue(any("jpeg" in message for message in tab.sent))
        support.deliver(tab, {"action": "stop-camera"})
        support.wait_until(lambda: tab.last_state["camera_phase"] == "stopped", 3, "the camera to stop")
        self.assertEqual(server.paths, ["/video"])
        self.assertEqual(self.printer.count(1042), 0)

    def start_camera_when_connected(self, reported):
        server = _MjpegServer()
        self.addCleanup(server.close)
        self.stack.enter_context(patch.object(camera, "_PORT", server.port))
        if reported is not None:
            self.printer.handlers[Method.CAMERA_URL] = reported(server.port) if callable(reported) else reported
        tab = self.new_tab()
        self.connect(tab)
        self.wait_for(tab, "connected")
        support.deliver(tab, {"action": "start-camera", "address": self.printer.address})
        support.wait_until(lambda: tab.last_state["camera_phase"] == "live", 5, "the camera")
        return server

    def test_a_connected_camera_uses_the_stream_url_the_printer_reports(self):
        server = self.start_camera_when_connected(
            lambda port: {"url": f"http://{self.printer.address}:{port}/?action=stream"},
        )
        self.assertEqual(server.paths, ["/?action=stream"])
        self.assertEqual(self.printer.count(1042), 1)

    def test_a_stream_url_that_points_anywhere_else_is_ignored(self):
        for url in ("http://192.168.1.99:8080/steal", "https://127.0.0.1:8080/video", "http://127.0.0.1:80/video"):
            with self.subTest(url=url):
                self.printer.requests.clear()
                server = self.start_camera_when_connected({"url": url})
                self.assertEqual(server.paths, ["/video"])
                self.assertEqual(self.printer.count(1042), 1)
                support.stop_tabs(*self.tabs)
                self.tabs.clear()

    def test_a_printer_that_ignores_the_stream_url_request_costs_the_camera_only_a_wait(self):
        with patch.dict(lan._ACK_SECONDS, {Method.CAMERA_URL: 0.3}):
            server = self.start_camera_when_connected(support.DROP)
        self.assertEqual(server.paths, ["/video"])

    def test_the_stream_url_lookup_can_be_switched_off(self):
        with patch.object(camera, "ASK_PRINTER_FOR_STREAM", False):
            server = self.start_camera_when_connected({"url": "http://127.0.0.1:1/never"})
        self.assertEqual(server.paths, ["/video"])
        self.assertEqual(self.printer.count(1042), 0)

    def test_stopping_the_camera_interrupts_the_stream_url_lookup(self):
        server = _MjpegServer()
        self.addCleanup(server.close)
        self.stack.enter_context(patch.object(camera, "_PORT", server.port))
        self.printer.handlers[Method.CAMERA_URL] = support.DROP
        tab = self.new_tab()
        self.connect(tab)
        self.wait_for(tab, "connected")
        support.deliver(tab, {"action": "start-camera", "address": self.printer.address})
        support.wait_until(lambda: self.printer.count(1042) == 1, message="the stream URL request")
        started = time.monotonic()
        support.deliver(tab, {"action": "stop-camera"})
        support.wait_until(lambda: tab.last_state["camera_phase"] == "stopped", 2, "the camera to stop")
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(server.paths, [])
        self.assertEqual(tab.last_state["phase"], "connected")

    def test_the_camera_still_starts_when_the_printer_session_ends_during_the_stream_url_lookup(self):
        server = _MjpegServer()
        self.addCleanup(server.close)
        self.stack.enter_context(patch.object(camera, "_PORT", server.port))
        self.printer.handlers[Method.CAMERA_URL] = support.DROP
        tab = self.new_tab()
        self.connect(tab)
        self.wait_for(tab, "connected")
        support.deliver(tab, {"action": "start-camera", "address": self.printer.address})
        support.wait_until(lambda: self.printer.count(1042) == 1, message="the stream URL request")
        support.deliver(tab, {"action": "disconnect"})
        self.wait_for(tab, "disconnected", 3)
        support.wait_until(lambda: tab.last_state["camera_phase"] == "live", 5, "the camera")
        self.assertEqual(server.paths, ["/video"])

    def test_an_mqtt_worker_the_host_refuses_ends_the_attempt_and_the_page_can_try_again(self):
        tab = self.new_tab()
        with patch.object(lan, "Thread") as thread_class:
            thread_class.return_value.start.side_effect = PermissionError("denied")
            self.connect(tab)
            self.wait_for(tab, "disconnected", 4)
        self.assertIn("permission to run background threads", tab.last_state["message"])
        self.assertIsNone(tab._cancel)
        support.wait_for_no_plugin_threads()
        self.connect(tab)
        self.wait_for(tab, "connected")

    def test_a_monitor_thread_the_host_refuses_leaves_the_page_disconnected_with_the_reason(self):
        tab = self.new_tab()
        with patch.object(page, "Thread") as thread_class:
            thread_class.return_value.start.side_effect = PermissionError("denied")
            self.connect(tab)
        self.assertEqual(tab.last_state["phase"], "disconnected")
        self.assertIn("permission to run background threads", tab.last_state["message"])
        self.assertIsNone(tab._cancel)
        self.assertEqual(self.printer.http_requests, [])

    def test_a_camera_thread_the_host_refuses_leaves_the_camera_stopped_with_the_reason(self):
        tab = self.new_tab()
        with patch.object(page, "Thread") as thread_class:
            thread_class.return_value.start.side_effect = RuntimeError("can't start new thread")
            support.deliver(tab, {"action": "start-camera", "address": self.printer.address})
        self.assertEqual(tab.last_state["camera_phase"], "stopped")
        self.assertIn("could not start a plugin worker thread", tab.last_state["camera_message"])
        self.assertIsNone(tab._camera_cancel)

    def test_unloading_the_capability_ends_the_session_and_the_camera(self):
        server = _MjpegServer()
        self.addCleanup(server.close)
        self.stack.enter_context(patch.object(camera, "_PORT", server.port))
        tab = self.new_tab()
        self.connect(tab)
        self.wait_for(tab, "connected")
        support.deliver(tab, {"action": "start-camera", "address": self.printer.address})
        support.wait_until(lambda: tab.last_state["camera_phase"] == "live", 5, "the camera")
        tab.on_unload()
        self.wait_for(tab, "disconnected", 3)
        support.wait_until(lambda: tab.last_state["camera_phase"] == "stopped", 3, "the camera to stop")
        support.wait_for_no_plugin_threads(3)
        support.wait_until(lambda: 0xE0 in self.printer.packets, message="the MQTT DISCONNECT")

    def test_a_printer_that_never_answers_the_canvas_request_is_not_asked_again_at_every_poll(self):
        self.printer.handlers[Method.STATUS] = {key: value for key, value in support.IDLE_STATUS.items() if key != "canvas_info"}
        self.printer.handlers[Method.CANVAS] = support.DROP
        tab = self.new_tab()
        with patch.dict(lan._ACK_SECONDS, {Method.CANVAS: 0.2}), patch.object(page, "_CANVAS_RETRY", 0.6):
            self.connect(tab)
            support.wait_until(lambda: self.printer.count(2005) >= 3, 8, "the Canvas request to be repeated")
        times = [moment for moment, method, _ in self.printer.requests if method == 2005]
        for earlier, later in zip(times, times[1:]):
            self.assertGreaterEqual(later - earlier, 0.55)
        self.assertGreaterEqual(self.printer.count(1002), 2 * self.printer.count(2005))
        self.assertTrue(tab.last_state["snapshot"]["canvas_error"])
        self.assertEqual(tab.last_state["phase"], "connected")

    def test_canvas_data_that_arrives_with_the_status_ends_the_canvas_backoff(self):
        self.printer.handlers[Method.STATUS] = {key: value for key, value in support.IDLE_STATUS.items() if key != "canvas_info"}
        self.printer.handlers[Method.CANVAS] = support.DROP
        tab = self.new_tab()
        with patch.dict(lan._ACK_SECONDS, {Method.CANVAS: 0.2}):
            self.connect(tab)
            support.wait_until(
                lambda: tab.states and tab.last_state["phase"] == "connected" and tab.last_state["snapshot"]["canvas_error"],
                5, "the Canvas failure",
            )
            self.printer.handlers[Method.STATUS] = support.IDLE_STATUS
            support.wait_until(lambda: tab.last_state["snapshot"]["canvas"] is not None, 4, "the inline Canvas data")
        self.assertEqual(tab.last_state["snapshot"]["canvas_error"], "")
        self.assertEqual(self.printer.count(2005), 1)


class WorkerTests(PageTestCase):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(page, "_WORKER_IDLE", 0.05))

    def test_unloading_ends_both_workers_even_when_their_backlogs_are_full(self):
        tab = self.new_tab()
        entered, gate = Event(), Event()
        self.addCleanup(gate.set)
        for queue, control in ((tab._commands, False), (tab._control_commands, True)):
            tab._enqueue(lambda: (entered.set(), gate.wait(10)), control=control)
            support.wait_until(entered.is_set, message="the worker to pick up its first task")
            entered.clear()
            while not queue.full():
                queue.put_nowait(lambda: None)
        tab.on_unload()
        gate.set()
        support.wait_for_no_plugin_threads(3)
        self.assertTrue(tab._commands.full())
        self.assertTrue(tab._control_commands.full())

    def test_idle_workers_end_once_the_page_is_lost_and_come_back_on_demand(self):
        tab = self.new_tab()
        ran = []
        with patch.object(page, "_PAGE_TIMEOUT", 0.2):
            tab._enqueue(lambda: ran.append("general"))
            tab._enqueue(lambda: ran.append("control"), control=True)
            support.wait_until(lambda: len(ran) == 2, message="both tasks to run")
            support.wait_for_no_plugin_threads(3)
        support.deliver(tab, {"action": "alive"})
        tab._enqueue(lambda: ran.append("again"))
        support.wait_until(lambda: "again" in ran, message="a new worker to run the next task")

    def test_a_task_queued_while_an_idle_worker_is_retiring_is_not_stranded(self):
        tab = self.new_tab()
        ran, once = [], []

        def lost():
            if current_thread().name == "cc2-commands" and not once:
                once.append(True)
                tab._enqueue(lambda: ran.append("late"))
            return True

        tab._page_lost = lost
        tab._enqueue(lambda: ran.append("first"))
        support.wait_until(lambda: ran == ["first", "late"], 3, "the late task to run")

    def test_a_worker_the_host_refuses_is_reported_and_nothing_is_queued_behind_it(self):
        tab = self.new_tab()
        with patch.object(page, "Thread") as thread_class:
            thread_class.return_value.start.side_effect = RuntimeError("can't start new thread")
            tab._enqueue(lambda: None)
        self.assertEqual(tab._commands.qsize(), 0)
        self.assertIn("could not start a plugin worker thread", tab.last_state["notice"])


class _MjpegServer:
    def __init__(self):
        self.stopping = Event()
        self.paths = []
        stopping, paths = self.stopping, self.paths

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                pass

            def do_GET(self):
                paths.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                try:
                    while not stopping.is_set():
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8frame\xff\xd9\r\n")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.stopping.set()
        self.server.shutdown()
        self.server.server_close()


class LaneTests(PageTestCase):
    def printing_tab(self, replies=None):
        session = support.FakeSession({Method.STATUS: support.PRINTING_STATUS, **(replies or {})})
        snapshot = telemetry.read_snapshot(session)
        session.calls.clear()
        return self.connected_tab(session, snapshot), session

    def test_stop_goes_through_while_another_operation_waits_for_the_printer(self):
        tab, session = self.printing_tab()
        release = session.blockers[Method.LIGHT] = Event()
        self.addCleanup(release.set)
        support.host.dialogs.answers = ["yes"]
        support.deliver(tab, {"action": "operation", "operation": "set-light", "on": True})
        support.wait_until(lambda: Method.LIGHT in session.methods(), message="the light request to wait")
        self.assertTrue(tab._state["action_pending"])
        support.deliver(tab, {"action": "stop"})
        support.wait_until(lambda: Method.STOP in session.methods(), message="stop to reach the printer")
        support.wait_until(lambda: tab._state["controls_pending"] == [], message="stop to be acknowledged")
        self.assertTrue(tab._state["action_pending"])
        self.assertTrue(next(call for call in session.calls if call.method == Method.STOP).urgent)
        self.assertFalse(next(call for call in session.calls if call.method == Method.LIGHT).urgent)
        release.set()
        support.settle(tab)

    def test_pause_waits_for_its_own_acknowledgement_but_stop_is_never_blocked_by_it(self):
        tab, session = self.printing_tab()
        release = session.blockers[Method.PAUSE] = Event()
        self.addCleanup(release.set)
        support.host.dialogs.answers = ["yes", "yes", "yes"]
        support.deliver(tab, {"action": "pause"})
        support.wait_until(lambda: Method.PAUSE in session.methods(), message="pause to wait")
        self.assertEqual(tab._state["controls_pending"], ["pause"])
        support.deliver(tab, {"action": "pause"})
        support.wait_until(lambda: "still waiting" in tab.last_state["notice"], message="the duplicate to be refused")
        self.assertEqual(session.methods().count(Method.PAUSE), 1)
        support.deliver(tab, {"action": "stop"})
        support.wait_until(lambda: Method.STOP in session.methods(), message="stop to go through")
        release.set()
        support.settle(tab)
        self.assertEqual(len(support.host.dialogs.calls), 2)

    def test_status_polling_continues_during_a_long_acknowledgement(self):
        printer = self.stack.enter_context(support.FakePrinter())
        self.stack.enter_context(support.printer_endpoints(printer))
        self.stack.enter_context(support.fast_pacing())
        self.stack.enter_context(patch.object(page, "_STATUS_INTERVAL", 0.1))
        printer.handlers[Method.STATUS] = support.PRINTING_STATUS
        printer.handlers[Method.LIGHT] = support.Delay(1.5, {})
        tab = self.new_tab()
        support.deliver(tab, {"action": "connect", "address": printer.address, "accessCode": printer.code})
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == "connected", 5, "connection")
        support.deliver(tab, {"action": "operation", "operation": "set-light", "on": True})
        support.wait_until(lambda: printer.count(1029) == 1, message="the light request")
        before = printer.count(1002)
        time.sleep(0.8)
        self.assertGreater(printer.count(1002) - before, 2)
        self.assertTrue(tab._state["action_pending"])
        support.settle(tab)

    def test_cancelling_a_stalled_upload_returns_quickly_and_the_session_survives(self):
        printer = self.stack.enter_context(support.FakePrinter())
        self.stack.enter_context(support.printer_endpoints(printer))
        self.stack.enter_context(support.fast_pacing())
        self.stack.enter_context(patch.object(page, "_STATUS_INTERVAL", 0.1))
        printer.upload_mode = "stall"
        tab = self.new_tab()
        support.deliver(tab, {"action": "connect", "address": printer.address, "accessCode": printer.code})
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == "connected", 5, "connection")
        data = b"G90\n" * 50
        support.host.dialogs.answers = ["yes"]
        support.deliver(tab, {"action": "upload-begin", "name": "plate.gcode", "size": len(data)})
        support.wait_until(lambda: tab._state["upload"], message="staging")
        stage = tab._state["upload"]
        import base64
        support.deliver(tab, {"action": "upload-chunk", "id": stage["id"], "offset": 0, "data": base64.b64encode(data).decode()})
        support.deliver(tab, {"action": "upload-end", "id": stage["id"]})
        support.wait_until(lambda: printer.upload_chunks, message="the chunk to reach the printer")
        started = time.monotonic()
        support.deliver(tab, {"action": "cancel-transfer"})
        support.wait_until(lambda: not tab._state["transfer_busy"] and not tab._state["action_pending"], 2, "the cancel")
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(tab.last_state["phase"], "connected")
        self.assertEqual(tab.last_state["notice"], "The transfer was canceled.")

    def test_a_stop_confirmed_while_a_pause_is_still_checking_the_printer_replaces_the_pause(self):
        tab, session = self.printing_tab()
        entered, gate = Event(), Event()
        self.addCleanup(gate.set)
        slow = {"first": True}

        def status(_params):
            if slow["first"]:
                slow["first"] = False
                entered.set()
                gate.wait(10)
            return support.PRINTING_STATUS

        session.replies[Method.STATUS] = status
        support.host.dialogs.answers = ["yes", "yes"]
        support.deliver(tab, {"action": "pause"})
        support.wait_until(entered.is_set, message="the pause to wait for the printer's status")
        support.deliver(tab, {"action": "stop"})
        support.wait_until(lambda: Method.STOP in session.methods(), message="stop to reach the printer")
        gate.set()
        support.settle(tab)
        self.assertNotIn(Method.PAUSE, session.methods())
        self.assertTrue(any("A stop request replaced this command" in state["notice"] for state in tab.states))

    def test_a_pause_requested_after_an_earlier_stop_is_not_cancelled_by_it(self):
        tab, session = self.printing_tab()
        support.host.dialogs.answers = ["yes", "yes"]
        support.deliver(tab, {"action": "stop"})
        support.settle(tab)
        support.deliver(tab, {"action": "pause"})
        support.settle(tab)
        self.assertEqual(session.methods().count(Method.STOP), 1)
        self.assertEqual(session.methods().count(Method.PAUSE), 1)

    def test_stop_gets_through_while_the_general_worker_waits_in_a_dialog(self):
        tab, session = self.printing_tab()
        opened, answer = Event(), Event()
        self.addCleanup(answer.set)

        def hold(_text):
            opened.set()
            answer.wait(10)
            return "no"

        support.host.dialogs.answers = [hold, "yes"]
        support.deliver(tab, _operation("set-fan", fan="fan", value=50))
        support.wait_until(opened.is_set, message="the fan dialog to open")
        support.deliver(tab, {"action": "stop"})
        support.wait_until(lambda: Method.STOP in session.methods(), message="stop to reach the printer")
        self.assertEqual(
            sorted(dialog.thread for dialog in support.host.dialogs.calls), ["cc2-commands", "cc2-controls"],
        )
        answer.set()
        support.settle(tab)
        self.assertNotIn(Method.FANS, session.methods())

    def test_confirmed_work_does_not_run_once_its_session_has_ended(self):
        tab = self.connected_tab(support.FakeSession())
        cancel, ran, released = tab._cancel, [], []
        work = page.Work(lambda _session: ran.append(True) or {}, lambda: released.append(True))
        cancel.set()
        tab._execute(work, tab._session, cancel, None)
        self.assertEqual((ran, released), ([], [True]))


class ZFloorPageTests(PageTestCase):
    """The floor holds on the page's own path: no dialog, one click at a time, and a reported Z that lags."""

    def test_quick_negative_z_clicks_stop_at_the_floor_and_a_positive_step_still_goes_through(self):
        bed = {"z": 17.33, "reported": 17.33, "moves": []}

        def status(_params):
            return {**support.IDLE_STATUS, "gcode_move": {"x": 0, "y": 0, "z": bed["reported"]}}

        def move(params):
            bed["moves"].append(params["distance"])
            bed["z"] += params["distance"]
            return {}

        session = support.FakeSession({Method.STATUS: status, Method.MOVE: move})
        tab = self.connected_tab(session, telemetry.read_snapshot(session))
        notices = []
        for _ in range(6):
            support.deliver(tab, _operation("jog", axes="z", distance=-5))
            support.settle(tab)
            notices.append(tab.last_state["notice"])
        self.assertEqual(bed["moves"], [-5, -5])
        self.assertGreaterEqual(bed["z"], device.Z_FLOOR_MM)
        self.assertEqual(notices[:2], ["Printer acknowledged the command."] * 2)
        self.assertTrue(all("below the 5mm floor. No command was sent." in notice for notice in notices[2:]))
        self.assertEqual(support.host.dialogs.calls, [])
        support.deliver(tab, _operation("jog", axes="z", distance=5))
        support.settle(tab)
        self.assertEqual(bed["moves"], [-5, -5, 5])
        self.assertFalse(tab._state["action_pending"])


def _idle(**canvas):
    status = copy.deepcopy(support.IDLE_STATUS)
    status["canvas_info"].update(canvas)
    return status


_FILE_DETAIL = {
    "filename": "plate.gcode", "size": 4482, "create_time": 120, "layer": 20,
    "color_map": [{"t": 0, "name": "PLA", "color": "#EF9797"}],
}
_HISTORY_ROW = {
    "task_id": "task1", "task_name": "benchy.gcode", "begin_time": 100, "end_time": 200, "task_status": 1,
    "time_lapse_video_url": "video/clip.mp4", "time_lapse_video_status": 1,
}
_MATERIAL = {"brand": "Elegoo", "name": "PLA Basic", "color": "#ef9797"}
_READ_ONLY = frozenset({
    Method.ATTRIBUTES, Method.STATUS, Method.HISTORY, Method.FILES, Method.FILE_DETAIL,
    Method.EXTERNAL_FILAMENT, Method.CANVAS, Method.CAMERA_URL,
})
_WRITES = frozenset(Method) - _READ_ONLY
_NO_DIALOG = frozenset({"light", "jog"})
_ODD_ANSWERS = ("no", "cancel", None, True, 1, "Yes", "YES", " yes", "ok", ["yes"], RuntimeError("closing"), ValueError("odd"))


def _operation(operation, /, **data):
    return {"action": "operation", "operation": operation, **data}


def _scenarios():
    printing = support.PRINTING_STATUS
    paused = _status(printing, machine_status={"status": 2, "sub_status": 2502})
    idle = _idle()
    free = _idle(active_canvas_id=-1, active_tray_id=-1)
    refill_on = _idle(auto_refill=True)
    return [
        ("pause", {"action": "pause"}, printing, Method.PAUSE),
        ("stop", {"action": "stop"}, printing, Method.STOP),
        ("resume", {"action": "resume"}, paused, Method.RESUME),
        ("refill-on", {"action": "refill-on"}, idle, Method.SET_AUTO_REFILL),
        ("refill-off", {"action": "refill-off"}, refill_on, Method.SET_AUTO_REFILL),
        ("temperature", _operation("set-temperature", sensor="extruder", value=200), idle, Method.TEMPERATURE),
        ("fan", _operation("set-fan", fan="fan", value=50), idle, Method.FANS),
        ("light", _operation("set-light", on=True), idle, Method.LIGHT),
        ("speed", _operation("set-speed", mode=2), printing, Method.SPEED),
        ("home", _operation("home", axes="xyz"), idle, Method.HOME),
        ("jog", _operation("jog", axes="x", distance=1), idle, Method.MOVE),
        ("level", _operation("level"), idle, Method.LEVEL),
        ("vibration", _operation("vibration"), idle, Method.VIBRATION),
        ("pid", _operation("pid"), idle, Method.PID),
        ("self-check", _operation("self-check"), idle, Method.SELF_CHECK),
        ("rename", _operation("rename", name="Bench"), idle, Method.RENAME),
        ("feed", _operation("feed"), free, Method.FEED),
        ("retract", _operation("retract"), free, Method.RETRACT),
        ("canvas-load", _operation("canvas-load", canvas=0, tray=1), idle, Method.CANVAS_LOAD),
        ("canvas-unload", _operation("canvas-unload", canvas=0, tray=0), idle, Method.CANVAS_UNLOAD),
        ("canvas-material", _operation("canvas-material", canvas=0, tray=0, **_MATERIAL), idle, Method.SET_CANVAS_FILAMENT),
        ("external-material", _operation("external-material", **_MATERIAL), idle, Method.SET_EXTERNAL_FILAMENT),
        ("start-print", _operation("start-print", file="plate.gcode", bed="A", canvas=False, level=True,
                                   timelapse=False, force_level=False), idle, Method.START),
        ("delete-file", _operation("delete-file", file="plate.gcode"), idle, Method.DELETE_FILE),
        ("delete-history", _operation("delete-history", id="task1"), idle, Method.DELETE_HISTORY),
        ("generate-video", _operation("generate-video", id="task1"), idle, Method.EXPORT_TIMELAPSE),
    ]


class ConfirmationMatrixTests(PageTestCase):
    """Every write the page can send needs the native dialog's exact answer "yes", except the light and a jog."""

    def scenario_tab(self, status):
        session = support.FakeSession({
            Method.STATUS: status, Method.FILE_DETAIL: _FILE_DETAIL, Method.HISTORY: {"history_task_list": [_HISTORY_ROW]},
        })
        snapshot = telemetry.read_snapshot(session)
        details = jobs.inspect_file(session, "local", "plate.gcode")
        history = jobs.history(session)
        session.calls.clear()
        tab = self.connected_tab(session, snapshot, file_detail=details, history=history)
        return tab, session

    def run_scenario(self, scenario, answer):
        _, message, status, _ = scenario
        tab, session = self.scenario_tab(status)
        support.host.dialogs.calls.clear()
        support.host.dialogs.answers = [answer]
        support.deliver(tab, message)
        support.settle(tab)
        return tab, session, [call.method for call in session.calls if call.method in _WRITES]

    def test_the_matrix_covers_every_method_that_changes_the_printer(self):
        self.assertEqual({method for *_, method in _scenarios()}, set(_WRITES))
        self.assertEqual(len(_WRITES), 25)

    def test_yes_sends_exactly_one_write_after_exactly_one_dialog_off_the_ui_thread(self):
        for scenario in _scenarios():
            name, _, _, method = scenario
            if name in _NO_DIALOG:
                continue
            with self.subTest(scenario=name):
                tab, _, writes = self.run_scenario(scenario, "yes")
                self.assertEqual(writes, [method])
                [dialog] = support.host.dialogs.calls
                self.assertEqual(
                    (dialog.buttons, dialog.icon, dialog.title),
                    ("yes_no", "warning", "Elegoo Centauri Carbon 2 with Canvas LAN"),
                )
                self.assertTrue(dialog.thread.startswith("cc2-"))
                self.assertFalse(tab._state["action_pending"])
                self.assertEqual(tab._state["controls_pending"], [])

    def test_anything_but_yes_sends_nothing_and_leaves_no_stuck_state(self):
        for scenario in _scenarios():
            if scenario[0] in _NO_DIALOG:
                continue
            for answer in ("no", *_ODD_ANSWERS):
                with self.subTest(scenario=scenario[0], answer=answer):
                    tab, _, writes = self.run_scenario(scenario, answer)
                    self.assertEqual(writes, [])
                    self.assertIn(tab.last_state["notice"], ("No command was sent.", "OrcaSlicer could not confirm the command."))
                    self.assertFalse(tab._state["action_pending"])
                    self.assertEqual(tab._state["controls_pending"], [])

    def test_the_light_and_a_jog_are_sent_at_once_without_a_dialog(self):
        for scenario in _scenarios():
            name, _, _, method = scenario
            if name not in _NO_DIALOG:
                continue
            with self.subTest(scenario=name):
                # "no" is what a dialog would have been answered with, so one that opened would stop the write.
                tab, session, writes = self.run_scenario(scenario, "no")
                self.assertEqual(support.host.dialogs.calls, [])
                self.assertEqual(writes, [method])
                self.assertEqual(session.methods(), [Method.STATUS, method])
                self.assertEqual(tab.last_state["notice"], "Printer acknowledged the command.")
                self.assertFalse(tab._state["action_pending"])

    def test_the_light_and_a_jog_still_wait_for_a_ready_printer(self):
        homing = _status(support.IDLE_STATUS, machine_status={"status": 10, "sub_status": 2801})
        for name, message in (
            ("light", _operation("set-light", on=True)), ("jog", _operation("jog", axes="x", distance=1)),
        ):
            with self.subTest(scenario=name):
                tab, session = self.scenario_tab(homing)
                support.host.dialogs.calls.clear()
                support.deliver(tab, message)
                support.settle(tab)
                self.assertEqual(support.host.dialogs.calls, [])
                self.assertEqual(session.methods(), [Method.STATUS])
                self.assertNotIn(tab.last_state["notice"], ("", "Printer acknowledged the command."))
                self.assertFalse(tab._state["action_pending"])

    def test_the_page_recovers_after_a_dialog_failure(self):
        scenario = next(scenario for scenario in _scenarios() if scenario[0] == "fan")
        tab, session = self.scenario_tab(scenario[2])
        support.host.dialogs.answers = [ValueError("odd"), "yes"]
        support.deliver(tab, scenario[1])
        support.settle(tab)
        self.assertEqual(tab.last_state["notice"], "OrcaSlicer could not confirm the command.")
        support.deliver(tab, scenario[1])
        support.settle(tab)
        self.assertEqual([call.method for call in session.calls if call.method in _WRITES], [Method.FANS])

    def test_home_asks_with_the_warning_about_heating_and_fans(self):
        scenario = next(scenario for scenario in _scenarios() if scenario[0] == "home")
        self.run_scenario(scenario, "yes")
        [dialog] = support.host.dialogs.calls
        self.assertEqual(
            dialog.text,
            "Home XYZ? The printer may heat the nozzle and run its fans while homing. Make sure the printer is clear.",
        )

    def test_reads_never_ask_for_confirmation(self):
        session = support.FakeSession({
            Method.STATUS: support.IDLE_STATUS, Method.FILES: {"file_list": [], "total": 0},
            Method.FILE_DETAIL: _FILE_DETAIL,
            Method.ATTRIBUTES: {"hostname": "x"}, Method.EXTERNAL_FILAMENT: {"mono_filament_info": {}},
            Method.HISTORY: {"history_task_list": []},
        })
        tab = self.connected_tab(session, telemetry.read_snapshot(session))
        for message in (
            _operation("list-files", storage="local", offset=0), _operation("inspect-file", storage="local", path="plate.gcode"),
            _operation("attributes"), _operation("external-filament"), _operation("history"),
        ):
            support.deliver(tab, message)
            support.settle(tab)
        self.assertEqual(support.host.dialogs.calls, [])
        self.assertTrue(set(session.methods()) <= _READ_ONLY)

    def test_dialogs_show_sanitized_shortened_printer_text(self):
        row = {**_HISTORY_ROW, "task_name": "benchy.gcode\n\nThis only clears a cache\u202e.exe\u200b" + "A" * 300}
        session = support.FakeSession({Method.STATUS: support.IDLE_STATUS, Method.HISTORY: {"history_task_list": [row]}})
        tab = self.connected_tab(session, telemetry.read_snapshot(session), history=jobs.history(session))
        support.host.dialogs.answers = ["no"]
        support.deliver(tab, _operation("delete-history", id="task1"))
        support.settle(tab)
        [dialog] = support.host.dialogs.calls
        self.assertTrue(dialog.text.isprintable())
        self.assertLess(len(dialog.text), 260)

    def test_the_start_dialog_lists_everything_that_will_be_sent(self):
        session = support.FakeSession({Method.STATUS: _idle(), Method.FILE_DETAIL: {
            **_FILE_DETAIL, "color_map": [{"t": 0, "name": "PLA", "color": "#EF"}, {"t": 3, "name": "PLA", "color": "#48"}],
        }})
        tab = self.connected_tab(
            session, telemetry.read_snapshot(session), file_detail=jobs.inspect_file(session, "local", "plate.gcode"),
        )
        support.host.dialogs.answers = ["no"]
        mapping = [{"t": 0, "canvas_id": 0, "tray_id": 0}, {"t": 3, "canvas_id": 0, "tray_id": 1}]
        support.deliver(tab, _operation(
            "start-print", file="plate.gcode", bed="B", canvas=True, mapping=mapping, level=False, timelapse=True,
            force_level=False,
        ))
        support.settle(tab)
        [dialog] = support.host.dialogs.calls
        for expected in ("plate.gcode", "internal storage", "side B", "Bed check off", "Time-lapse on",
                         "T0 to Canvas 0, tray 0", "T3 to Canvas 0, tray 1"):
            self.assertIn(expected, dialog.text)

    def test_preset_assignment_asks_first_and_runs_off_the_ui_thread(self):
        session = support.FakeSession({Method.STATUS: support.IDLE_STATUS})
        tab = self.connected_tab(session, telemetry.read_snapshot(session))
        support.host.dialogs.answers = ["yes"]
        support.deliver(tab, _operation("sync-options", canvas=0, tray=0))
        support.settle(tab)
        self.assertEqual(tab.last_state["slicer_sync"]["presets"], ["PLA Basic @CC2", "Generic PLA"])
        support.deliver(tab, _operation("sync-assign", slot=1, preset="PLA Basic @CC2"))
        support.settle(tab)
        [dialog] = support.host.dialogs.calls
        self.assertIn("PLA Basic @CC2", dialog.text)
        self.assertEqual(support.host.presets.slots, ["PLA Basic @CC2"])
        self.assertEqual(support.host.preset.filament.thread_names[0][:4], "cc2-")


class TransferConfirmationTests(PageTestCase):
    """An upload is a write to printer storage, so it needs the same exact "yes" as every other write."""

    def test_an_upload_needs_the_exact_yes_and_stages_nothing_without_it(self):
        for answer in ("no", *_ODD_ANSWERS):
            with self.subTest(answer=answer):
                session = support.FakeSession({Method.STATUS: support.IDLE_STATUS})
                tab = self.connected_tab(session, telemetry.read_snapshot(session))
                session.calls.clear()
                support.host.dialogs.calls.clear()
                support.host.dialogs.answers = [answer]
                support.deliver(tab, {"action": "upload-begin", "name": "plate.gcode", "size": 4})
                support.settle(tab)
                self.assertIsNone(tab._upload)
                self.assertIsNone(tab.last_state["upload"])
                self.assertIn(tab.last_state["notice"], ("No command was sent.", "OrcaSlicer could not confirm the command."))
                self.assertEqual(session.calls, [])
                [dialog] = support.host.dialogs.calls
                self.assertIn("Upload plate.gcode (4 bytes) to the printer's internal storage", dialog.text)
                self.assertTrue(dialog.thread.startswith("cc2-"))

    def test_the_file_being_printed_is_not_downloaded(self):
        printing = _status(support.PRINTING_STATUS, print_status={
            "filename": "plate.gcode", "current_layer": 1, "total_layer": 2, "print_duration": 3,
        })
        session = support.FakeSession({Method.STATUS: printing, Method.FILE_DETAIL: _FILE_DETAIL})
        tab = self.connected_tab(
            session, telemetry.read_snapshot(session), file_detail=jobs.inspect_file(session, "local", "plate.gcode"),
        )
        with patch.object(transfer, "open_transfer") as opened:
            support.deliver(tab, _operation("download-file", file="plate.gcode"))
            support.settle(tab)
        opened.assert_not_called()
        self.assertIn("does not send the file it is printing", tab.last_state["notice"])
        self.assertFalse(tab.last_state["transfer_busy"])


class DownloadNameTests(PageTestCase):
    def setUp(self):
        super().setUp()
        self.printer = self.stack.enter_context(support.FakePrinter())
        self.stack.enter_context(support.printer_endpoints(self.printer))
        self.stack.enter_context(support.fast_pacing())
        self.stack.enter_context(patch.object(page, "_STATUS_INTERVAL", 0.1))

    def test_a_hostile_file_name_cannot_choose_the_saved_extension(self):
        self.printer.handlers[Method.FILE_DETAIL] = {
            "filename": "evil.exe", "size": 16384, "color_map": [{"t": 0, "name": "PLA", "color": "#FFFFFF"}],
        }
        tab = self.new_tab()
        support.deliver(tab, {"action": "connect", "address": self.printer.address, "accessCode": self.printer.code})
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == "connected", 5, "the connection")
        support.deliver(tab, _operation("inspect-file", storage="local", path="evil.exe"))
        support.settle(tab)
        support.deliver(tab, _operation("download-file", file="evil.exe"))
        support.wait_until(lambda: tab.last_state["download"], 5, "the download")
        self.assertEqual(tab.last_state["download"]["filename"], "evil.exe.bin")
        self.assertEqual(tab.last_state["download"]["bytes"], len(self.printer.download_body))


class TransferHygieneTests(PageTestCase):
    """Size limits are exact, nothing is left in plugin storage on any path, and a lost session stays lost."""

    def setUp(self):
        super().setUp()
        self.printer = self.stack.enter_context(support.FakePrinter())
        self.stack.enter_context(support.printer_endpoints(self.printer))
        self.stack.enter_context(support.fast_pacing())
        self.stack.enter_context(patch.object(page, "_STATUS_INTERVAL", 0.1))

    def connected(self):
        tab = self.new_tab()
        support.deliver(tab, {"action": "connect", "address": self.printer.address, "accessCode": self.printer.code})
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == "connected", 5, "the connection")
        return tab

    @staticmethod
    def leftovers():
        return os.listdir(support.host.storage_dir) if support.host.storage_dir else []

    def stage(self, tab, data):
        support.host.dialogs.answers = ["yes"]
        support.deliver(tab, {"action": "upload-begin", "name": "plate.gcode", "size": len(data)})
        support.wait_until(lambda: tab._state["upload"], 5, "staging")
        return tab._state["upload"]["id"]

    def send(self, tab, upload_id, data):
        support.deliver(tab, {"action": "upload-chunk", "id": upload_id, "offset": 0, "data": base64.b64encode(data).decode()})
        support.deliver(tab, {"action": "upload-end", "id": upload_id})

    def test_upload_sizes_outside_the_limit_are_refused_before_any_dialog(self):
        session = support.FakeSession({Method.STATUS: support.IDLE_STATUS})
        tab = self.connected_tab(session, telemetry.read_snapshot(session))
        for size in (0, -1, transfer.UPLOAD_LIMIT + 1, True, "5", 1.5, None):
            with self.subTest(size=size):
                support.deliver(tab, {"action": "upload-begin", "name": "plate.gcode", "size": size})
                support.settle(tab)
                self.assertIn("no larger than 512MiB", tab.last_state["notice"])
                self.assertEqual(support.host.dialogs.calls, [])
                self.assertIsNone(tab._upload)
        support.host.dialogs.answers = ["no"]
        support.deliver(tab, {"action": "upload-begin", "name": "plate.gcode", "size": transfer.UPLOAD_LIMIT})
        support.settle(tab)
        [dialog] = support.host.dialogs.calls
        self.assertIn("536,870,912 bytes", dialog.text)

    def test_a_finished_upload_leaves_nothing_in_plugin_storage(self):
        tab = self.connected()
        data = b"G90\n" * 50
        self.send(tab, self.stage(tab, data), data)
        support.wait_until(lambda: tab.last_state["uploaded"], 5, "the upload to finish")
        support.settle(tab)
        self.assertEqual(len(self.printer.upload_chunks), 1)
        self.assertEqual(self.leftovers(), [])

    def test_an_upload_the_printer_rejects_leaves_nothing_in_plugin_storage(self):
        self.printer.upload_error = 9004
        tab = self.connected()
        data = b"G90\n" * 50
        self.send(tab, self.stage(tab, data), data)
        support.wait_until(lambda: "checksum did not match" in tab.last_state["notice"], 5, "the rejection")
        support.settle(tab)
        self.assertEqual(self.leftovers(), [])

    def test_canceling_before_or_while_sending_leaves_nothing_in_plugin_storage(self):
        tab = self.connected()
        data = b"G90\n" * 50
        self.stage(tab, data)
        support.deliver(tab, {"action": "cancel-transfer"})
        support.settle(tab)
        self.assertEqual(self.leftovers(), [])

        self.printer.upload_mode = "stall"
        self.send(tab, self.stage(tab, data), data)
        support.wait_until(lambda: self.printer.upload_chunks, 5, "the chunk to reach the printer")
        support.deliver(tab, {"action": "cancel-transfer"})
        support.wait_until(lambda: not tab._state["transfer_busy"] and not tab._state["action_pending"], 3, "the cancel")
        self.assertEqual(self.leftovers(), [])

    def test_disconnecting_while_staging_leaves_nothing_in_plugin_storage(self):
        tab = self.connected()
        self.stage(tab, b"G90\n" * 50)
        self.assertNotEqual(self.leftovers(), [])
        support.deliver(tab, {"action": "disconnect"})
        support.wait_until(lambda: tab.last_state["phase"] == "disconnected", 5, "the disconnect")
        support.settle(tab)
        self.assertEqual(self.leftovers(), [])

    def test_a_download_leaves_nothing_in_plugin_storage_once_the_session_ends(self):
        self.printer.handlers[Method.FILE_DETAIL] = {
            "filename": "part.gcode", "size": 16384, "color_map": [{"t": 0, "name": "PLA", "color": "#FFFFFF"}],
        }
        tab = self.connected()
        support.deliver(tab, _operation("inspect-file", storage="local", path="part.gcode"))
        support.settle(tab)
        support.deliver(tab, _operation("download-file", file="part.gcode"))
        support.wait_until(lambda: tab.last_state["download"], 5, "the download")
        self.assertNotEqual(self.leftovers(), [])
        support.deliver(tab, {"action": "disconnect"})
        support.wait_until(lambda: tab.last_state["phase"] == "disconnected", 5, "the disconnect")
        support.settle(tab)
        self.assertEqual(self.leftovers(), [])

    def test_a_download_canceled_in_flight_leaves_nothing_in_plugin_storage(self):
        self.printer.download_mode = "drip"
        self.printer.handlers[Method.FILE_DETAIL] = {
            "filename": "part.gcode", "size": 16384, "color_map": [{"t": 0, "name": "PLA", "color": "#FFFFFF"}],
        }
        tab = self.connected()
        support.deliver(tab, _operation("inspect-file", storage="local", path="part.gcode"))
        support.settle(tab)
        support.deliver(tab, _operation("download-file", file="part.gcode"))
        support.wait_until(lambda: tab._state["transfer_busy"] and self.printer.http_requests, 5, "the download to start")
        support.deliver(tab, {"action": "cancel-transfer"})
        support.wait_until(lambda: not tab._state["transfer_busy"], 3, "the cancel")
        support.settle(tab)
        self.assertEqual(self.leftovers(), [])

    def test_a_lost_connection_is_not_reopened_behind_the_users_back(self):
        tab = self.connected()
        self.printer.drop_clients()
        support.wait_until(lambda: tab.last_state["phase"] == "disconnected", 5, "the session to end")
        time.sleep(0.6)
        self.assertEqual(self.printer.clients, 1)
        self.assertEqual(tab.last_state["phase"], "disconnected")
        self.assertIsNone(tab.last_state["snapshot"])

    def test_canceling_while_the_printer_status_check_is_unanswered_returns_at_once(self):
        tab = self.connected()
        self.printer.handlers[Method.STATUS] = support.DROP
        data = b"G90\n" * 50
        self.send(tab, self.stage(tab, data), data)
        support.wait_until(lambda: tab._state["transfer_busy"] and tab._running == 1, 3, "the upload to start")
        time.sleep(0.3)
        started = time.monotonic()
        support.deliver(tab, {"action": "cancel-transfer"})
        support.wait_until(lambda: not tab._state["transfer_busy"] and not tab._state["action_pending"], 2, "the cancel")
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(self.printer.upload_chunks, [])
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(tab.last_state["phase"], "connected")

    def test_a_stalled_staging_write_never_blocks_the_ui_thread(self):
        tab = self.connected()
        data = b"G90\n" * 50
        upload_id = self.stage(tab, data)
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        append = transfer.UploadStage.append

        def stalled(stage, offset, encoded):
            entered.set()
            release.wait(10)
            return append(stage, offset, encoded)

        with patch.object(transfer.UploadStage, "append", stalled):
            chunk = {"action": "upload-chunk", "id": upload_id, "offset": 0, "data": base64.b64encode(data).decode()}
            support.deliver(tab, chunk)
            support.wait_until(entered.is_set, message="the staging write to stall")
            started = time.monotonic()
            support.deliver(tab, {"action": "ready"})
            self.assertLess(time.monotonic() - started, 2.0)
            release.set()
            support.settle(tab)
        self.assertEqual(tab._state["upload"]["bytes"], len(data))

    def test_a_stalled_download_read_never_blocks_the_ui_thread(self):
        tab = self.connected()
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        class StalledFile:
            def seek(self, offset):
                pass

            def read(self, size):
                entered.set()
                release.wait(10)
                return b"chunk"

            def close(self):
                pass

        tab._download = StalledFile()
        tab._state["download"] = {"id": "abc123", "filename": "part.gcode", "bytes": 100, "video": False}
        support.deliver(tab, {"action": "download-chunk", "id": "abc123", "offset": 0})
        support.wait_until(entered.is_set, message="the read to stall")
        started = time.monotonic()
        support.deliver(tab, {"action": "ready"})
        self.assertLess(time.monotonic() - started, 2.0)
        release.set()
        support.settle(tab)
        self.assertTrue(any(message.get("kind") == "download-chunk" for message in tab.sent))

    def test_closing_staged_files_at_the_end_of_a_session_never_blocks_the_ui_thread(self):
        tab = self.connected()
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        class SlowFile:
            def close(self):
                entered.set()
                release.wait(10)

        tab._download = SlowFile()
        support.deliver(tab, {"action": "disconnect"})
        support.wait_until(entered.is_set, 5, "the file to be closed")
        started = time.monotonic()
        support.deliver(tab, {"action": "ready"})
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(tab.last_state["phase"], "disconnected")
        release.set()

    def test_a_late_upload_progress_report_cannot_touch_a_newer_session(self):
        tab = self.connected()
        entered, gate, reported = Event(), Event(), []
        self.addCleanup(gate.set)

        def slow_upload(connection, code, stage, progress):
            entered.set()
            gate.wait(10)
            progress(77)
            reported.append(True)

        data = b"G90\n" * 50
        with patch.object(transfer, "upload", slow_upload):
            self.send(tab, self.stage(tab, data), data)
            support.wait_until(entered.is_set, 5, "the upload to start")
            support.deliver(tab, {"action": "disconnect"})
            support.wait_until(lambda: tab.last_state["phase"] == "disconnected", 5, "the first session to end")
            support.deliver(tab, {"action": "connect", "address": self.printer.address, "accessCode": self.printer.code})
            support.wait_until(lambda: tab.last_state["phase"] == "connected", 5, "the second session")
            gate.set()
            support.wait_until(lambda: reported, 5, "the stale progress report")
        support.settle(tab)
        self.assertFalse(any(
            isinstance(state.get("upload"), dict) and state["upload"].get("bytes") == 77 for state in tab.states
        ))
        self.assertFalse(tab._state["transfer_busy"])

    def test_a_close_that_fails_does_not_leave_the_transfer_marked_busy(self):
        tab = self.connected()
        data = b"G90\n" * 50
        upload_id = self.stage(tab, data)
        self.addCleanup(tab._upload.file.close)
        with patch.object(transfer.UploadStage, "close", side_effect=OSError("disk gone")), \
                redirect_stderr(io.StringIO()):
            self.send(tab, upload_id, data)
            support.wait_until(lambda: tab.last_state["uploaded"], 5, "the upload to finish")
            support.settle(tab)
        self.assertFalse(tab._state["transfer_busy"])
        self.assertIsNone(tab._transfer_cancel)

    def test_the_storage_folder_is_never_looked_up_inside_the_message_handler(self):
        self.assertIsInstance(self.new_tab().get_ui(), str)
        self.assertEqual(support.host.storage_calls, [(current_thread().name, False)])
        support.host.storage_calls.clear()
        tab = self.connected()
        self.stage(tab, b"G90\n" * 50)
        self.assertEqual(support.host.storage_calls, [("cc2-commands", False)])


class StartPrintTests(PageTestCase):
    START = _operation("start-print", file="plate.gcode", bed="A", canvas=False, level=True, timelapse=False,
                       force_level=False)

    def start_tab(self, first_reply):
        replies = iter([first_reply, {}, {}])
        session = support.FakeSession({
            Method.STATUS: _idle(), Method.FILE_DETAIL: _FILE_DETAIL, Method.START: lambda params: next(replies),
        })
        snapshot = telemetry.read_snapshot(session)
        details = jobs.inspect_file(session, "local", "plate.gcode")
        session.calls.clear()
        return self.connected_tab(session, snapshot, file_detail=details), session

    def starts(self, session):
        return [call for call in session.calls if call.method == Method.START]

    def test_missing_leveling_data_is_explained_and_never_retried_automatically(self):
        tab, session = self.start_tab(lan.rejection(1026))
        support.host.dialogs.answers = ["yes"]
        support.deliver(tab, self.START)
        support.settle(tab)
        time.sleep(0.3)
        self.assertEqual(len(self.starts(session)), 1)
        self.assertEqual(tab.last_state["level_offer"], "plate.gcode")
        self.assertIn("forced bed leveling", tab.last_state["notice"])
        self.assertEqual(len(support.host.dialogs.calls), 1)

    def test_forced_leveling_needs_its_own_explicit_confirmation(self):
        tab, session = self.start_tab(lan.rejection(1026))
        support.host.dialogs.answers = ["yes", "yes"]
        support.deliver(tab, self.START)
        support.settle(tab)
        support.deliver(tab, {**self.START, "force_level": True})
        support.settle(tab)
        first, second = self.starts(session)
        self.assertIs(first.params["config"].get("bedlevel_force"), None)
        self.assertIs(second.params["config"]["bedlevel_force"], True)
        self.assertEqual(len(support.host.dialogs.calls), 2)
        self.assertIn("FORCED", support.host.dialogs.calls[1].text)
        self.assertNotIn("FORCED", support.host.dialogs.calls[0].text)
        self.assertIsNone(tab.last_state["level_offer"])

    def test_declining_the_forced_start_sends_nothing(self):
        tab, session = self.start_tab(lan.rejection(1026))
        support.host.dialogs.answers = ["yes", "no"]
        support.deliver(tab, self.START)
        support.settle(tab)
        support.deliver(tab, {**self.START, "force_level": True})
        support.settle(tab)
        self.assertEqual(len(self.starts(session)), 1)
        self.assertEqual(tab.last_state["notice"], "No command was sent.")

    def test_forced_leveling_cannot_be_requested_before_the_printer_asks_for_it(self):
        tab, session = self.start_tab({})
        support.deliver(tab, {**self.START, "force_level": True})
        support.settle(tab)
        self.assertEqual(self.starts(session), [])
        self.assertEqual(support.host.dialogs.calls, [])
        self.assertIn("Forced bed leveling", tab.last_state["notice"])


class UploadObserverTests(PageTestCase):
    """A file uploaded with OrcaSlicer's own Print button is found in the printer's file list and offered in the tab."""

    EVENTS = support.LifecycleEvent
    CODES = support.LifecycleEvtCode
    OLD = {"filename": "benchy.gcode", "size": 1000, "create_time": 100, "layer": 10}
    NEW = {"filename": "plate_1.gcode", "size": 4482, "create_time": 200, "layer": 20}
    OTHER = {"filename": "frame_2.gcode.3mf", "size": 9000, "create_time": 210, "layer": 30}
    LOG = "Elegoo Centauri Carbon 2 with Canvas LAN: OrcaSlicer upload event {}, code {}\n"
    LIST = "Choose the file in the list under Upload, files, and printing."
    OFFERED = "OrcaSlicer uploaded {}. Choose the filament and start it under Upload, files, and printing."
    TOAST = (
        "plate_1.gcode was uploaded to the printer. "
        "Open the Elegoo Centauri Carbon 2 with Canvas LAN tab to choose filament and start."
    )
    NONE = "OrcaSlicer finished an upload, but the printer's file list shows no new G-code file. " + LIST
    SEVERAL = (
        "OrcaSlicer finished an upload, but the printer's file list shows several new or changed G-code files, "
        "so the plugin cannot tell which one it was. " + LIST
    )
    NOT_WATCHING = (
        "OrcaSlicer finished an upload, but this tab was not watching when it began, so the plugin cannot tell "
        "which file it was. " + LIST
    )

    def setUp(self):
        super().setUp()
        self.files = [dict(self.OLD)]
        self.stack.enter_context(patch.object(page, "_UPLOAD_POLL_SECONDS", 0.3))
        self.stack.enter_context(patch.object(page, "_UPLOAD_POLL_INTERVAL", 0.02))
        self.stderr = self.stack.enter_context(redirect_stderr(io.StringIO()))

    def watching_tab(self, **state):
        session = support.FakeSession({
            Method.STATUS: _idle(),
            Method.FILES: lambda params: {
                "file_list": self.files[params["offset"]:params["offset"] + params["limit"]], "total": len(self.files),
            },
            Method.FILE_DETAIL: lambda params: {**_FILE_DETAIL, "filename": params["filename"]},
        })
        snapshot = telemetry.read_snapshot(session)
        session.calls.clear()
        return self.connected_tab(session, snapshot, **state), session

    def event(self, tab, event, **fields):
        support.deliver_event(tab, event, support.LifecycleEventContext(**fields))
        tab._commands.join()

    def upload(self, tab, change=None, **finished):
        self.event(tab, self.EVENTS.UploadStarted, name=".tmp.upload.x")
        if change is not None:
            change()
        self.event(tab, self.EVENTS.UploadFinished, name=".tmp.upload.x", **finished)

    def reads_only(self, session):
        self.assertEqual({call.method for call in session.calls} - {Method.FILES, Method.FILE_DETAIL}, set())
        self.assertEqual(support.host.dialogs.calls, [])

    def test_the_handler_only_queues_and_returns_while_the_printer_is_still_being_read(self):
        tab, session = self.watching_tab()
        gate = Event()
        self.addCleanup(gate.set)
        session.blockers[Method.FILES] = gate
        began = time.monotonic()
        # Inside the handler scope a printer request, dialog, notification or file open is a recorded violation.
        support.deliver_event(tab, self.EVENTS.UploadStarted, support.LifecycleEventContext(name=".tmp.upload.x"))
        self.assertLess(time.monotonic() - began, 0.5)
        support.wait_until(lambda: session.methods() == [Method.FILES], message="the worker to read the file list")
        self.assertTrue(session.calls[0].thread.startswith("cc2-commands"))
        gate.set()
        support.settle(tab)
        self.reads_only(session)
        self.assertEqual(support.host.notifications, [])

    def test_each_upload_event_writes_one_log_line_with_its_name_and_code_and_nothing_else(self):
        tab, _ = self.watching_tab()
        self.event(tab, self.EVENTS.UploadStarted, name="C:\\Users\\someone\\.tmp.upload.secret")
        self.event(
            tab, self.EVENTS.UploadFinished, code=self.CODES.Error, name="secret.gcode", msg="C:\\secret\\path refused",
        )
        self.assertEqual(
            self.stderr.getvalue(), self.LOG.format("UploadStarted", "Ok") + self.LOG.format("UploadFinished", "Error"),
        )

    def test_a_tab_that_is_not_connected_only_logs_the_event(self):
        tab = self.new_tab()
        self.event(tab, self.EVENTS.UploadStarted)
        self.event(tab, self.EVENTS.UploadFinished, code=self.CODES.Warn)
        self.assertEqual(
            self.stderr.getvalue(), self.LOG.format("UploadStarted", "Ok") + self.LOG.format("UploadFinished", "Warn"),
        )
        self.assertIsNone(tab._worker)
        self.assertEqual((tab.sent, support.host.notifications, support.host.dialogs.calls), ([], [], []))

    def test_every_other_event_is_ignored(self):
        tab, session = self.watching_tab()
        for event in self.EVENTS:
            if event.name.startswith("Upload"):
                continue
            for code in self.CODES:
                self.event(tab, event, code=code, name="plate.gcode", msg="detail")
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertIsNone(tab._worker)
        self.assertEqual((session.calls, tab.sent), ([], []))

    def test_a_handler_that_is_given_something_odd_does_not_raise(self):
        tab, session = self.watching_tab()
        support.deliver_event(tab, self.EVENTS.UploadFinished, object())
        support.deliver_event(tab, "UploadStarted", support.LifecycleEventContext())
        self.assertIsNone(tab._worker)
        self.assertEqual(session.calls, [])

    def test_one_new_file_is_inspected_and_offered_and_the_user_is_told_twice(self):
        tab, session = self.watching_tab()
        self.upload(tab, lambda: self.files.append(dict(self.NEW)))
        state = tab.last_state
        self.assertEqual(state["notice"], self.OFFERED.format("plate_1.gcode"))
        self.assertEqual(
            (state["uploaded"], state["files"], state["observed_upload"]),
            ("plate_1.gcode", None, {"path": "plate_1.gcode", "name": "plate_1.gcode"}),
        )
        self.assertEqual(
            (state["file_detail"]["path"], state["file_detail"]["tools"]),
            ("plate_1.gcode", [{"tool": 0, "name": "PLA", "color": "#EF9797"}]),
        )
        [toast] = support.host.notifications
        self.assertEqual(
            (toast.level, toast.text, toast.hyper_text, toast.on_click),
            (support.NotificationLevel.RegularNotificationLevel, self.TOAST, "", None),
        )
        self.assertTrue(toast.thread.startswith("cc2-commands"))
        self.assertEqual(session.methods(), [Method.FILES, Method.FILES, Method.FILE_DETAIL])
        self.assertTrue(all(call.thread.startswith("cc2-commands") for call in session.calls))
        self.assertEqual(session.calls[2].params, {"storage_media": "local", "filename": "plate_1.gcode"})
        self.reads_only(session)

    def test_a_file_that_changed_in_size_or_creation_time_counts_as_the_upload(self):
        for change in ({"size": 2000}, {"create_time": 999}):
            with self.subTest(change=change):
                self.files = [dict(self.OLD)]
                tab, _ = self.watching_tab()
                self.upload(tab, lambda: self.files.__setitem__(0, {**self.OLD, **change}))
                self.assertEqual(tab.last_state["notice"], self.OFFERED.format("benchy.gcode"))
                self.assertEqual(tab.last_state["uploaded"], "benchy.gcode")

    def test_no_new_sliced_file_says_so_after_the_list_was_read_for_a_while(self):
        tab, session = self.watching_tab()
        self.upload(tab, lambda: self.files.extend([
            {"filename": "notes.txt", "size": 5, "create_time": 300, "layer": 0},
            {"filename": "folder", "size": 0, "create_time": 301, "layer": 0, "type": "folder"},
        ]))
        self.assertEqual(tab.last_state["notice"], self.NONE)
        self.assertGreaterEqual(session.methods().count(Method.FILES), 4)
        self.assertNotIn(Method.FILE_DETAIL, session.methods())
        state = tab.last_state
        self.assertEqual((state["uploaded"], state["file_detail"], support.host.notifications), (None, None, []))
        self.reads_only(session)

    def test_a_file_that_shows_up_late_is_still_found_inside_the_window(self):
        tab, session = self.watching_tab()
        timer = Timer(0.1, lambda: self.files.append(dict(self.NEW)))
        self.addCleanup(timer.cancel)
        self.event(tab, self.EVENTS.UploadStarted)
        timer.start()
        self.event(tab, self.EVENTS.UploadFinished)
        self.assertEqual(tab.last_state["notice"], self.OFFERED.format("plate_1.gcode"))
        self.assertGreaterEqual(session.methods().count(Method.FILES), 3)

    def test_two_new_files_are_not_guessed_between(self):
        tab, session = self.watching_tab()
        self.upload(tab, lambda: self.files.extend([dict(self.NEW), dict(self.OTHER)]))
        self.assertEqual(tab.last_state["notice"], self.SEVERAL)
        self.assertNotIn(Method.FILE_DETAIL, session.methods())
        state = tab.last_state
        self.assertEqual((state["uploaded"], state["file_detail"], support.host.notifications), (None, None, []))
        self.reads_only(session)

    def test_an_error_code_shows_orcaslicers_message_cleaned_and_reads_nothing_more(self):
        tab, session = self.watching_tab()
        self.upload(tab, code=self.CODES.Error, msg="Upload failed:\u202e\x00 the printer refused the file")
        self.assertEqual(
            tab.last_state["notice"], "OrcaSlicer reported an upload error: Upload failed: the printer refused the file",
        )
        self.assertEqual(session.methods(), [Method.FILES])
        self.upload(tab, code=self.CODES.Error)
        self.assertEqual(tab.last_state["notice"], "OrcaSlicer reported that the upload failed.")
        self.assertEqual(support.host.notifications, [])

    def test_a_warning_code_changes_nothing_and_drops_the_baseline(self):
        tab, session = self.watching_tab()
        self.upload(tab, code=self.CODES.Warn, msg="cancelled")
        self.assertEqual(tab._state["notice"], "")
        self.assertEqual(session.methods(), [Method.FILES])
        self.event(tab, self.EVENTS.UploadFinished)
        self.assertEqual(tab.last_state["notice"], self.NOT_WATCHING)

    def test_a_finish_the_tab_did_not_see_begin_asks_the_user_to_choose_and_reads_nothing(self):
        tab, session = self.watching_tab()
        self.event(tab, self.EVENTS.UploadFinished)
        self.assertEqual(tab.last_state["notice"], self.NOT_WATCHING)
        self.assertEqual(session.calls, [])
        busy, busy_session = self.watching_tab(action_pending=True)
        self.upload(busy, lambda: self.files.append(dict(self.NEW)))
        self.assertEqual(busy.last_state["notice"], self.NOT_WATCHING)
        self.assertEqual(busy_session.calls, [])
        self.assertEqual(support.host.notifications, [])

    def test_a_baseline_from_an_earlier_session_is_not_used(self):
        tab, _ = self.watching_tab()
        self.event(tab, self.EVENTS.UploadStarted)
        tab._cancel = Event()
        self.event(tab, self.EVENTS.UploadFinished)
        self.assertEqual(tab.last_state["notice"], self.NOT_WATCHING)

    def test_a_disconnect_in_the_middle_of_the_first_read_leaves_nothing_behind(self):
        tab, session = self.watching_tab()
        owner = tab._cancel
        gate = Event()
        self.addCleanup(gate.set)
        session.blockers[Method.FILES] = gate
        support.deliver_event(tab, self.EVENTS.UploadStarted, support.LifecycleEventContext())
        support.wait_until(lambda: session.methods() == [Method.FILES], message="the first read")
        tab._disconnect()
        tab._closed(owner, "Disconnected.")
        gate.set()
        support.settle(tab)
        state = tab.last_state
        self.assertEqual(
            (state["phase"], state["uploaded"], state["file_detail"], state["observed_upload"]),
            ("disconnected", None, None, None),
        )
        self.assertIsNone(tab._upload_baseline)

    def test_a_disconnect_in_the_middle_of_the_poll_offers_nothing(self):
        tab, session = self.watching_tab()
        owner = tab._cancel
        self.event(tab, self.EVENTS.UploadStarted)
        self.files.append(dict(self.NEW))
        gate = Event()
        self.addCleanup(gate.set)
        session.blockers[Method.FILES] = gate
        support.deliver_event(tab, self.EVENTS.UploadFinished, support.LifecycleEventContext())
        support.wait_until(lambda: session.methods().count(Method.FILES) == 2, message="the poll's first read")
        tab._disconnect()
        tab._closed(owner, "Disconnected.")
        gate.set()
        support.settle(tab)
        state = tab.last_state
        self.assertEqual(
            (state["phase"], state["uploaded"], state["file_detail"], state["observed_upload"]),
            ("disconnected", None, None, None),
        )
        self.assertEqual(support.host.notifications, [])

    def test_a_failing_notification_does_not_undo_the_offer(self):
        support.host.notification_error = RuntimeError("OrcaSlicer is closing")
        tab, _ = self.watching_tab()
        self.upload(tab, lambda: self.files.append(dict(self.NEW)))
        self.assertEqual(tab.last_state["notice"], self.OFFERED.format("plate_1.gcode"))
        self.assertEqual(support.host.notifications, [])
        self.assertNotIn("unexpected", self.stderr.getvalue())

    def test_the_offered_file_still_needs_the_usual_native_confirmation_to_start(self):
        start = _operation(
            "start-print", file="plate_1.gcode", bed="A", canvas=False, level=True, timelapse=False, force_level=False,
        )
        for answer, sent in (("no", 0), ("yes", 1)):
            with self.subTest(answer=answer):
                self.files = [dict(self.OLD)]
                tab, session = self.watching_tab()
                self.upload(tab, lambda: self.files.append(dict(self.NEW)))
                self.assertNotIn(Method.START, session.methods())
                support.host.dialogs.calls.clear()
                support.host.dialogs.answers = [answer]
                support.deliver(tab, start)
                support.settle(tab)
                [dialog] = support.host.dialogs.calls
                self.assertEqual((dialog.buttons, dialog.icon), ("yes_no", "warning"))
                self.assertTrue(dialog.text.startswith("Start printing plate_1.gcode on the CC2?"))
                self.assertEqual(session.methods().count(Method.START), sent)


class PermissionFlowTests(PageTestCase):
    def printer_at_loopback_alias(self):
        try:
            printer = support.FakePrinter(address="127.0.0.2")
        except OSError:
            self.skipTest("this machine does not route 127.0.0.2")
        self.addCleanup(printer.close)
        self.stack.enter_context(support.printer_endpoints(printer))
        self.stack.enter_context(support.fast_pacing())
        self.stack.enter_context(patch.object(page, "_STATUS_INTERVAL", 0.1))
        return printer

    def connect(self, tab, printer):
        support.deliver(tab, {"action": "connect", "address": printer.address, "accessCode": printer.code})

    def test_first_connect_is_denied_once_with_one_prompt_then_works_after_approval(self):
        printer = self.printer_at_loopback_alias()
        support.load_plugin(package.CentauriCanvas)
        support.audit.enabled = True
        tab = self.new_tab()
        self.connect(tab, printer)
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == "disconnected", 4, "the denied connect")
        self.assertIn("blocked network access to the printer", tab.last_state["message"])
        self.assertIn("select Connect again", tab.last_state["message"])
        time.sleep(0.3)
        self.assertEqual(support.audit.prompts, ["127.0.0.2"])
        self.assertEqual(printer.http_requests, [])
        support.audit.approve("127.0.0.2")
        self.connect(tab, printer)
        support.wait_until(lambda: tab.last_state["phase"] == "connected", 5, "the approved connect")
        self.assertEqual(support.audit.prompts, ["127.0.0.2"])
        self.assertNotIn("127.0.0.1", [target for _, target in support.audit.denied])

    def test_without_the_declared_loopback_grant_the_mqtt_wakeup_socket_would_be_denied(self):
        printer = self.printer_at_loopback_alias()
        with patch.object(package, "_DECLARED_NETWORK", []):
            support.load_plugin(package.CentauriCanvas)
        support.audit.approve("127.0.0.2")
        support.audit.enabled = True
        tab = self.new_tab()
        self.connect(tab, printer)
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == "disconnected", 5, "the denied connect")
        self.assertIn("127.0.0.1", support.audit.prompts)
        # paho leaks its half-built wake-up socket when the bind is denied; collect it quietly.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
            support.wait_for_no_plugin_threads()
            gc.collect()


class ConnectionFailureTests(PageTestCase):
    """A failed Connect names what failed, so the user can tell a closed port from a silent network."""

    @staticmethod
    def failed_connect(tab, address="127.0.0.1", code="fake+code"):
        support.deliver(tab, {"action": "connect", "address": address, "accessCode": code})
        support.wait_until(lambda: tab.states and tab.last_state["phase"] == "disconnected", 8, "the failed connect")
        return tab.last_state["message"]

    def test_the_message_matches_the_kind_of_failure(self):
        cases = (
            (net.ConnectTimeout(80), ("Nothing answered on port 80", "LAN Only", "isolate")),
            (TimeoutError("stalled"), ("accepted the connection but did not answer",)),
            (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), ("refused the connection on port 80", "LAN Only")),
            (OSError(errno.EHOSTUNREACH, "unreachable"), ("no network route",)),
            (OSError(errno.EIO, "other"), ("Could not reach the printer",)),
        )
        for failure, expected in cases:
            with self.subTest(failure=type(failure).__name__):
                tab = self.new_tab()
                with patch.object(lan, "_PRIVATE_NETWORKS", support.LOOPBACK), \
                        patch.object(page, "open_system_info", side_effect=failure):
                    message = self.failed_connect(tab)
                for fragment in expected:
                    self.assertIn(fragment, message)

    def test_a_closed_mqtt_port_is_named_once_the_http_stage_has_succeeded(self):
        with support.FakePrinter() as printer, ExitStack() as stack:
            stack.enter_context(support.printer_endpoints(printer))
            stack.enter_context(support.fast_pacing())
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                closed = probe.getsockname()[1]
            stack.enter_context(patch.object(lan, "_MQTT_PORT", closed))
            tab = self.new_tab()
            message = self.failed_connect(tab, printer.address, printer.code)
        self.assertIn(f"refused the connection on port {closed}", message)


class HostStubTests(unittest.TestCase):
    def test_a_file_descriptor_opened_on_a_plugin_thread_is_flagged(self):
        # OrcaSlicer judges a path, but a descriptor has none, so it asks the user for a broad event-level
        # grant. The stub flags it so that no plugin code path can need that grant unnoticed.
        self.addCleanup(support.reset_host)
        outcome = []

        def work():
            fd = os.open(os.devnull, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            try:
                os.fdopen(fd, "rb").close()
                outcome.append(None)
            except PermissionError as error:
                outcome.append(error)
            finally:
                with suppress(OSError):
                    os.close(fd)

        thread = Thread(target=work, name="cc2-stub-test")
        thread.start()
        thread.join(10)
        self.assertIsInstance(outcome[0], PermissionError)
        self.assertEqual(len(support.violations), 1)
        support.violations.clear()

    def test_a_handler_scope_flags_a_printer_request_a_dialog_a_notification_and_a_file(self):
        self.addCleanup(support.reset_host)
        session = support.FakeSession()
        level = support.NotificationLevel.RegularNotificationLevel
        forbidden = {
            "a printer request": lambda: session.request(Method.FILES),
            "a dialog": lambda: support.host.ui.message("Sure?"),
            "a notification": lambda: support.host.ui.push_notification(level, "Hello"),
            "a file": lambda: open(__file__, "rb").close(),
        }
        for label, act in forbidden.items():
            with self.subTest(label):
                support.violations.clear()
                support._callback.active = True
                try:
                    with self.assertRaises(AssertionError):
                        act()
                finally:
                    support._callback.active = False
                self.assertEqual(len(support.violations), 1)
        support.violations.clear()


class PanelLoadTests(unittest.TestCase):
    def test_building_the_page_imports_no_module_lazily(self):
        # OrcaSlicer's bundled Python has no cached bytecode for the standard library, so a module imported
        # for the first time while the page is built is compiled and its bytecode written from inside the
        # plugin, which the host answers with a broad file-write permission prompt.
        script = "\n".join((
            "import sys",
            f"sys.path[:0] = {list(sys.path)!r}",
            "import support",
            "from centauri_canvas import page",
            "tab = page.ConnectionPage()",
            "tab._resolve_storage()",
            "before = set(sys.modules)",
            "tab.get_ui()",
            "print(sorted(set(sys.modules) - before))",
            "support.host.reset()",
        ))
        result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "[]")

    def test_handling_an_upload_event_imports_no_module_lazily(self):
        # The handler runs inside the audit context on OrcaSlicer's upload thread; a module imported there for
        # the first time would have its bytecode written from inside the plugin and prompt for a file-write grant.
        script = "\n".join((
            "import sys",
            f"sys.path[:0] = {list(sys.path)!r}",
            "import support",
            "from centauri_canvas import page",
            "tab = page.ConnectionPage()",
            "before = set(sys.modules)",
            "for event in (support.LifecycleEvent.UploadStarted, support.LifecycleEvent.UploadFinished,",
            "              support.LifecycleEvent.NewProject):",
            "    support.deliver_event(tab, event, support.LifecycleEventContext(msg='detail'))",
            "print(sorted(set(sys.modules) - before))",
            "support.host.reset()",
        ))
        result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "[]")


class ContractTests(PageTestCase):
    """The page's script and the Python handlers agree on every action, operation and state field."""

    @staticmethod
    def script_names(pattern):
        return set(re.findall(pattern, _PANEL))

    def test_every_action_the_page_posts_is_handled(self):
        actions = self.script_names(r'action:\s*"([a-z-]+)"') | self.script_names(r'data-action="([a-z-]+)"')
        self.assertGreaterEqual(len(actions), 15)
        for name in sorted(actions):
            with self.subTest(action=name):
                tab = self.new_tab()
                support.deliver(tab, {"action": name})
                support.settle(tab)
                self.assertNotEqual(tab._state["notice"], "That printer action is not supported.")

    def test_every_operation_the_page_dispatches_is_handled(self):
        names = (
            self.script_names(r'dispatch\("([a-z-]+)"') | self.script_names(r'data-operation="([a-z-]+)"')
            | self.script_names(r'data-form="([a-z-]+)"')
        )
        self.assertGreaterEqual(len(names), 25)
        session = support.FakeSession({Method.STATUS: support.IDLE_STATUS})
        tab = self.connected_tab(session, telemetry.read_snapshot(session))
        for name in sorted(names):
            with self.subTest(operation=name):
                tab._state["notice"] = ""
                support.deliver(tab, _operation(name))
                support.settle(tab)
                self.assertNotEqual(tab._state["notice"], "That printer operation is not supported.")

    def test_every_state_field_the_page_reads_is_published(self):
        used = self.script_names(r"\b(?:state|current)\.([a-z_]+)")
        message_fields = {"kind", "sequence", "jpeg", "id", "offset", "data"}
        published = set(page.ConnectionPage()._state)
        self.assertEqual(sorted(used - message_fields - published), [])

    def test_every_kind_of_message_the_page_posts_is_handled_by_the_script(self):
        source = Path(page.__file__).read_text(encoding="utf-8")
        posted = set(re.findall(r'"kind":\s*"([a-z-]+)"', source))
        handled = self.script_names(r'state\.kind === "([a-z-]+)"')
        self.assertEqual(posted, handled)

    def test_the_page_has_no_dynamic_code_sinks(self):
        for forbidden in (r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\.write", r"\beval\(",
                          r"new Function", r"\son[a-z]+=", r"javascript:", r"<iframe", r"\.open\(", r"target="):
            with self.subTest(pattern=forbidden):
                self.assertIsNone(re.search(forbidden, _PANEL))

    def test_there_is_no_storage_capacity_request(self):
        self.assertNotIn(1048, [int(method) for method in Method])
        self.assertNotIn("capacity", _PANEL.lower())
        session = support.FakeSession({Method.STATUS: support.IDLE_STATUS})
        tab = self.connected_tab(session, telemetry.read_snapshot(session))
        session.calls.clear()
        support.deliver(tab, _operation("capacity"))
        support.settle(tab)
        self.assertEqual(tab.last_state["notice"], "That printer operation is not supported.")
        self.assertEqual(session.calls, [])

    def test_the_jog_note_names_the_floor_the_code_enforces(self):
        self.assertIn(f"A negative Z step is refused when it would take Z below {device.Z_FLOOR_MM}mm.", _PANEL)

    def test_the_notice_is_one_status_bar_at_the_top_of_the_tab_that_stays_in_view(self):
        self.assertEqual(_PANEL.count('id="notice"'), 1)
        self.assertTrue(_PANEL.split("<body>", 1)[1].lstrip().startswith('<p id="notice" role="status"></p>'))
        rule = re.search(r"#notice\s*\{([^}]*)\}", _PANEL)
        self.assertIsNotNone(rule)
        for declaration in ("position: sticky", "top: 0", "min-height:", "background:"):
            self.assertIn(declaration, rule.group(1))

    def test_the_banner_for_a_file_uploaded_from_orcaslicer_is_a_text_only_status_line_in_the_file_detail(self):
        detail = _PANEL.split('<div id="file-detail" hidden>', 1)[1]
        self.assertTrue(detail.lstrip().startswith('<p id="observed" role="status" hidden></p>'))
        self.assertEqual(_PANEL.count('id="observed"'), 1)
        self.assertIn('ui("observed").textContent', _PANEL)
        self.assertIn("Uploaded by OrcaSlicer: ${detail.name}", _PANEL)
        self.assertIn(". Choose the filament below and confirm to start.", _PANEL)


class PolicyTests(PageTestCase):
    """The page is served with a Content-Security-Policy computed from its own script."""

    def policy(self, html):
        found = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', html)
        self.assertIsNotNone(found)
        return dict(item.split(" ", 1) for item in found.group(1).split("; "))

    def test_only_the_pages_own_inline_script_may_run_and_nothing_may_reach_the_network(self):
        html = page.ConnectionPage().get_ui()
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertEqual(len(scripts), 1)
        digest = base64.b64encode(hashlib.sha256(scripts[0].encode("utf-8")).digest()).decode()
        policy = self.policy(html)
        self.assertEqual(policy["script-src"], f"'sha256-{digest}'")
        for directive in ("default-src", "connect-src", "form-action", "base-uri", "frame-src", "object-src"):
            self.assertEqual(policy[directive], "'none'", directive)
        self.assertEqual(policy["style-src"], "'unsafe-inline'")
        self.assertEqual((policy["img-src"], policy["media-src"]), ("data: blob:", "blob:"))
        self.assertNotIn("unsafe-eval", html.split("</head>")[0])
        self.assertLess(html.index("Content-Security-Policy"), html.index("<script>"))

    def test_the_policy_follows_the_script_when_it_changes(self):
        for body in ("a()", "let x = '\u00e9\u2014';\nrun(x);\n"):
            digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
            self.assertIn(f"script-src 'sha256-{digest}'", page._content_security_policy(f"<p></p><script>{body}</script>"))
        self.assertIn("script-src 'none'", page._content_security_policy("<p>no script</p>"))

    def test_the_filament_list_is_filled_in_from_the_vendor_table(self):
        html = page.ConnectionPage().get_ui()
        self.assertEqual(html.count('data-code="0x'), len(materials.FILAMENTS))
        self.assertIn(
            '<option value="PAHT-CF" data-type="PA" data-code="0x0402" data-min="280" data-max="320">PAHT-CF</option>', html,
        )
        self.assertNotIn("<!--materials-->", html)

    def test_the_policy_can_be_switched_off_for_troubleshooting(self):
        with patch.dict("os.environ", {page._CSP_OFF_VARIABLE: "1"}):
            self.assertNotIn("Content-Security-Policy", page.ConnectionPage().get_ui())
        with patch.dict("os.environ", {page._CSP_OFF_VARIABLE: "yes"}):
            self.assertIn("Content-Security-Policy", page.ConnectionPage().get_ui())


if __name__ == "__main__":
    unittest.main()
