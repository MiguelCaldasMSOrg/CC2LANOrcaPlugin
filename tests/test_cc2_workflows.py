import json
import unittest
from base64 import b64encode
from contextlib import closing, nullcontext
from hashlib import md5
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import support
from centauri_canvas import device, jobs, lan, page, slicer, telemetry, transfer


_FILE = "plate.gcode"
_FILE_INFO = {
    "filename": _FILE, "size": 4482, "create_time": 120, "layer": 20,
    "color_map": [{"t": 0, "name": "PLA", "color": "#EF9797"}, {"t": "3", "name": "PLA", "color": "#4860C4"}],
}
_CANVAS = {"canvas_list": [{
    "canvas_id": 0, "connected": 1,
    "tray_list": [{"tray_id": 0, "filament_type": "PLA", "status": 1},
                  {"tray_id": 2, "filament_type": "PLA", "status": 2},
                  {"tray_id": 3, "status": 0}],
}]}
_IDLE = {
    "machine_status": {"status": 1},
    "canvas_info": _CANVAS,
    "tool_head": {"homed_axes": "xy"},
    "external_device": {"camera": True},
    "extruder": {"target": 200, "temperature": 200},
    "fans": {"fan": {"speed": 127}},
}
_MAP = [{"t": 3, "canvas_id": 0, "tray_id": 2}, {"t": 0, "canvas_id": 0, "tray_id": 0}]


def _at_z(z, homed="xyz"):
    status = {**_IDLE, "tool_head": {"homed_axes": homed}}
    if z is not None:
        status["gcode_move"] = {"x": 0, "y": 0, "z": z}
    return status


def _jog(axis, distance):
    return device.make_control("jog", {"axes": axis, "distance": distance})


class _LaggingBed:
    """A printer that accepts every step and moves the bed at once, but reports the new Z only after settle()."""

    def __init__(self, z):
        self.z = self.reported = z
        self.moves = []

    def request(self, method, params=None, **_):
        if method == lan.Method.STATUS:
            return _at_z(self.reported)
        assert method == lan.Method.MOVE, method
        self.moves.append((params["axes"], params["distance"]))
        if params["axes"] == "z":
            self.z += params["distance"]
        return {}

    def settle(self):
        self.reported = self.z


class StoredPrintTests(unittest.TestCase):
    def setUp(self):
        dummy = Mock()
        dummy.request.return_value = _FILE_INFO
        self.details = jobs.inspect_file(dummy, "local", _FILE)

    def test_builds_sdk_print_command_with_exact_tool_and_canvas_ids(self):
        session = Mock()
        session.request.side_effect = [_FILE_INFO, _IDLE, {}]
        jobs.start_stored_print(session, self.details, {
            "canvas": True, "mapping": _MAP, "bed": "B", "level": True, "timelapse": True,
        })
        self.assertEqual(session.request.call_args_list, [
            call(lan.Method.FILE_DETAIL, {"storage_media": "local", "filename": _FILE}),
            call(lan.Method.STATUS),
            call(lan.Method.START, {"filename": _FILE, "storage_media": "local", "config": {
                "delay_video": True, "printer_check": True, "print_layout": "B", "bedlevel_force": False,
                "slot_map": [_MAP[1], _MAP[0]],
            }}),
        ])

    def test_rejects_empty_or_reused_trays_and_incomplete_tool_maps(self):
        cases = (
            _MAP[:1],
            [_MAP[0], _MAP[1] | {"tray_id": 2}],
            [_MAP[0], _MAP[1] | {"tray_id": 3}],
            [_MAP[0], _MAP[1] | {"t": 2}],
        )
        for mapping in cases:
            with self.subTest(mapping=mapping):
                session = Mock()
                session.request.side_effect = [_FILE_INFO, _IDLE]
                with self.assertRaises(lan.LanError):
                    jobs.start_stored_print(session, self.details, {"canvas": True, "mapping": mapping, "bed": "A"})
                self.assertEqual(session.request.call_count, 2)

    def test_refuses_to_print_after_file_changes_or_when_printer_is_busy(self):
        for responses, expected in (
            ([_FILE_INFO | {"size": 889}], "file changed"),
            ([_FILE_INFO, _IDLE | {"machine_status": {"status": 5}}], "not idle"),
        ):
            with self.subTest(expected=expected):
                session = Mock()
                session.request.side_effect = responses
                with self.assertRaisesRegex(lan.ReplyError, expected):
                    jobs.start_stored_print(session, self.details, {"canvas": True, "mapping": _MAP, "bed": "A"})
                self.assertEqual(session.request.call_count, len(responses))

    def test_refuses_multitool_file_with_external_spool(self):
        session = Mock()
        session.request.side_effect = [_FILE_INFO, _IDLE]
        with self.assertRaisesRegex(lan.ReplyError, "multiple tools"):
            jobs.start_stored_print(session, self.details, {"canvas": False, "bed": "A"})
        self.assertEqual(session.request.call_count, 2)

    def test_the_external_spool_start_waits_for_the_sensor_only_when_it_reports_no_filament(self):
        single = _FILE_INFO | {"color_map": [{"t": 0, "name": "PLA", "color": "#EF9797"}]}
        details = jobs.inspect_file(Mock(request=Mock(return_value=single)), "local", _FILE)
        session = Mock()
        session.request.side_effect = [single, _IDLE | {"extruder": {"filament_detected": 0}}]
        with self.assertRaisesRegex(lan.ReplyError, "no filament in the external spool"):
            jobs.start_stored_print(session, details, {"canvas": False, "bed": "A"})
        self.assertNotIn(lan.Method.START, [item.args[0] for item in session.request.call_args_list])
        session.request.side_effect = [single, _IDLE, {}]
        jobs.start_stored_print(session, details, {"canvas": False, "bed": "A"})
        self.assertEqual(session.request.call_args_list[-1].args[0], lan.Method.START)

    def test_a_finished_print_blocks_a_new_start_but_not_file_and_history_housekeeping(self):
        finished = _IDLE | {"machine_status": {"status": 2, "sub_status": 2077}}
        session = Mock()
        session.request.side_effect = [_FILE_INFO, finished]
        with self.assertRaisesRegex(lan.ReplyError, "just finished a print.*No print was started"):
            jobs.start_stored_print(session, self.details, {"canvas": True, "mapping": _MAP, "bed": "A"})

        session = Mock()
        session.request.side_effect = [_FILE_INFO, finished, {}]
        jobs.delete_file(session, self.details)
        self.assertEqual(
            session.request.call_args_list[-1], call(lan.Method.DELETE_FILE, {"storage_media": "local", "file_path": [_FILE]}),
        )

        rows = {"history_task_list": [{"task_id": "t1", "task_name": "a.gcode", "begin_time": 5, "task_status": 1}]}
        entry = jobs.history(Mock(request=Mock(return_value=rows)))[0]
        session = Mock()
        session.request.side_effect = [rows, finished, {}, rows]
        jobs.delete_history(session, entry)
        self.assertEqual(session.request.call_args_list[2], call(lan.Method.DELETE_HISTORY, {"list": ["t1"]}))

        busy = _IDLE | {"machine_status": {"status": 2, "sub_status": 2075}}
        session = Mock()
        session.request.side_effect = [_FILE_INFO, busy]
        with self.assertRaisesRegex(lan.ReplyError, "not idle"):
            jobs.delete_file(session, self.details)

    def test_the_start_dialog_warns_about_trays_with_incomplete_spool_information(self):
        options = {"canvas": True, "mapping": _MAP, "bed": "A", "level": True, "timelapse": False, "force_level": False}
        incomplete = telemetry.read_snapshot(Mock(request=Mock(return_value=_IDLE)))
        prompt = jobs.start_prompt(self.details, options, incomplete)
        self.assertIn("Warning: Canvas 0, tray 2 reports no name, color.", prompt)
        self.assertIn("Warning: Canvas 0, tray 0 reports no name, color.", prompt)

        single = _FILE_INFO | {"color_map": [{"t": 0, "name": "PLA", "color": "#EF9797"}]}
        details = jobs.inspect_file(Mock(request=Mock(return_value=single)), "local", _FILE)
        complete = telemetry.read_snapshot(Mock(request=Mock(return_value=support.IDLE_STATUS)))
        prompt = jobs.start_prompt(details, options | {"mapping": [{"t": 0, "canvas_id": 0, "tray_id": 0}]}, complete)
        self.assertNotIn("Warning", prompt)

    def test_usb_query_keeps_paths_inside_the_requested_folder(self):
        session = Mock()
        session.request.return_value = {"file_list": [
            {"filename": _FILE, "size": 24}, {"filename": "../wrong.gcode"},
        ], "total": 60}
        result = jobs.list_files(session, {"storage": "u-disk", "folder": "/models", "offset": 20})
        session.request.assert_called_once_with(lan.Method.FILES, {
            "storage_media": "u-disk", "dir": "/models/", "offset": 20, "limit": 20,
        })
        self.assertEqual([entry["path"] for entry in result["entries"]], ["/models/plate.gcode"])
        self.assertTrue(result["more"])

    def test_usb_requests_mirror_the_vendor_panel_shapes(self):
        session = Mock()
        session.request.return_value = {"file_list": [], "total": 0}
        jobs.list_files(session, {"storage": "u-disk", "folder": "/", "offset": 0})
        self.assertEqual(session.request.call_args.args[1]["dir"], "/")
        session.request.reset_mock()
        session.request.return_value = _FILE_INFO
        jobs.inspect_file(session, "u-disk", "/models/plate.gcode")
        session.request.assert_called_once_with(
            lan.Method.FILE_DETAIL, {"storage_media": "u-disk", "filename": "/models/plate.gcode"},
        )

    def test_a_printer_that_ignores_the_page_size_shows_every_file_and_stops_paging(self):
        session = Mock()
        session.request.return_value = {
            "file_list": [{"filename": f"part{index}.gcode", "size": 1} for index in range(54)], "total": 54,
        }
        result = jobs.list_files(session, {"storage": "local", "offset": 0})
        self.assertEqual(len(result["entries"]), 54)
        self.assertEqual((result["next_offset"], result["more"]), (54, False))

    def test_paging_steps_by_the_entries_actually_returned(self):
        session = Mock()
        session.request.return_value = {
            "file_list": [{"filename": f"part{index}.gcode", "size": 1} for index in range(10)], "total": 54,
        }
        first = jobs.list_files(session, {"storage": "local", "offset": 0})
        self.assertEqual((first["next_offset"], first["more"]), (10, True))
        session.request.return_value = {"file_list": [], "total": 54}
        empty = jobs.list_files(session, {"storage": "local", "offset": 10})
        self.assertEqual((empty["next_offset"], empty["more"]), (10, False))

    def test_a_short_page_without_a_total_is_the_last_page(self):
        session = Mock()
        session.request.return_value = {"file_list": [{"filename": _FILE, "size": 1}]}
        self.assertFalse(jobs.list_files(session, {"storage": "local", "offset": 0})["more"])

    def test_folders_are_listed_as_folders_and_never_as_printable_files(self):
        session = Mock()
        session.request.return_value = {"file_list": [
            {"filename": "models", "type": "folder"}, {"filename": _FILE, "type": "file", "size": 5},
        ], "total": 2}
        entries = jobs.list_files(session, {"storage": "u-disk", "folder": "/", "offset": 0})["entries"]
        self.assertEqual([(entry["path"], entry["folder"], entry["printable"]) for entry in entries], [
            ("/models", True, False), ("/plate.gcode", False, True),
        ])

    def test_printer_file_names_with_hidden_characters_are_not_accepted(self):
        session = Mock()
        session.request.return_value = {"file_list": [
            {"filename": "plate\u202egcode.exe.gcode"}, {"filename": "bad\ud800.gcode"}, {"filename": _FILE},
        ], "total": 3}
        entries = jobs.list_files(session, {"storage": "local", "offset": 0})["entries"]
        self.assertEqual([entry["path"] for entry in entries], [_FILE])

    def test_the_printer_without_leveling_data_gets_one_start_request_and_a_clear_reason(self):
        session = Mock()
        session.request.side_effect = [_FILE_INFO, _IDLE, lan.rejection(1026)]
        with self.assertRaises(lan.BedLevelingMissing) as raised:
            jobs.start_stored_print(session, self.details, {"canvas": True, "mapping": _MAP, "bed": "A"})
        self.assertEqual(raised.exception.code, 1026)
        self.assertIn("forced bed leveling", str(raised.exception))
        self.assertEqual(session.request.call_count, 3)

    def test_forced_leveling_is_sent_only_when_asked_for(self):
        for canvas, expected_config in (
            (True, {"bedlevel_force": True, "slot_map": [_MAP[1], _MAP[0]]}),
            (False, {"bedlevel_force": True}),
        ):
            with self.subTest(canvas=canvas):
                session = Mock()
                info = _FILE_INFO if canvas else _FILE_INFO | {"color_map": [{"t": 0, "name": "PLA", "color": "#EF9797"}]}
                details = jobs.inspect_file(Mock(**{"request.return_value": info}), "local", _FILE)
                session.request.side_effect = [info, _IDLE, {}]
                jobs.start_stored_print(session, details, {
                    "canvas": canvas, "mapping": _MAP, "bed": "A", "force_level": True,
                })
                config = session.request.call_args.args[1]["config"]
                for key, value in expected_config.items():
                    self.assertEqual(config[key], value)
        session = Mock()
        session.request.side_effect = [_FILE_INFO, _IDLE, {}]
        jobs.start_stored_print(session, self.details, {"canvas": True, "mapping": _MAP, "bed": "A"})
        self.assertIs(session.request.call_args.args[1]["config"]["bedlevel_force"], False)

    def test_file_deletion_requires_the_same_file_and_idle_printer(self):
        session = Mock()
        session.request.side_effect = [_FILE_INFO, _IDLE, {}]
        jobs.delete_file(session, self.details)
        session.request.assert_called_with(lan.Method.DELETE_FILE, {
            "storage_media": "local", "file_path": [_FILE],
        })


class UploadScanTests(unittest.TestCase):
    """How the file list is read around an upload, and what counts as a new or changed sliced file."""

    @staticmethod
    def entry(name, size=100, created=1, **more):
        return {"filename": name, "size": size, "create_time": created, "layer": 1, **more}

    @staticmethod
    def printer(files):
        return support.FakeSession({lan.Method.FILES: lambda params: {
            "file_list": files[params["offset"]:params["offset"] + params["limit"]], "total": len(files),
        }})

    def test_every_page_is_read_up_to_the_page_limit(self):
        session = self.printer([self.entry(f"f{number}.gcode") for number in range(45)])
        self.assertEqual(len(jobs.scan_files(session, "local")), 45)
        self.assertEqual([call.params["offset"] for call in session.calls], [0, 20, 40])
        many = self.printer([self.entry(f"f{number}.gcode") for number in range(500)])
        self.assertEqual(len(jobs.scan_files(many, "local")), jobs.UPLOAD_SCAN_PAGES * jobs.PAGE_SIZE)
        self.assertEqual(len(many.calls), jobs.UPLOAD_SCAN_PAGES)

    def test_only_sliced_files_that_differ_from_the_earlier_marks_are_new_or_changed(self):
        before = jobs.file_marks(jobs.scan_files(self.printer([
            self.entry("a.gcode"), self.entry("b.gcode.3mf", 5, 2), self.entry("c.txt"),
        ]), "local"))
        self.assertEqual(set(before), {"a.gcode", "b.gcode.3mf"})
        entries = jobs.scan_files(self.printer([
            self.entry("a.gcode"),
            self.entry("b.gcode.3mf", 6, 2),
            self.entry("d.gcode", 7, 3),
            self.entry("e.gcode", 7, 3, type="folder"),
            self.entry("f.txt"),
            self.entry("d.gcode", 7, 3),
        ]), "local")
        self.assertEqual([item["path"] for item in jobs.new_or_changed(before, entries)], ["b.gcode.3mf", "d.gcode"])
        unchanged = [item for item in entries if item["path"] == "a.gcode"]
        self.assertEqual(jobs.new_or_changed(before, unchanged), [])
        recreated = jobs.scan_files(self.printer([self.entry("a.gcode", 100, 9)]), "local")
        self.assertEqual([item["path"] for item in jobs.new_or_changed(before, recreated)], ["a.gcode"])


class DeviceControlTests(unittest.TestCase):
    def test_external_spool_is_read_from_the_vendor_mono_filament_info_object(self):
        session = Mock()
        session.request.return_value = {"error_code": 0, "mono_filament_info": {
            "brand": "ELEGOO", "filament_type": "PLA", "filament_name": "PLA Basic", "filament_code": "0x0009",
            "filament_color": "#EF9797", "filament_min_temp": 190, "filament_max_temp": 230,
        }}
        self.assertEqual(device.external_filament(session), {
            "brand": "ELEGOO", "filament_name": "PLA Basic", "filament_code": "0x0009", "filament_type": "PLA",
            "filament_color": "#EF9797", "min_nozzle_temp": 190, "max_nozzle_temp": 230,
        })
        session.request.assert_called_once_with(lan.Method.EXTERNAL_FILAMENT)

    def test_external_spool_still_accepts_top_level_fields_and_cleans_text(self):
        session = Mock()
        session.request.return_value = {
            "error_code": 0, "brand": "EL\ud800EGOO\u202e", "filament_type": "PLA", "min_nozzle_temp": 190,
            "max_nozzle_temp": 230,
        }
        info = device.external_filament(session)
        self.assertEqual((info["brand"], info["min_nozzle_temp"]), ("ELEGOO", 190))

    def test_printer_info_text_is_cleaned(self):
        session = Mock()
        session.request.return_value = {
            "hostname": "Bench\u202e\ud800", "machine_model": "Centauri Carbon 2",
            "software_version": {"ota_version": "01.\x0003"},
        }
        self.assertEqual(device.attributes(session), {"name": "Bench", "model": "Centauri Carbon 2", "firmware": "01.03"})

    def test_the_light_and_every_jog_step_are_sent_without_a_dialog_prompt(self):
        for on in (True, False):
            with self.subTest(light=on):
                self.assertEqual(
                    device.make_control("set-light", {"on": on}),
                    device.Control(lan.Method.LIGHT, {"power": int(on)}, ""),
                )
        for axis in ("x", "y", "z"):
            for distance in (-5, -1, 1, 5):
                with self.subTest(axis=axis, distance=distance):
                    self.assertEqual(
                        device.make_control("jog", {"axes": axis, "distance": distance}),
                        device.Control(lan.Method.MOVE, {"axes": axis, "distance": distance}, ""),
                    )

    def test_jog_and_light_refuse_anything_outside_the_fixed_choices(self):
        for distance in (0, 2, -2, 10, 5.0, True, "5", None):
            with self.subTest(distance=distance), self.assertRaisesRegex(lan.LanError, "1mm or 5mm step"):
                device.make_control("jog", {"axes": "z", "distance": distance})
        for axis in ("e", "xy", "Z", "", None):
            with self.subTest(axis=axis), self.assertRaisesRegex(lan.LanError, "1mm or 5mm step"):
                device.make_control("jog", {"axes": axis, "distance": 1})
        for on in (1, "true", None):
            with self.subTest(on=on), self.assertRaisesRegex(lan.LanError, "light on or off"):
                device.make_control("set-light", {"on": on})

    def test_a_five_millimetre_z_step_is_sent_to_a_homed_axis(self):
        for distance in (5, -5):
            with self.subTest(distance=distance):
                session = Mock()
                session.request.side_effect = [_at_z(20.0), {}]
                device.execute_control(session, _jog("z", distance))
                self.assertEqual(session.request.call_args_list, [
                    call(lan.Method.STATUS), call(lan.Method.MOVE, {"axes": "z", "distance": distance}),
                ])

    def test_a_negative_z_step_is_sent_only_if_it_leaves_z_at_or_above_the_floor(self):
        self.assertEqual(device.Z_FLOOR_MM, 5)
        for axis, z, step, sent in (
            ("z", 10.33, -5, True), ("z", 10, -5, True), ("z", 9.99, -5, False), ("z", 6, -1, True),
            ("z", 5.5, -1, False), ("z", 5, -1, False), ("z", 2, -1, False), ("z", 2, 1, True), ("z", 2, 5, True),
            ("z", 12.5, 1, True), ("x", 2, -5, True), ("y", 2, -1, True),
        ):
            with self.subTest(axis=axis, z=z, step=step):
                session = Mock()
                session.request.side_effect = [_at_z(z), {}]
                if sent:
                    device.execute_control(session, _jog(axis, step))
                    self.assertEqual(session.request.call_args_list[-1], call(
                        lan.Method.MOVE, {"axes": axis, "distance": step},
                    ))
                else:
                    with self.assertRaisesRegex(lan.ReplyError, "5mm floor. No command was sent."):
                        device.execute_control(session, _jog(axis, step))
                    session.request.assert_called_once_with(lan.Method.STATUS)

    def test_the_refusal_names_the_current_z_and_the_floor(self):
        session = Mock()
        session.request.return_value = _at_z(9.99)
        with self.assertRaises(lan.ReplyError) as refused:
            device.execute_control(session, _jog("z", -5))
        self.assertEqual(
            str(refused.exception),
            "Z is 9.99mm, so a -5mm step would take it below the 5mm floor. No command was sent.",
        )

    def test_a_negative_z_step_needs_a_reported_z_but_other_steps_do_not(self):
        for axis, step, sent in (("z", -1, False), ("z", -5, False), ("z", 1, True), ("z", 5, True), ("x", -5, True)):
            with self.subTest(axis=axis, step=step):
                session = Mock()
                session.request.side_effect = [_at_z(None), {}]
                if sent:
                    device.execute_control(session, _jog(axis, step))
                    self.assertEqual(session.request.call_args_list[-1].args[0], lan.Method.MOVE)
                else:
                    with self.assertRaisesRegex(lan.ReplyError, "^The printer did not report Z. No command was sent.$"):
                        device.execute_control(session, _jog(axis, step))
                    session.request.assert_called_once_with(lan.Method.STATUS)

    def test_quick_steps_cannot_pass_the_floor_while_the_reported_z_lags(self):
        bed, floor, refusals = _LaggingBed(17.33), device.ZFloor(), []
        for _ in range(8):
            try:
                device.execute_control(bed, _jog("z", -5), "", floor)
            except lan.ReplyError as error:
                refusals.append(str(error))
        self.assertEqual(bed.moves, [("z", -5), ("z", -5)])
        self.assertAlmostEqual(bed.z, 7.33)
        self.assertEqual(refusals, [
            "Z is 17.33mm and should reach 7.33mm once the moves already sent finish, "
            "so a -5mm step would take it below the 5mm floor. No command was sent.",
        ] * 6)

    def test_the_guard_lets_go_once_the_reported_z_has_caught_up(self):
        bed, floor = _LaggingBed(12.0), device.ZFloor()
        device.execute_control(bed, _jog("z", -5), "", floor)
        with self.assertRaisesRegex(lan.ReplyError, "should reach 7.00mm"):
            device.execute_control(bed, _jog("z", -5), "", floor)
        bed.settle()
        device.execute_control(bed, _jog("z", -1), "", floor)
        self.assertEqual(bed.moves, [("z", -5), ("z", -1)])

    def test_a_bed_that_arrives_close_to_where_the_steps_led_is_not_described_as_still_moving(self):
        bed, floor = _LaggingBed(12.0), device.ZFloor()
        device.execute_control(bed, _jog("z", -5), "", floor)
        bed.reported = 7.3
        with self.assertRaises(lan.ReplyError) as refused:
            device.execute_control(bed, _jog("z", -5), "", floor)
        self.assertEqual(
            str(refused.exception),
            "Z is 7.30mm, so a -5mm step would take it below the 5mm floor. No command was sent.",
        )

    def test_the_guard_forgets_steps_that_never_show_in_the_reported_z(self):
        clock = [1000.0]
        bed, floor = _LaggingBed(12.0), device.ZFloor()
        with patch.object(device, "monotonic", lambda: clock[0]):
            device.execute_control(bed, _jog("z", -5), "", floor)
            with self.assertRaisesRegex(lan.ReplyError, "5mm floor"):
                device.execute_control(bed, _jog("z", -5), "", floor)
            clock[0] += 29
            with self.assertRaisesRegex(lan.ReplyError, "5mm floor"):
                device.execute_control(bed, _jog("z", -5), "", floor)
            clock[0] += 2
            device.execute_control(bed, _jog("z", -5), "", floor)
        self.assertEqual(bed.moves, [("z", -5), ("z", -5)])

    def test_only_a_step_the_printer_refused_is_forgotten(self):
        floor = device.ZFloor()
        session = Mock()
        session.request.side_effect = [_at_z(12.0), lan.rejection(1027)]
        with self.assertRaises(lan.PrinterRejected):
            device.execute_control(session, _jog("z", -5), "", floor)
        session.request.side_effect = [_at_z(12.0), lan.ReplyTimeout()]
        with self.assertRaisesRegex(lan.ReplyError, "did not acknowledge"):
            device.execute_control(session, _jog("z", -5), "", floor)
        session.request.side_effect = [_at_z(12.0), {}]
        with self.assertRaisesRegex(lan.ReplyError, "should reach 7.00mm"):
            device.execute_control(session, _jog("z", -5), "", floor)

    def test_bounded_heaters_and_fans_use_the_vendor_lan_shape(self):
        session = Mock()
        session.request.side_effect = [_IDLE, {}, _IDLE, {}]
        device.execute_control(session, device.make_control("set-temperature", {"sensor": "extruder", "value": 215}))
        device.execute_control(session, device.make_control("set-fan", {"fan": "fan", "value": 50}))
        self.assertEqual(session.request.call_args_list, [
            call(lan.Method.STATUS), call(lan.Method.TEMPERATURE, {"extruder": 215}),
            call(lan.Method.STATUS), call(lan.Method.FANS, {"fan": 128}),
        ])
        for bad in (215.2, 301, True):
            with self.subTest(bad=bad), self.assertRaises(lan.LanError):
                device.make_control("set-temperature", {"sensor": "extruder", "value": bad})

    def test_jog_refuses_unhomed_axis(self):
        session = Mock()
        session.request.return_value = _IDLE
        command = device.make_control("jog", {"axes": "z", "distance": -1})
        with self.assertRaisesRegex(lan.ReplyError, "Home the selected axis"):
            device.execute_control(session, command)
        session.request.assert_called_once_with(lan.Method.STATUS)

    def test_canvas_material_edits_use_elegoo_lan_write_keys(self):
        session = Mock()
        session.request.side_effect = [_IDLE, {}]
        command = device.make_control("canvas-material", {
            "canvas": 0, "tray": 2, "brand": "Elegoo", "name": "PLA Basic", "color": "#ef9797",
        })
        device.execute_control(session, command)
        session.request.assert_called_with(lan.Method.SET_CANVAS_FILAMENT, {
            "canvas_id": 0, "tray_id": 2, "brand": "Elegoo", "filament_name": "PLA Basic",
            "filament_type": "PLA", "filament_code": "0x0009", "filament_color": "#EF9797",
            "filament_min_temp": 190, "filament_max_temp": 230,
        })
        self.assertIn("Set Canvas 0, tray 2 to Elegoo PLA Basic (PLA, 190-230", command.prompt)
        self.assertIn("#EF9797", command.prompt)

    def test_material_type_code_and_range_come_from_the_vendor_table_whatever_the_page_sends(self):
        forged = {
            "brand": "Elegoo", "name": "PAHT-CF", "color": "#000000", "material": "PLA", "code": "0x0009",
            "minimum": 150, "maximum": 160,
        }
        params = device.make_control("external-material", forged).params
        self.assertEqual(
            (params["filament_type"], params["filament_code"], params["filament_min_temp"], params["filament_max_temp"]),
            ("PA", "0x0402", 280, 320),
        )

    def test_unknown_filaments_and_unsafe_text_are_refused_before_anything_is_sent(self):
        base = {"brand": "Elegoo", "name": "PLA Basic", "color": "#ffffff"}
        for change in ({"name": "NOT-A-REAL-CODE"}, {"name": ""}, {"name": None}, {"color": "red"},
                       {"brand": "x; reboot"}, {"brand": "$(id)"}, {"brand": "a" * 33}, {"brand": "bad\u202ename"}):
            with self.subTest(change=change), self.assertRaises(lan.LanError):
                device.make_control("external-material", base | change)
        for name in ("Büro CC2-1", "eSUN+ lab_2.0"):
            self.assertEqual(device.make_control("rename", {"name": name}).params, {"hostname": name})
        for name in ("lab; shutdown", "`id`", "a|b", "q'uote", "back\\slash", ""):
            with self.subTest(name=name), self.assertRaises(lan.LanError):
                device.make_control("rename", {"name": name})

    def test_speed_prompt_says_what_the_printer_may_do_with_the_setting(self):
        prompt = device.make_control("set-speed", {"mode": 3}).prompt
        self.assertIn("speed mode 3 (Ludicrous)", prompt)
        self.assertIn("return to Balanced", prompt)

    def test_home_prompt_warns_that_the_printer_may_heat_the_nozzle_and_run_its_fans(self):
        for axes, label in (("xyz", "XYZ"), ("x", "X"), ("y", "Y"), ("z", "Z")):
            with self.subTest(axes=axes):
                control = device.make_control("home", {"axes": axes})
                self.assertEqual(
                    control.prompt,
                    f"Home {label}? The printer may heat the nozzle and run its fans while homing. "
                    "Make sure the printer is clear.",
                )
                self.assertEqual((control.method, control.params), (lan.Method.HOME, {"homed_axes": axes}))
        for bad in ("", "xy", "XYZ", None, 1):
            with self.subTest(bad=bad), self.assertRaises(lan.LanError):
                device.make_control("home", {"axes": bad})


class TransferTests(unittest.TestCase):
    def test_stages_and_sends_a_certified_multi_chunk_lan_upload(self):
        data = b"G90\n" * (256 * 1024 + 8)
        sent = []

        class FakePrinter(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_PUT(handler):
                chunk = handler.rfile.read(int(handler.headers["Content-Length"]))
                sent.append((handler.path, handler.headers, chunk))
                reply = json.dumps({"error_code": 0}).encode()
                handler.send_response(200)
                handler.send_header("Content-Length", str(len(reply)))
                handler.end_headers()
                handler.wfile.write(reply)

            def log_message(self, format, *args):
                pass

        stage = transfer.UploadStage(BytesIO(), _FILE, len(data))
        with closing(stage):
            for offset in range(0, len(data), transfer.UPLOAD_INPUT_CHUNK):
                chunk = data[offset:offset + transfer.UPLOAD_INPUT_CHUNK]
                stage.append(offset, b64encode(chunk).decode())
            with HTTPServer(("127.0.0.1", 0), FakePrinter) as fake:
                fake.timeout = 3
                thread = Thread(target=fake.handle_request, daemon=True)
                thread.start()
                try:
                    with closing(HTTPConnection("127.0.0.1", fake.server_port, timeout=3)) as connection:
                        progress = []
                        transfer.upload(connection, "fake-lan-code", stage, progress.append)
                finally:
                    thread.join(timeout=4)
        self.assertEqual(len(sent), 2)
        self.assertEqual(b"".join(chunk for _, _, chunk in sent), data)
        self.assertEqual(progress, [1024 * 1024, len(data)])
        self.assertEqual(sent[0][1]["Content-Range"], f"bytes 0-1048575/{len(data)}")
        self.assertEqual(sent[1][1]["Content-Range"], f"bytes 1048576-{len(data) - 1}/{len(data)}")
        for path, headers, _ in sent:
            self.assertEqual(path, "/upload")
            self.assertEqual(headers["X-Token"], "fake-lan-code")
            self.assertEqual(headers["X-File-Name"], _FILE)
            self.assertEqual(headers["X-File-MD5"], md5(data, usedforsecurity=False).hexdigest())

    def test_invalid_upload_chunk_cannot_advance_hash_or_offset(self):
        with closing(transfer.UploadStage(BytesIO(), _FILE, 3)) as stage:
            with self.assertRaises(lan.LanError):
                stage.append(1, "YWJj")
            with self.assertRaises(lan.LanError):
                stage.append(0, "!!!!")
            self.assertEqual(stage.received, 0)
            self.assertEqual(stage.append(0, "YWJj"), 3)

    def test_media_references_cannot_target_wan_other_lan_hosts_or_traversal(self):
        for reference in (
            "https://example.test/clip.mp4",
            "http://192.168.1.51/clip.mp4",
            "http://user@192.168.1.50/clip.mp4",
            "http://192.168.1.50:8080/clip.mp4",
            "http://192.168.1.50/download?file_name=../../clip.mp4",
            "//example.test/clip.mp4",
        ):
            with self.subTest(reference=reference), self.assertRaises(lan.LanError):
                transfer.local_media_name(reference, "192.168.1.50")
        self.assertEqual(
            transfer.local_media_name("http://192.168.1.50/download?file_name=timelapse%2Fclip.mp4", "192.168.1.50"),
            "timelapse/clip.mp4",
        )

    def test_download_uses_lan_auth_and_does_not_follow_redirects(self):
        connection = Mock()
        connection.getresponse.return_value = nullcontext(SimpleNamespace(status=302))
        with self.assertRaisesRegex(lan.LanError, "HTTP 302"):
            list(transfer.download_chunks(connection, "fake-code", transfer.file_download_path("local", "abc.mp4"),
                                          Event()))
        connection.request.assert_called_once()
        method, url = connection.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertEqual(urlsplit(url).path, "/download")
        self.assertEqual(parse_qs(urlsplit(url).query), {"file_name": ["abc.mp4"], "X-Token": ["fake-code"]})


class CanvasPresetTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(support.reset_host)

    def test_hidden_presets_are_not_offered_because_the_host_would_refuse_them(self):
        presets = support.host.presets
        presets.names, presets.visible = ["A PLA", "Hidden PLA", "B PLA"], {"A PLA", "B PLA"}
        offered = slicer.matching_presets(support.host, {"material": "PLA", "name": ""})["presets"]
        self.assertEqual(offered, ["A PLA", "B PLA"])
        for name in offered:
            support.host.preset.filament.begin_update(1, name)
        with self.assertRaises(ValueError):
            support.host.preset.filament.begin_update(1, "Hidden PLA")

    def test_a_missing_slot_or_a_refused_preset_is_a_clear_error_not_a_crash(self):
        for slot, name in ((5, "PLA Basic @CC2"), (1, "Not a preset")):
            with self.subTest(slot=slot), self.assertRaisesRegex(lan.LanError, "did not assign"):
                slicer.assign_filament_preset(support.host, slot, name)

    def test_only_compatible_exact_material_presets_are_offered(self):
        bundle = Mock()
        bundle.current_filament_preset_names.return_value = ["Generic PLA @CC2"]
        presets = {
            "PLA Basic @CC2": Mock(is_compatible=True, config_value=Mock(return_value="PLA")),
            "PLA-CF @CC2": Mock(is_compatible=True, config_value=Mock(return_value="PLA-CF")),
            "Printer B PLA": Mock(is_compatible=False, config_value=Mock(return_value="PLA")),
        }
        bundle.filaments.preset_names.return_value = list(presets)
        bundle.filaments.find_preset.side_effect = presets.get
        host = SimpleNamespace(preset_bundle=lambda: bundle)
        self.assertEqual(slicer.matching_presets(host, {"material": "PLA", "name": "PLA Basic"}), {
            "slots": ["Generic PLA @CC2"], "presets": ["PLA Basic @CC2"],
        })

    def test_assignment_uses_normal_slot_transaction_without_editing_shared_colors(self):
        editor = Mock()
        host = SimpleNamespace(preset=SimpleNamespace(filament=editor))
        slicer.assign_filament_preset(host, 2, "PLA Basic @CC2")
        editor.begin_update.assert_called_once_with(2, "PLA Basic @CC2")
        editor.begin_update.return_value.commit.assert_called_once_with()
        editor.begin_update.return_value.set.assert_not_called()


class PageWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(support.reset_host)

    def test_browser_upload_does_not_queue_start_until_separate_confirmed_selection(self):
        tab = page.ConnectionPage()
        self.addCleanup(support.stop_tabs, tab)
        session = support.FakeSession({lan.Method.STATUS: _IDLE})
        tab._cancel, tab._session, tab._access_code = Event(), session, "fake-access"
        tab._state.update(address="192.168.1.50", phase="connected")
        connection = Mock()
        data = b"G90\n"
        support.host.dialogs.answers = ["yes"]
        with patch.object(transfer, "open_transfer", return_value=connection), patch.object(transfer, "upload") as send:
            support.deliver(tab, {"action": "upload-begin", "name": _FILE, "size": len(data)})
            support.wait_until(lambda: tab._state["upload"], message="the upload to be staged")
            stage = tab._state["upload"]
            support.deliver(tab, {"action": "upload-chunk", "id": stage["id"], "offset": 0, "data": b64encode(data).decode()})
            support.deliver(tab, {"action": "upload-end", "id": stage["id"]})
            support.settle(tab)
        self.assertEqual(session.methods(), [lan.Method.STATUS])
        self.assertEqual(send.call_args.args[1], "fake-access")
        self.assertRegex(tab.last_state["uploaded"], r"^plate-[a-f0-9]{16}\.gcode$")
        connection.close.assert_called()
        self.assertEqual([dialog.thread for dialog in support.host.dialogs.calls], ["cc2-commands"])
        self.assertIn("Upload plate.gcode (4 bytes) to the printer's internal storage", support.host.dialogs.calls[0].text)
        support.host.dialogs.calls.clear()

        probe = Mock()
        probe.request.return_value = _FILE_INFO
        selected = jobs.inspect_file(probe, "local", _FILE)
        tab._state.update(action_pending=False, file_detail=selected)
        support.host.dialogs.answers = ["no"]
        support.deliver(tab, {"action": "operation", "operation": "start-print", "file": _FILE, "bed": "A", "canvas": False})
        support.settle(tab)
        self.assertNotIn(lan.Method.START, session.methods())
        self.assertEqual(tab.last_state["notice"], "No command was sent.")

    def test_uploads_are_allowed_after_a_print_finishes_but_not_during_one(self):
        for sub_status, expected in ((2077, True), (2075, False)):
            with self.subTest(sub_status=sub_status):
                tab = page.ConnectionPage()
                try:
                    session = support.FakeSession(
                        {lan.Method.STATUS: _IDLE | {"machine_status": {"status": 2, "sub_status": sub_status}}},
                    )
                    tab._cancel, tab._session, tab._access_code = Event(), session, "fake-access"
                    tab._state.update(address="192.168.1.50", phase="connected")
                    data = b"G90\n"
                    support.host.dialogs.answers = ["yes"]
                    with patch.object(transfer, "open_transfer", return_value=Mock()), patch.object(transfer, "upload") as send:
                        support.deliver(tab, {"action": "upload-begin", "name": _FILE, "size": len(data)})
                        support.wait_until(lambda: tab._state["upload"], message="the upload to be staged")
                        stage = tab._state["upload"]
                        support.deliver(tab, {"action": "upload-chunk", "id": stage["id"], "offset": 0, "data": b64encode(data).decode()})
                        support.deliver(tab, {"action": "upload-end", "id": stage["id"]})
                        support.settle(tab)
                    self.assertEqual(send.called, expected)
                    if not expected:
                        self.assertIn("not idle", tab.last_state["notice"])
                finally:
                    support.stop_tabs(tab)


if __name__ == "__main__":
    unittest.main()
