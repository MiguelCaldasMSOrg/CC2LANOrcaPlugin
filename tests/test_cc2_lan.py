import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import count
from socket import AF_INET, SOCK_STREAM, socket
from threading import Event, Thread
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import support
from cc2_lan_orca_plugin import camera, lan, page, telemetry

_ACCESS_CODE = "fake+code&123"
_SERIAL = "FAKE-CC2"
_LOOPBACK = support.LOOPBACK
_PRINTING = {
    "error_code": 0,
    "machine_status": {"status": 2, "sub_status": 2075, "progress": 32},
    "print_status": {"filename": "test.gcode", "current_layer": 3, "total_layer": 12, "print_duration": 112},
    "extruder": {"temperature": 210, "target": 215},
    "gcode_move_inf": {"x": 1.5, "z": 2.0, "speed_mode": 1},
    "fans": {"fan": {"speed": 50, "rpm": 600}},
}
_CANVAS = {
    "error_code": 0,
    "canvas_info": {
        "auto_refill": False,
        "active_canvas_id": 1,
        "active_tray_id": 2,
        "canvas_list": [{
            "canvas_id": 1,
            "connected": 1,
            "tray_list": [{
                "tray_id": 2, "filament_type": "PLA", "filament_color": "#303030", "status": 2,
            }],
        }],
    },
}


class HttpConnectionTests(unittest.TestCase):
    @contextmanager
    def fake_printer(self, status, body, location=None, *, content_type=None):
        requests = []

        class PrinterHandler(BaseHTTPRequestHandler):
            def do_GET(handler):
                requests.append((handler.path, handler.headers.get("X-Token")))
                handler.send_response(status)
                handler.send_header("Content-Length", str(len(body)))
                if content_type:
                    handler.send_header("Content-Type", content_type)
                if location is not None:
                    handler.send_header("Location", location)
                handler.end_headers()
                handler.wfile.write(body)

            def log_message(self, format, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), PrinterHandler) as server:
            server.timeout = 3
            server_thread = Thread(target=server.handle_request, daemon=True)
            server_thread.start()
            try:
                with patch.object(lan, "_PRIVATE_NETWORKS", _LOOPBACK):
                    if content_type:
                        with patch.object(camera, "_PORT", server.server_port):
                            with closing(camera.open_camera("127.0.0.1")) as connection:
                                yield connection, requests
                    else:
                        with patch.object(lan, "_HTTP_PORT", server.server_port):
                            with closing(lan.open_system_info("127.0.0.1", _ACCESS_CODE)) as connection:
                                yield connection, requests
            finally:
                server_thread.join(timeout=4)

    def test_sends_authenticated_system_info_request(self):
        payload = json.dumps({"error_code": 0, "system_info": {"sn": _SERIAL}}).encode()
        with self.fake_printer(200, payload) as (connection, requests):
            self.assertEqual(lan.read_serial(connection), _SERIAL)
        [(target, header)] = requests
        parsed = urlsplit(target)
        self.assertEqual(parsed.path, "/system/info")
        self.assertEqual(parse_qs(parsed.query), {"X-Token": [_ACCESS_CODE]})
        self.assertEqual(header, _ACCESS_CODE)

    def test_rejects_non_lan_destinations_and_invalid_access_codes(self):
        for address, code in (
            ("8.8.8.8", _ACCESS_CODE),
            ("127.0.0.1", _ACCESS_CODE),
            ("http://192.168.1.50", _ACCESS_CODE),
            ("192.168.1.50", ""),
            ("192.168.1.50", "bad\r\nheader"),
        ):
            with self.subTest(address=address), self.assertRaisesRegex(lan.LanError, "Enter"):
                lan.validate_target(address, code)

    def test_does_not_follow_redirects(self):
        with self.fake_printer(302, b"", location="/redirect") as (connection, requests):
            with self.assertRaisesRegex(lan.LanError, "HTTP 302"):
                lan.read_serial(connection)
        self.assertEqual(len(requests), 1)

    def test_auth_failure_does_not_repeat_the_response_body(self):
        with self.fake_printer(401, _ACCESS_CODE.encode()) as (connection, _):
            with self.assertRaisesRegex(lan.LanError, "rejected") as error:
                lan.read_serial(connection)
        self.assertNotIn(_ACCESS_CODE, str(error.exception))

    def test_serial_cannot_change_mqtt_topic(self):
        body = b'{"error_code":0,"system_info":{"sn":"another/printer/+"}}'
        with self.fake_printer(200, body) as (connection, _):
            with self.assertRaisesRegex(lan.LanError, "serial number"):
                lan.read_serial(connection)

    def test_reads_real_http_mjpeg_without_sending_the_lan_code(self):
        frame = b"\xff\xd8frame-data\xff\xd9"
        body = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n--frame--\r\n"
        with self.fake_printer(200, body, content_type="multipart/x-mixed-replace; boundary=frame") as (connection, requests):
            self.assertEqual(list(camera.iter_frames(connection, Event())), [frame])
        self.assertEqual(requests, [("/video", None)])

    def test_camera_does_not_follow_redirects(self):
        with self.fake_printer(302, b"", location="/redirect", content_type="text/html") as (connection, requests):
            with self.assertRaisesRegex(lan.LanError, "HTTP 302"):
                list(camera.iter_frames(connection, Event()))
        self.assertEqual(requests, [("/video", None)])


class CameraFramingTests(unittest.TestCase):
    @staticmethod
    def _response(pieces):
        headers = Message()
        headers["Content-Type"] = "multipart/x-mixed-replace; boundary=frame"
        response = Mock(status=200, headers=headers)
        response.read1.side_effect = [*pieces, b""]
        connection = Mock()
        connection.getresponse.return_value = nullcontext(response)
        return connection, response

    def test_split_boundaries_and_images_do_not_mix_frames(self):
        first = b"\xff\xd8first\xff\xd9"
        second = b"\xff\xd8second\xff\xd9"
        payload = (
            b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + first
            + b"\r\n--frame\nContent-Type: image/jpeg\n\n" + second + b"\n--frame--\n"
        )
        connection, _ = self._response([payload[i:i + 3] for i in range(0, len(payload), 3)])
        self.assertEqual(list(camera.iter_frames(connection, Event())), [first, second])

    def test_rejects_an_oversized_frame_even_with_both_boundaries(self):
        payload = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8oversize\xff\xd9\r\n--frame--"
        connection, _ = self._response([payload])
        with patch.object(camera, "_MAX_FRAME_BYTES", 8), self.assertRaisesRegex(lan.LanError, "size limit"):
            list(camera.iter_frames(connection, Event()))

    def test_stopping_discards_buffered_frames(self):
        cancel = Event()
        frame = b"\xff\xd8first\xff\xd9"
        part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
        connection, response = self._response([part + part + b"--frame--\r\n"])
        frames = camera.iter_frames(connection, cancel)
        self.assertEqual(next(frames), frame)
        cancel.set()
        self.assertEqual(list(frames), [])
        response.read1.assert_called_once()

    def test_a_flood_of_minimal_frames_is_cut_off_instead_of_pinning_a_core(self):
        part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8\xff\xd9\r\n"
        connection, response = self._response([part * 5000, part * 5000])
        seen = []
        with self.assertRaisesRegex(lan.LanError, "faster than a real camera"):
            for frame in camera.iter_frames(connection, Event()):
                seen.append(frame)
        self.assertLessEqual(len(seen), camera._MAX_FRAMES_PER_SECOND)
        response.read1.assert_called_once()

    def test_a_stream_of_huge_frames_is_cut_off_by_the_throughput_limit(self):
        part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8" + b"x" * 600 + b"\xff\xd9\r\n"
        connection, _ = self._response([part * 6])
        with patch.object(camera, "_MAX_BYTES_PER_SECOND", 1000), self.assertRaisesRegex(lan.LanError, "faster than a real camera"):
            list(camera.iter_frames(connection, Event()))

    def test_a_real_camera_rate_is_never_throttled_however_long_it_streams(self):
        part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8frame\xff\xd9\r\n"
        connection, _ = self._response([part * 300 + b"--frame--\r\n"])
        ticks = count()
        with patch.object(camera, "monotonic", side_effect=lambda: next(ticks) * 0.02):
            self.assertEqual(len(list(camera.iter_frames(connection, Event()))), 300)

    def test_a_steady_stream_outlasts_the_frame_deadline_because_each_frame_restarts_it(self):
        part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8frame\xff\xd9\r\n"
        connection, _ = self._response([part] * 100 + [b"--frame--\r\n"])
        ticks = count()
        with patch.object(camera, "monotonic", side_effect=lambda: next(ticks) * 0.5):
            self.assertEqual(len(list(camera.iter_frames(connection, Event()))), 100)

    def test_a_peer_that_never_finishes_a_frame_is_cut_off_after_the_frame_deadline(self):
        first = b"\xff\xd8first\xff\xd9"
        opening = (
            b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + first
            + b"\r\n--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8"
        )
        connection, response = self._response([opening, *[b"x"] * 50])
        ticks = count()
        with patch.object(camera, "monotonic", side_effect=lambda: float(next(ticks))), \
                patch.object(camera, "_FRAME_DEADLINE", 5.0):
            frames = camera.iter_frames(connection, Event())
            self.assertEqual(next(frames), first)
            with self.assertRaisesRegex(lan.LanError, "complete frame in time"):
                next(frames)
        self.assertLess(response.read1.call_count, 20)

    def test_every_frame_re_arms_the_sockets_absolute_deadline(self):
        part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8frame\xff\xd9\r\n"
        connection, _ = self._response([part * 3 + b"--frame--\r\n"])
        self.assertEqual(len(list(camera.iter_frames(connection, Event()))), 3)
        self.assertEqual(connection.guard.rearm.call_args_list, [call(camera._FRAME_DEADLINE)] * 4)


class StreamPathTests(unittest.TestCase):
    def test_only_the_printers_own_mjpeg_service_is_accepted(self):
        for url, expected in (
            ("http://192.168.1.50:8080/?action=stream", "/?action=stream"),
            ("http://192.168.1.50:8080/video", "/video"),
            ("http://192.168.1.50:8080", "/"),
            ("http://192.168.1.50:8080/a/b-c_d.mjpg?x=1&y=2", "/a/b-c_d.mjpg?x=1&y=2"),
        ):
            with self.subTest(url=url):
                self.assertEqual(camera.stream_path("192.168.1.50", url), expected)
        for url in (
            "http://192.168.1.51:8080/video", "http://192.168.1.50:80/video", "http://192.168.1.50/video",
            "https://192.168.1.50:8080/video", "http://user@192.168.1.50:8080/video",
            "http://192.168.1.50:8080/video#frag", "//192.168.1.50:8080/video", "/video", "",
            "http://192.168.1.50:8080/a b", "http://192.168.1.50:8080/\r\nX: y", "http://192.168.1.50:99999/",
            "http://192.168.1.50:8080/" + "a" * 400, "http://evil.example:8080/video", "http://[::1]:8080/",
            "http://192.168.1.50:8080/%00x\u202e", "http://192.168.1.50:8080/video;rm", None, 5, b"http://x",
        ):
            with self.subTest(url=url):
                self.assertIsNone(camera.stream_path("192.168.1.50", url))


def _encoded_string(value):
    data = value.encode()
    return len(data).to_bytes(2, "big") + data


def _write_packet(peer, header, body):
    length = len(body)
    remaining = bytearray()
    while length >= 128:
        remaining.append((length % 128) | 128)
        length //= 128
    remaining.append(length)
    peer.sendall(bytes([header]) + bytes(remaining) + body)


def _read_packet(stream):
    header = stream.read(1)[0]
    length = 0
    for shift in range(0, 28, 7):
        encoded = stream.read(1)[0]
        length += (encoded & 127) << shift
        if encoded < 128:
            return header, stream.read(length)
    raise AssertionError("Invalid MQTT packet length")


def _read_publish(peer, stream):
    header, body = _read_packet(stream)
    if header != 0x32:
        raise AssertionError(f"Expected QoS 1 publish, got header {header:#x}")
    topic_end = 2 + int.from_bytes(body[:2], "big")
    _write_packet(peer, 0x40, body[topic_end:topic_end + 2])
    return body[2:topic_end].decode(), json.loads(body[topic_end + 2:])


class MqttProtocolTests(unittest.TestCase):
    def test_registers_reads_status_and_canvas_and_pauses_over_mqtt(self):
        with socket(AF_INET, SOCK_STREAM) as listener, ThreadPoolExecutor(max_workers=1) as worker, support.fast_pacing():
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(4)
            broker = worker.submit(self._serve_printer, listener)
            with patch.object(lan, "_MQTT_PORT", listener.getsockname()[1]), patch.object(lan, "_PRIVATE_NETWORKS", _LOOPBACK):
                with closing(lan.MqttSession(Event())) as session:
                    session.connect("127.0.0.1", _ACCESS_CODE)
                    session.register(_SERIAL)
                    view = telemetry.read_snapshot(session)
                    self.assertEqual(view["state"], "Printing")
                    self.assertEqual(view["job"]["progress"], 32)
                    self.assertEqual(view["temperatures"]["Nozzle"], {"current": 210, "target": 215})
                    self.assertEqual(view["position"]["x"], 1.5)
                    tray = view["canvas"]["units"][0]["trays"][0]
                    self.assertEqual((tray["id"], tray["material"], tray["color"], tray["state"]), (2, "PLA", "#303030", "Loaded"))
                    guard = telemetry.action_guard(view, telemetry.Action.PAUSE)
                    self.assertIsNotNone(guard)
                    telemetry.run_action(session, telemetry.Action.PAUSE, guard)
            broker.result(timeout=5)

    def _serve_printer(self, listener):
        peer, _ = listener.accept()
        with peer, peer.makefile("rb") as stream:
            peer.settimeout(4)
            header, hello = _read_packet(stream)
            self.assertEqual(header, 0x10)
            self.assertTrue(hello.endswith(_encoded_string("elegoo") + _encoded_string(_ACCESS_CODE)))
            _write_packet(peer, 0x20, b"\x00\x00")
            header, subscribe = _read_packet(stream)
            self.assertEqual(header, 0x82)
            self.assertIn(b"/api_response\x01", subscribe)
            self.assertIn(b"/register_response\x01", subscribe)
            _write_packet(peer, 0x90, subscribe[:2] + b"\x01\x01")
            topic, registered = _read_publish(peer, stream)
            self.assertEqual(topic, f"elegoo/{_SERIAL}/api_register")
            client_id = registered["client_id"]
            self.assertRegex(client_id, r"^1_PC_\d{4}$")
            self.assertEqual(registered["request_id"], f"{client_id}_req")
            self._reply(
                peer, f"elegoo/{_SERIAL}/{client_id}_req/register_response",
                {"client_id": client_id, "error": "ok"},
            )
            device_topic = f"elegoo/{_SERIAL}/{client_id}"
            for expected, response in ((1002, _PRINTING), (2005, _CANVAS), (1002, _PRINTING), (1021, {"error_code": 0})):
                topic, command = _read_publish(peer, stream)
                self.assertEqual((topic, command["method"], command["params"]), (f"{device_topic}/api_request", expected, {}))
                reply_topic = f"{device_topic}/api_response"
                bad = {"result": {"error_code": 1001}}
                self._reply(peer, reply_topic, {"id": command["id"] - 1} | bad)
                self._reply(peer, reply_topic, {"id": command["id"]} | bad, header=0x31)
                self._reply(peer, reply_topic, {"id": command["id"], "result": response})
            self.assertEqual(_read_packet(stream), (0xE0, b""))

    @staticmethod
    def _reply(peer, topic, payload, header=0x30):
        _write_packet(peer, header, _encoded_string(topic) + json.dumps(payload).encode())


class StatusViewTests(unittest.TestCase):
    @staticmethod
    def view(extra=None, **machine):
        return telemetry._status_view({"machine_status": machine} | (extra or {}), None, "")

    def test_include_canvas_only_decides_whether_a_separate_canvas_request_may_be_sent(self):
        inline = support.FakeSession({lan.Method.STATUS: _PRINTING | {"canvas_info": _CANVAS["canvas_info"]}})
        for include in (True, False):
            with self.subTest(include=include):
                inline.calls.clear()
                view = telemetry.read_snapshot(inline, include_canvas=include)
                self.assertEqual(view["canvas"]["units"][0]["trays"][0]["id"], 2)
                self.assertEqual(inline.methods(), [lan.Method.STATUS])
        bare = support.FakeSession({lan.Method.STATUS: _PRINTING, lan.Method.CANVAS: _CANVAS})
        self.assertIsNone(telemetry.read_snapshot(bare, include_canvas=False)["canvas"])
        self.assertEqual(bare.methods(), [lan.Method.STATUS])
        self.assertIsNotNone(telemetry.read_snapshot(bare)["canvas"])
        self.assertEqual(bare.methods(), [lan.Method.STATUS, lan.Method.STATUS, lan.Method.CANVAS])

    def test_every_vendor_machine_state_has_a_name(self):
        names = {
            -1: "Offline", 0: "Initializing", 1: "Idle", 2: "Print in progress", 3: "Loading filament",
            4: "Unloading filament", 5: "Bed leveling", 6: "PID calibration", 7: "Resonance test", 8: "Self-check",
            9: "Updating", 10: "Homing", 11: "Receiving a file", 12: "Generating time-lapse video",
            13: "External filament operation", 14: "Emergency stop", 15: "Resuming after power loss",
            16: "Updating a component", 17: "Foreign object detection",
        }
        for code, name in names.items():
            with self.subTest(code=code):
                self.assertEqual(self.view(status=code)["state"], name)
        self.assertEqual(self.view(status=99)["state"], "Unknown (99)")

    def test_sub_states_use_the_vendor_panel_names_and_the_raw_codes_stay_visible(self):
        self.assertEqual(self.view(status=2, sub_status=1096)["state"], "Cooling nozzle")
        self.assertEqual(self.view(status=2, sub_status=1906)["state"], "Cooling bed")
        self.assertEqual(self.view(status=1, sub_status=1041)["state"], "Idle (Environment too cold)")
        self.assertEqual(self.view(status=3, sub_status=1151)["state"], "Loading filament (Canvas load: heating nozzle)")
        view = self.view(status=2, sub_status=2505)
        self.assertEqual(view["state"], "Interrupted (filament problem)")
        self.assertEqual((view["state_code"], view["substate_code"]), (2, 2505))

    def test_an_interrupted_print_with_a_job_can_still_be_resumed_or_stopped(self):
        view = self.view({"print_status": {"filename": "a.gcode"}}, status=2, sub_status=2505)
        self.assertEqual(view["actions"], ["resume", "stop"])

    def test_idle_is_not_the_same_as_a_just_finished_print(self):
        idle, finished = self.view(status=1), self.view(status=2, sub_status=2077)
        printing = self.view(status=2, sub_status=2075)
        self.assertEqual((idle["idle"], finished["idle"], finished["finished"]), (True, False, True))
        self.assertIsNone(telemetry.not_ready_reason(idle))
        self.assertIn("just finished a print", telemetry.not_ready_reason(finished))
        self.assertIsNone(telemetry.not_ready_reason(finished, allow_finished=True))
        self.assertEqual(telemetry.not_ready_reason(printing, allow_finished=True), "The printer is not idle (Printing).")

    def test_faults_come_from_exception_status_and_the_exception_object(self):
        view = self.view(
            {"exception": {"exception_code": {"109": {"time": 5}, "5001": {"time": 6}, "junk": {}}}},
            status=1, exception_status=[109, 1026, 0, "x", -5, 1026],
        )
        self.assertEqual(view["faults"], [
            {"code": 109, "label": "Filament runout"},
            {"code": 1026, "label": "No bed-leveling data"},
            {"code": 5001, "label": "Printer fault 5001"},
        ])

    def test_fault_lists_are_bounded_and_garbage_is_ignored(self):
        self.assertEqual(len(self.view(status=1, exception_status=list(range(1, 500)))["faults"]), 8)
        self.assertEqual(self.view({"exception": []}, status=1, exception_status="oops")["faults"], [])
        self.assertEqual(self.view({"exception": {"exception_code": {"9" * 40: {}}}}, status=1)["faults"], [])

    def test_the_filament_sensor_is_a_three_state_switch(self):
        for raw, expected in ((1, True), (0, False), ("yes", None), (None, None)):
            with self.subTest(raw=raw):
                extra = {"extruder": {"filament_detected": raw}}
                self.assertIs(self.view(extra, status=1)["filament_detected"], expected)
        self.assertIsNone(self.view(status=1)["filament_detected"])

    def test_vendor_shaped_status_with_gcode_move_and_tool_head_parses(self):
        view = self.view({
            "gcode_move": {"x": 1.5, "y": 2, "z": 3.25, "speed_mode": 1},
            "tool_head": {"homed_axes": "xy"},
            "external_device": {"camera": True, "u_disk": False},
            "fans": {"fan": {"speed": 127.5}, "box_fan": {"speed": 0}},
            "led": {"status": 1},
        }, status=1, sub_status=0)
        self.assertEqual(view["position"], {"x": 1.5, "y": 2, "z": 3.25})
        self.assertEqual((view["homed_axes"], view["camera"], view["usb"], view["light"]), ("xy", True, False, 1))
        self.assertEqual(view["fans"]["Part"], {"percent": 50, "rpm": None})
        self.assertEqual(view["fans"]["Chamber"], {"percent": 0, "rpm": None})
        self.assertEqual(view["speed_mode"], 1)

    def test_fan_speeds_are_whole_percent_of_the_printers_0_to_255_scale(self):
        for raw, percent in ((0, 0), (127, 50), (128, 50), (255, 100), (127.5, 50), (255.0, 100), (3, 1)):
            with self.subTest(raw=raw):
                fan = self.view({"fans": {"fan": {"speed": raw, "rpm": 900}}}, status=1)["fans"]["Part"]
                self.assertEqual(fan, {"percent": percent, "rpm": 900})
        for raw in (None, "127", True, float("nan")):
            with self.subTest(raw=raw):
                self.assertEqual(self.view({"fans": {"fan": {"speed": raw}}}, status=1)["fans"]["Part"]["percent"], None)
        self.assertNotIn("speed", self.view({"fans": {"fan": {"speed": 127}}}, status=1)["fans"]["Part"])


class PrinterControlTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(support.reset_host)

    def test_never_sends_print_control_after_job_changes(self):
        session = Mock()
        session.request.return_value = _PRINTING | {"print_status": {"filename": "new.gcode"}}
        with self.assertRaisesRegex(lan.ReplyError, "No command was sent"):
            telemetry.run_action(session, telemetry.Action.STOP, ("test.gcode", 112))
        session.request.assert_called_once_with(lan.Method.STATUS)

    def test_refill_requires_connected_canvas_and_explicit_boolean(self):
        session = Mock()
        session.request.side_effect = [
            {"machine_status": {"status": 1}}, _CANVAS, {"error_code": 0},
        ]
        telemetry.run_action(session, telemetry.Action.REFILL_ON, ("refill-on", None))
        self.assertEqual(session.request.call_args_list, [
            call(lan.Method.STATUS), call(lan.Method.CANVAS),
            call(lan.Method.SET_AUTO_REFILL, {"auto_refill": True}),
        ])

    def test_missing_control_ack_is_not_retried_or_reported_as_success(self):
        session = Mock()
        session.request.side_effect = [_PRINTING, lan.ReplyTimeout("No reply.")]
        with self.assertRaisesRegex(lan.ReplyError, "Check the printer before trying again"):
            telemetry.run_action(session, telemetry.Action.STOP, ("test.gcode", 112))
        self.assertEqual(session.request.call_args_list, [call(lan.Method.STATUS), call(lan.Method.STOP)])

    def test_canvas_failure_does_not_hide_printer_telemetry(self):
        session = Mock()
        session.request.side_effect = [_PRINTING, lan.ReplyError("Unsupported Canvas request.")]
        snapshot = telemetry.read_snapshot(session)
        self.assertEqual(snapshot["state"], "Printing")
        self.assertIsNone(snapshot["canvas"])
        self.assertEqual(snapshot["canvas_error"], "Unsupported Canvas request.")

    def test_declined_native_confirmation_does_not_run_stop(self):
        tab = page.ConnectionPage()
        self.addCleanup(support.stop_tabs, tab)
        session = support.FakeSession()
        tab._cancel, tab._session = Event(), session
        tab._state.update(phase="connected", snapshot=telemetry._status_view(_PRINTING, None, ""))
        support.host.dialogs.answers = ["no"]
        support.deliver(tab, {"action": "stop"})
        support.settle(tab)
        self.assertEqual(session.calls, [])
        self.assertEqual(tab.last_state["notice"], "No command was sent.")
        self.assertFalse(tab.last_state["action_pending"])
        self.assertEqual(tab.last_state["controls_pending"], [])


if __name__ == "__main__":
    unittest.main()
