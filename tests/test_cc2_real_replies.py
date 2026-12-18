"""The plugin against replies captured from a real printer.

tests/fixtures/cc2_fw_02_02_00_03.json holds what a Centauri Carbon 2 with Canvas (firmware 02.02.00.03, LAN Only,
idle, no filament loaded) sent, with names, task ids, timestamps, the serial number and the address replaced by
fakes. The loopback fake printer serves those replies, so they pass through the real MQTT session as well as the
parsers. The simulators' other replies are synthetic; this is the one place where the shapes are the printer's own.
"""
import json
import time
import unittest
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

import support
from cc2_lan_orca_plugin import camera, device, jobs, lan, telemetry, transfer

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "cc2_fw_02_02_00_03.json").read_text("utf-8"))
REPLIES = FIXTURE["replies"]
FIXTURE_ADDRESS = FIXTURE["system_info"]["system_info"]["ip"]
SERIAL = FIXTURE["system_info"]["system_info"]["sn"]


def _reply(captured: dict) -> dict:
    """A captured reply as the fake printer's handlers expect it (the fake adds error_code itself)."""
    return {key: value for key, value in captured.items() if key != "error_code"}


def _file_page(params):
    return _reply(REPLIES["1044"][str(params.get("offset", 0))])


def _file_detail(params):
    name = params["filename"].lstrip("/")
    return _reply(next(detail for detail in REPLIES["1046"] if detail["filename"] == name))


class RealReplyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.addCleanup(support.reset_host)
        self.printer = stack.enter_context(support.FakePrinter(serial=SERIAL))
        stack.enter_context(support.printer_endpoints(self.printer))
        stack.enter_context(support.fast_pacing())
        self.printer.system_info = FIXTURE["system_info"]
        self.printer.handlers.update({
            lan.Method.ATTRIBUTES: _reply(REPLIES["1001"]), lan.Method.STATUS: _reply(REPLIES["1002"]),
            lan.Method.CANVAS: _reply(REPLIES["2005"]), lan.Method.EXTERNAL_FILAMENT: _reply(REPLIES["1061"]),
            lan.Method.CAPACITY: _reply(REPLIES["1048"]), lan.Method.CAMERA_URL: _reply(REPLIES["1042"]),
            lan.Method.HISTORY: _reply(REPLIES["1036"]), lan.Method.FILES: _file_page,
            lan.Method.FILE_DETAIL: _file_detail,
        })
        self.session = lan.MqttSession(Event())
        self.addCleanup(self._close)
        self.session.connect(self.printer.address, self.printer.code)
        self.session.register(self.printer.serial)

    def _close(self):
        self.session.close()
        support.wait_for_no_plugin_threads()

    def test_system_info_with_all_of_its_real_keys_yields_the_serial_number(self):
        with closing(lan.open_system_info(self.printer.address, self.printer.code, lan.info_guard(Event()))) as connection:
            self.assertEqual(lan.read_serial(connection), SERIAL)

    def test_the_printer_name_model_and_firmware(self):
        self.assertEqual(
            device.attributes(self.session),
            {"name": "Centauri Carbon 2", "model": "Centauri Carbon 2", "firmware": "02.02.00.03"},
        )

    def test_the_idle_status_of_a_printer_that_has_not_been_homed(self):
        snapshot = telemetry.read_snapshot(self.session, include_canvas=True)
        self.assertEqual((snapshot["state"], snapshot["state_code"], snapshot["substate_code"]), ("Idle", 1, 0))
        self.assertTrue(snapshot["idle"])
        self.assertFalse(snapshot["finished"])
        self.assertEqual(snapshot["faults"], [])
        self.assertIs(snapshot["filament_detected"], False)  # the printer sends the integer 0
        self.assertEqual(snapshot["temperatures"], {
            "Nozzle": {"current": 25, "target": 0}, "Bed": {"current": 21, "target": 0},
            "Chamber": {"current": 21, "target": None},
        })
        self.assertEqual(set(snapshot["fans"]), {"Part", "Auxiliary", "Chamber", "Heatsink", "Controller"})
        self.assertEqual(
            (snapshot["light"], snapshot["speed_mode"], snapshot["homed_axes"], snapshot["usb"], snapshot["camera"]),
            (0, 1, "", False, True),
        )
        self.assertEqual(snapshot["position"], {"x": 5.0, "y": 5.0, "z": -0.171788})

    def test_canvas_trays_that_keep_their_metadata_but_hold_no_filament_are_empty(self):
        canvas = telemetry.read_snapshot(self.session, include_canvas=True)["canvas"]
        [unit] = canvas["units"]
        self.assertTrue(unit["connected"])
        self.assertEqual([tray["state"] for tray in unit["trays"]], ["Empty"] * 4)
        self.assertEqual((unit["trays"][0]["material"], unit["trays"][0]["color"]), ("PLA", "#FFFFFF"))
        self.assertEqual(canvas["active_tray"], -1)

    def test_an_external_spool_holder_with_nothing_set(self):
        self.assertEqual(device.external_filament(self.session), {
            "brand": "", "filament_name": "", "filament_code": "", "filament_type": "", "filament_color": "",
            "min_nozzle_temp": 0, "max_nozzle_temp": 0,
        })

    def test_capacity_arrives_grouped_under_internal(self):
        self.assertEqual(jobs.capacity(self.session), {"total": 511647744, "used": 18276352})

    def test_history_with_frames_that_have_not_been_rendered_into_a_video(self):
        rows = jobs.history(self.session)
        self.assertEqual([row["name"] for row in rows], ["sample-03.gcode", "sample-02.gcode", "sample-01.gcode"])
        self.assertEqual([(row["status"], row["video_status"]) for row in rows], [(2, 0), (1, 0), (1, 1)])
        recorded = rows[-1]["video"]
        # The printer stores a relative path, not an http URL, and the plugin passes it on as the vendor panel does.
        self.assertEqual(recorded, "picture/sample-01.gcode20240101000000")
        self.assertEqual(transfer.local_media_name(recorded, FIXTURE_ADDRESS), recorded)

    def test_file_list_pages_follow_the_printers_total(self):
        first = jobs.list_files(self.session, {"storage": "local", "offset": 0})
        self.assertEqual((first["total"], first["next_offset"], first["more"]), (24, 5, True))
        self.assertEqual(
            [entry["name"] for entry in first["entries"]],
            ["sample-04.gcode", "sample-05.gcode", "sample-01.gcode", "sample-06.gcode", "sample-07.gcode"],
        )
        self.assertTrue(all(entry["printable"] and not entry["folder"] for entry in first["entries"]))
        second = jobs.list_files(self.session, {"storage": "local", "offset": first["next_offset"]})
        self.assertEqual((second["next_offset"], second["more"]), (10, True))
        self.assertEqual(second["entries"][0]["layers"], 227)

    def test_file_detail_lists_the_sliced_tools(self):
        detail = jobs.inspect_file(self.session, "local", "sample-04.gcode")
        self.assertEqual((detail["size"], detail["layers"], detail["seconds"]), (919559, 30, 1268))
        self.assertEqual(
            [(tool["tool"], tool["name"], tool["color"]) for tool in detail["tools"]],
            [(0, "PLA", "#000000"), (1, "PLA", "#FFFFFF")],
        )

    def test_the_stream_address_the_printer_gives_is_accepted(self):
        url = self.session.request(lan.Method.CAMERA_URL)["url"]
        self.assertEqual(camera.stream_path(FIXTURE_ADDRESS, url), "/?action=stream")

    def test_the_printers_heartbeat_reply_on_the_reply_topic_is_ignored(self):
        self.printer.inject(FIXTURE["pushes"]["heartbeat_reply"])
        self.assertEqual(device.attributes(self.session)["model"], "Centauri Carbon 2")


class RealStreamFramingTests(unittest.TestCase):
    def test_a_stream_in_the_printers_own_framing_is_parsed(self):
        head = FIXTURE["camera"]["response_head"]
        frames = [b"\xff\xd8" + bytes([index]) * 40 + b"\xff\xd9" for index in range(4)]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                # The printer's own header block (HTTP/1.1, Connection: close, no length) and a Content-Length in
                # every part; a closing boundary ends this test stream, which the real one never does.
                self.wfile.write(("\r\n".join(head) + "\r\n\r\n").encode())
                for frame in frames:
                    self.wfile.write(
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame) + frame + b"\r\n",
                    )
                    self.wfile.flush()
                    time.sleep(0.02)
                self.wfile.write(b"--frame--\r\n")

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        cancel = Event()
        with patch.object(camera, "_PORT", server.server_port), patch.object(lan, "_PRIVATE_NETWORKS", support.LOOPBACK):
            connection = camera.open_camera("127.0.0.1", cancel, "/?action=stream")
            try:
                received = list(camera.iter_frames(connection, cancel))
            finally:
                cancel.set()
                connection.close()
        self.assertEqual(received, frames)


if __name__ == "__main__":
    unittest.main()
