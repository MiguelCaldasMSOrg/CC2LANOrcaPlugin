import errno
import socket
import time
import unittest
from base64 import b64encode
from contextlib import ExitStack, closing
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Event, Thread
from unittest.mock import patch

import support
from cc2_lan_orca_plugin import lan, net, text, transfer
from cc2_lan_orca_plugin.errors import Disconnected
from cc2_lan_orca_plugin.net import IoGuard

_ADDRESS = "127.0.0.1"


class _PendingSocket:
    """A socket whose connection never completes."""

    def __init__(self):
        self.closed = False

    def setblocking(self, flag):
        pass

    def connect_ex(self, address):
        return errno.EINPROGRESS

    def getsockopt(self, *args):
        return 0

    def close(self):
        self.closed = True


class ConnectTests(unittest.TestCase):
    @staticmethod
    def _never_ready(_read, _write, _error, timeout):
        time.sleep(timeout)
        return [], [], []

    def test_connect_stops_promptly_when_cancelled(self):
        fake, cancel = _PendingSocket(), Event()
        Thread(target=lambda: (time.sleep(0.2), cancel.set()), daemon=True).start()
        started = time.monotonic()
        with patch.object(net.select, "select", self._never_ready), self.assertRaises(Disconnected):
            net.connect_socket(_ADDRESS, 1, IoGuard(cancel), seconds=10, factory=lambda: fake)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(fake.closed)

    def test_connect_gives_up_at_its_deadline(self):
        fake = _PendingSocket()
        started = time.monotonic()
        with patch.object(net.select, "select", self._never_ready), self.assertRaises(net.ConnectTimeout) as raised:
            net.connect_socket(_ADDRESS, 1, IoGuard(Event()), seconds=0.3, factory=lambda: fake)
        self.assertEqual(raised.exception.port, 1)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertTrue(fake.closed)

    def test_connect_reports_a_refused_connection(self):
        with socket_listener_port_closed() as port, self.assertRaises(OSError):
            net.connect_socket(_ADDRESS, port, IoGuard(Event()), seconds=3)


def socket_listener_port_closed():
    import socket
    from contextlib import contextmanager

    @contextmanager
    def free_port():
        with socket.socket() as probe:
            probe.bind((_ADDRESS, 0))
            port = probe.getsockname()[1]
        yield port

    return free_port()


class GracefulCloseTests(unittest.TestCase):
    def test_a_close_with_unread_data_ends_the_stream_instead_of_resetting_it(self):
        near, far = socket.socketpair()
        self.addCleanup(far.close)
        far.sendall(b"a reply that the near side never reads")
        near.sendall(b"goodbye")
        net.shutdown_and_drain(near)
        near.close()
        far.settimeout(2)
        received = b""
        while chunk := far.recv(100):  # a reset would raise here and could drop "goodbye"
            received += chunk
        self.assertEqual(received, b"goodbye")

    def test_the_wait_for_a_peer_that_never_closes_is_bounded(self):
        near, far = socket.socketpair()
        self.addCleanup(near.close)
        self.addCleanup(far.close)
        started = time.monotonic()
        net.shutdown_and_drain(near, 0.2)
        self.assertGreaterEqual(time.monotonic() - started, 0.15)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_a_socket_that_is_already_closed_is_not_an_error(self):
        near, far = socket.socketpair()
        far.close()
        near.close()
        net.shutdown_and_drain(near)


class HttpGuardTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.addCleanup(support.reset_host)
        self.printer = stack.enter_context(support.FakePrinter())
        stack.enter_context(support.printer_endpoints(self.printer))

    def _read_serial(self, guard, outcome):
        try:
            with closing(lan.open_system_info(_ADDRESS, self.printer.code, guard)) as connection:
                outcome.append(lan.read_serial(connection))
        except BaseException as error:
            outcome.append(error)

    def test_a_slow_drip_response_hits_the_absolute_deadline(self):
        self.printer.info_mode = "drip"
        outcome = []
        started = time.monotonic()
        self._read_serial(IoGuard(Event(), seconds=1.0, idle=0.5), outcome)
        self.assertIsInstance(outcome[0], TimeoutError)
        self.assertLess(time.monotonic() - started, 3.0)

    def test_cancel_interrupts_a_response_that_never_arrives(self):
        self.printer.info_mode = "silent"
        self._assert_cancel_is_prompt()

    def test_cancel_interrupts_a_drip_that_would_otherwise_run_for_minutes(self):
        self.printer.info_mode = "drip"
        self._assert_cancel_is_prompt()

    def _assert_cancel_is_prompt(self):
        cancel, outcome = Event(), []
        thread = Thread(target=self._read_serial, args=(lan.info_guard(cancel), outcome), daemon=True)
        thread.start()
        support.wait_until(lambda: self.printer.http_requests, message="the request to arrive")
        time.sleep(0.1)
        started = time.monotonic()
        cancel.set()
        thread.join(1.5)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIsInstance(outcome[0], (Disconnected, OSError, HTTPException))

    def test_an_unreachable_service_fails_without_hanging(self):
        self.printer.close()
        outcome = []
        started = time.monotonic()
        self._read_serial(lan.info_guard(Event()), outcome)
        self.assertIsInstance(outcome[0], OSError)
        self.assertLess(time.monotonic() - started, 4.0)


class TransferGuardTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.printer = stack.enter_context(support.FakePrinter())
        stack.enter_context(support.printer_endpoints(self.printer))

    def _stage(self):
        data = b"G90\n" * 100
        stage = transfer.UploadStage(BytesIO(), "plate.gcode", len(data))
        stage.append(0, b64encode(data).decode())
        return stage

    def _run_upload(self, stage, outcome):
        connection = transfer.open_transfer(_ADDRESS, stage.cancel)
        try:
            transfer.upload(connection, self.printer.code, stage, lambda _offset: None)
            outcome.append("done")
        except BaseException as error:
            outcome.append(error)
        finally:
            connection.close()

    def test_cancel_interrupts_an_upload_waiting_for_the_printer(self):
        self.printer.upload_mode = "stall"
        stage, outcome = self._stage(), []
        thread = Thread(target=self._run_upload, args=(stage, outcome), daemon=True)
        thread.start()
        support.wait_until(lambda: self.printer.upload_chunks, message="the chunk to arrive")
        started = time.monotonic()
        stage.cancel.set()
        thread.join(1.5)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIsInstance(outcome[0], Disconnected)

    def test_an_upload_chunk_has_an_absolute_deadline(self):
        self.printer.upload_mode = "stall"
        stage, outcome = self._stage(), []
        with patch.object(transfer, "_CHUNK_SECONDS", 0.5):
            started = time.monotonic()
            self._run_upload(stage, outcome)
        self.assertIsInstance(outcome[0], TimeoutError)
        self.assertLess(time.monotonic() - started, 3.0)

    def test_a_download_that_trickles_in_is_cut_off_by_the_minimum_rate(self):
        self.printer.download_mode = "drip"
        cancel = Event()
        with patch.object(transfer, "_RATE_WINDOW_SECONDS", 0.5), patch.object(transfer, "_MIN_RATE", 100_000):
            with closing(transfer.open_transfer(_ADDRESS, cancel)) as connection:
                started = time.monotonic()
                with self.assertRaisesRegex(lan.LanError, "too slowly"):
                    list(transfer.download_chunks(
                        connection, self.printer.code, transfer.file_download_path("local", "x.gcode"), cancel,
                    ))
        self.assertLess(time.monotonic() - started, 3.0)

    def test_cancel_stops_a_download_in_progress(self):
        self.printer.download_mode = "drip"
        cancel, outcome = Event(), []

        def attempt():
            with closing(transfer.open_transfer(_ADDRESS, cancel)) as connection:
                try:
                    list(transfer.download_chunks(
                        connection, self.printer.code, transfer.file_download_path("local", "x.gcode"), cancel,
                    ))
                except BaseException as error:
                    outcome.append(error)

        thread = Thread(target=attempt, daemon=True)
        thread.start()
        support.wait_until(lambda: self.printer.http_requests, message="the download to start")
        time.sleep(0.2)
        started = time.monotonic()
        cancel.set()
        thread.join(1.5)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIsInstance(outcome[0], Disconnected)

    def test_a_chunked_download_with_a_matching_length_header_completes(self):
        self.printer.download_mode = "chunked-with-length"
        self.assertEqual(self._download(), self.printer.download_body)

    def test_a_chunked_download_is_complete_when_its_terminator_arrives_whatever_the_length_header_says(self):
        self.printer.download_mode = "chunked-wrong-length"
        self.assertEqual(self._download(), self.printer.download_body)

    def test_a_chunked_download_cut_off_before_its_terminator_is_an_error(self):
        self.printer.download_mode = "chunked-truncated"
        with self.assertRaises((HTTPException, lan.LanError)):
            self._download()

    def _download(self):
        cancel = Event()
        with closing(transfer.open_transfer(_ADDRESS, cancel)) as connection:
            return b"".join(transfer.download_chunks(
                connection, self.printer.code, transfer.file_download_path("local", "x.gcode"), cancel,
            ))

    def test_the_download_limit_is_inclusive_and_enforced_by_header_and_by_running_total(self):
        size = len(self.printer.download_body)
        with patch.object(transfer, "DOWNLOAD_LIMIT", size):
            self.assertEqual(self._download(), self.printer.download_body)
        with patch.object(transfer, "DOWNLOAD_LIMIT", size - 1), self.assertRaisesRegex(lan.LanError, "exceeds the in-app limit"):
            self._download()
        self.printer.download_mode = "chunked"
        with patch.object(transfer, "DOWNLOAD_LIMIT", 8192), self.assertRaisesRegex(lan.LanError, "exceeds the in-app limit"):
            self._download()

    def test_an_upload_redirect_is_never_followed(self):
        hits = []

        class Elsewhere(BaseHTTPRequestHandler):
            def do_PUT(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            do_GET = do_PUT

            def log_message(self, format, *args):
                pass

        stand_in = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
        Thread(target=stand_in.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(stand_in.server_close)
        self.addCleanup(stand_in.shutdown)
        for status in (301, 302, 307, 308):
            with self.subTest(status=status):
                self.printer.upload_status = status
                self.printer.upload_location = f"http://127.0.0.1:{stand_in.server_port}/elsewhere"
                outcome = []
                self._run_upload(self._stage(), outcome)
                self.assertRegex(str(outcome[0]), f"HTTP {status}")
        self.assertEqual(hits, [])

    def test_upload_error_codes_are_named_and_say_what_is_left_behind(self):
        self.printer.upload_error = 9004
        outcome = []
        self._run_upload(self._stage(), outcome)
        error = outcome[0]
        self.assertIsInstance(error, lan.PrinterRejected)
        self.assertEqual(error.code, 9004)
        self.assertIn("checksum did not match", str(error))
        self.assertIn("byte 0", str(error))
        self.assertIn("partial file", str(error))
        self.assertEqual(len(self.printer.upload_chunks), 1)

    def test_an_unknown_upload_error_code_is_still_reported_with_its_number(self):
        self.printer.upload_error = 4242
        outcome = []
        self._run_upload(self._stage(), outcome)
        self.assertIn("(code 4242)", str(outcome[0]))

    def test_a_rejected_access_code_during_an_upload_is_said_plainly_and_not_repeated(self):
        self.printer.upload_status = 401
        outcome = []
        self._run_upload(self._stage(), outcome)
        self.assertRegex(str(outcome[0]), "rejected the LAN access code")
        self.assertNotIn(self.printer.code, str(outcome[0]))
        self.assertEqual(len(self.printer.upload_chunks), 1)


class TextTests(unittest.TestCase):
    def test_printer_text_loses_everything_that_could_spoof_or_break_the_page(self):
        hostile = "plate\ud800\u202e\u200b\n\x00name\u00a0.gcode"
        self.assertEqual(text.clean_text(hostile), "platename.gcode")
        self.assertEqual(text.clean_text(None), "")
        self.assertEqual(text.clean_text("x" * 1000, 40), "x" * 40)
        self.assertEqual(text.clean_text("\ud800" * 10_000, 40), "")

    def test_cleaning_is_safe_to_post_through_the_host_json_conversion(self):
        support.py_to_json(text.clean_text("bad\ud800name"))

    def test_long_names_keep_both_ends_for_dialogs(self):
        short = text.shorten("A" * 100 + ".gcode.3mf", 40)
        self.assertEqual(len(short), 40)
        self.assertTrue(short.endswith(".gcode.3mf"))
        self.assertIn("\u2026", short)
        self.assertEqual(text.shorten("benchy.gcode", 40), "benchy.gcode")

    def test_download_names_keep_only_expected_extensions_and_cannot_pose_as_programs(self):
        for offered, saved in (
            ("plate.gcode", "plate.gcode"), ("Plate.GCODE.3MF", "Plate.gcode.3mf"), ("clip.mp4", "clip.mp4"),
            ("evil.exe", "evil.exe.bin"), ("run.bat", "run.bat.bin"), ("shortcut.lnk", "shortcut.lnk.bin"),
            ("evil.exe.gcode", "evil.exe.gcode"), ("noextension", "noextension.bin"), ("", "printer-file.bin"),
            ("CON.gcode", "_CON.gcode"), ("nul", "_nul.bin"), ("COM1.mp4", "_COM1.mp4"),
            ("..\\..\\boot.ini", "boot.ini.bin"), ("a/b/../c.gcode", "c.gcode"), ("name. .gcode", "name.gcode"),
            ("a<b>:c|d?.gcode", "a_b__c_d_.gcode"), ("plate\u202egcode.exe.gcode", "plategcode.exe.gcode"),
        ):
            with self.subTest(offered=offered):
                self.assertEqual(transfer.download_name(offered), saved)
        self.assertLessEqual(len(transfer.download_name("A" * 500 + ".gcode")), 86)
        self.assertEqual(transfer.download_name(None), "printer-file.bin")


if __name__ == "__main__":
    unittest.main()
