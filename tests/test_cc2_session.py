import os
import socket
import time
import tracemalloc
import types
import unittest
from contextlib import ExitStack, nullcontext
from json import dumps, loads
from threading import Event, Thread
from unittest.mock import patch

import support
from centauri_canvas import errors, lan
from centauri_canvas.errors import Disconnected
from paho.mqtt import client as paho_client


def _attempt(outcome, function, *args, **kwargs):
    try:
        outcome.append(function(*args, **kwargs))
    except BaseException as error:
        outcome.append(error)


class SessionTestCase(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(support.reset_host)
        self.printer = self.stack.enter_context(support.FakePrinter())
        self.stack.enter_context(support.printer_endpoints(self.printer))
        self.sessions = []
        self.addCleanup(self._close_sessions)

    def _close_sessions(self):
        for session in self.sessions:
            session.close()
        support.wait_for_no_plugin_threads()

    def open(self, cancel=None, code=None):
        cancel = cancel or Event()
        session = lan.MqttSession(cancel)
        self.sessions.append(session)
        session.connect(self.printer.address, code or self.printer.code)
        session.register(self.printer.serial)
        return session, cancel


class ConcurrencyTests(SessionTestCase):
    def test_a_slow_acknowledgement_does_not_block_other_requests(self):
        with support.fast_pacing():
            self.printer.handlers[lan.Method.FEED] = support.Delay(1.2, {})
            session, _ = self.open()
            feed_seconds = []

            def feed():
                started = time.monotonic()
                session.request(lan.Method.FEED)
                feed_seconds.append(time.monotonic() - started)

            thread = Thread(target=feed, daemon=True)
            thread.start()
            support.wait_until(lambda: self.printer.count(1024) == 1, message="the feed request")
            started = time.monotonic()
            status = session.request(lan.Method.STATUS)
            took = time.monotonic() - started
            thread.join(5)
        self.assertLess(took, 0.8)
        self.assertGreaterEqual(feed_seconds[0], 1.0)
        self.assertEqual(status["machine_status"]["status"], 1)

    def test_replies_are_matched_by_id_not_by_arrival_order(self):
        with support.fast_pacing():
            self.printer.handlers[lan.Method.STATUS] = support.Delay(0.5, support.IDLE_STATUS)
            self.printer.handlers[lan.Method.ATTRIBUTES] = {"hostname": "bench"}
            session, _ = self.open()
            first, second = [], []
            threads = [
                Thread(target=_attempt, args=(first, session.request, lan.Method.STATUS), daemon=True),
                Thread(target=_attempt, args=(second, session.request, lan.Method.ATTRIBUTES), daemon=True),
            ]
            for thread in threads:
                thread.start()
                time.sleep(0.05)
            for thread in threads:
                thread.join(5)
        self.assertIn("machine_status", first[0])
        self.assertEqual(second[0]["hostname"], "bench")

    def test_pushes_on_the_reply_topic_never_complete_a_request(self):
        self.printer.pushes = [
            {"id": "same", "method": 6000, "result": {"error_code": 0, "machine_status": {"status": 9}}},
            {"id": 1, "method": 6008, "result": {"error_code": 0, "machine_status": {"status": 9}}},
        ]
        with support.fast_pacing():
            session, _ = self.open()
            status = session.request(lan.Method.STATUS)
        self.assertEqual(status["machine_status"]["status"], 1)

    def test_messages_nobody_is_waiting_for_are_not_even_parsed(self):
        session, _ = self.open()
        arrived = []
        original = session._client.on_message
        session._client.on_message = lambda client, userdata, message: (
            arrived.append(message.topic), original(client, userdata, message),
        )
        with patch.object(lan, "_json_object", wraps=lan._json_object) as parse:
            for _ in range(20):
                self.printer.inject({"id": 5, "result": {"error_code": 0}})
            support.wait_until(lambda: len(arrived) == 20, message="every unsolicited message to arrive")
            parse.assert_not_called()
            session.request(lan.Method.STATUS)
            parse.assert_called_once()


class TimeoutTests(SessionTestCase):
    def test_vendor_acknowledgement_limits_are_honoured(self):
        vendor = {
            lan.Method.PAUSE: 60, lan.Method.RESUME: 60, lan.Method.STOP: 60, lan.Method.FEED: 300,
            lan.Method.RETRACT: 300, lan.Method.CANVAS_LOAD: 300, lan.Method.CANVAS_UNLOAD: 300,
            lan.Method.MOVE: 25, lan.Method.FILES: 30, lan.Method.HISTORY: 30,
        }
        for method, seconds in vendor.items():
            with self.subTest(method=method):
                self.assertEqual(lan.ack_timeout(method), seconds)
        for method in lan.Method:
            with self.subTest(default=method):
                self.assertGreaterEqual(lan.ack_timeout(method), 5)

    def test_home_waits_two_minutes_for_a_printer_that_answers_only_when_it_has_finished_homing(self):
        self.assertEqual(lan.ack_timeout(lan.Method.HOME), 120)

    def test_an_unacknowledged_request_times_out_once_and_a_late_reply_is_ignored(self):
        with support.fast_pacing():
            self.printer.handlers[lan.Method.LIGHT] = support.Delay(0.6, {})
            session, _ = self.open()
            with self.assertRaises(lan.ReplyTimeout):
                session.request(lan.Method.LIGHT, {"power": 1}, timeout=0.3)
            time.sleep(0.5)
            self.assertEqual(session.request(lan.Method.STATUS)["machine_status"]["status"], 1)
        self.assertEqual(self.printer.count(1029), 1)

    def test_a_dropped_acknowledgement_is_never_retried(self):
        with support.fast_pacing():
            self.printer.handlers[lan.Method.STOP] = support.DROP
            session, _ = self.open()
            with self.assertRaises(lan.ReplyTimeout):
                session.request(lan.Method.STOP, timeout=0.3)
            time.sleep(1.0)
        self.assertEqual(self.printer.count(1022), 1)

    def test_a_timeout_holds_back_routine_requests_for_the_backoff_period(self):
        with support.fast_pacing(backoff=0.6):
            self.printer.handlers[lan.Method.LIGHT] = support.DROP
            session, _ = self.open()
            with self.assertRaises(lan.ReplyTimeout):
                session.request(lan.Method.LIGHT, {"power": 1}, timeout=0.2)
            missed = time.monotonic()
            session.request(lan.Method.STATUS)
            self.assertGreaterEqual(time.monotonic() - missed, 0.35)

    def test_a_printer_that_stops_acknowledging_messages_ends_the_session_instead_of_queueing_requests(self):
        with support.fast_pacing():
            session, _ = self.open()
            for _ in range(30):
                session.request(lan.Method.STATUS)
            support.wait_until(lambda: not session._unacked, message="the acknowledgements to be processed")
            before = self.printer.count(lan.Method.STATUS)
            self.printer.puback = False
            with self.assertRaisesRegex(lan.LanError, "stopped acknowledging MQTT messages"):
                for _ in range(lan._MAX_UNACKED + 5):
                    session.request(lan.Method.STATUS)
            with self.assertRaisesRegex(lan.LanError, "stopped acknowledging MQTT messages"):
                session.request(lan.Method.STATUS)
        self.assertEqual(self.printer.count(lan.Method.STATUS) - before, lan._MAX_UNACKED)


class PacingTests(SessionTestCase):
    def test_requests_are_spaced_and_urgent_ones_go_first(self):
        with support.fast_pacing(spacing=0.6, priority=0.05):
            session, _ = self.open()
            threads = []

            def call(method, urgent):
                with session.urgent() if urgent else nullcontext():
                    session.request(method)

            for method, urgent in (
                (lan.Method.STATUS, False), (lan.Method.HISTORY, False), (lan.Method.ATTRIBUTES, False),
                (lan.Method.PAUSE, True),
            ):
                threads.append(Thread(target=call, args=(method, urgent), daemon=True))
                threads[-1].start()
                time.sleep(0.03)
            for thread in threads:
                thread.join(8)
        order = [method for _, method, _ in self.printer.requests]
        self.assertEqual(order, [1021, 1002, 1036, 1001])
        # The gaps are measured on the fake printer's thread, so they allow for it being descheduled briefly.
        times = [moment for moment, _, _ in self.printer.requests]
        for earlier, later in zip(times, times[1:]):
            self.assertGreaterEqual(later - earlier, 0.3)

    def test_routine_traffic_never_trips_a_burst_limit_but_a_burst_does(self):
        self.printer.rate_limit = support.RateLimit(count=3, window=0.9, silence=3.0)
        with support.fast_pacing(spacing=0.6, priority=0.6):
            session, _ = self.open()
            for _ in range(5):
                session.request(lan.Method.STATUS)
        self.assertEqual(self.printer.rate_trips, 0)

    def test_the_simulated_burst_limit_really_drops_unpaced_requests(self):
        self.printer.rate_limit = support.RateLimit(count=3, window=0.9, silence=3.0)
        with support.fast_pacing():
            session, _ = self.open()
            session.request(lan.Method.STATUS)
            session.request(lan.Method.STATUS)
            with self.assertRaises(lan.ReplyTimeout):
                session.request(lan.Method.STATUS, timeout=0.4)
        self.assertEqual(self.printer.rate_trips, 1)


class LifecycleTests(SessionTestCase):
    def test_cancel_interrupts_a_long_acknowledgement_wait(self):
        self.printer.handlers[lan.Method.FEED] = support.DROP
        with support.fast_pacing():
            session, cancel = self.open()
            outcome = []
            thread = Thread(target=_attempt, args=(outcome, session.request, lan.Method.FEED), daemon=True)
            thread.start()
            support.wait_until(lambda: self.printer.count(1024) == 1, message="the feed request")
            started = time.monotonic()
            cancel.set()
            thread.join(1.5)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIsInstance(outcome[0], Disconnected)

    def test_close_says_goodbye_and_leaves_no_thread_behind(self):
        session, _ = self.open()
        session.close()
        support.wait_until(lambda: 0xE0 in self.printer.packets, message="the MQTT DISCONNECT")
        support.wait_for_no_plugin_threads()
        with self.assertRaises(BaseException):
            session.request(lan.Method.STATUS)

    def test_close_winds_the_connection_down_so_that_the_goodbye_is_not_lost_to_a_reset(self):
        session, _ = self.open()
        with patch.object(lan, "shutdown_and_drain", wraps=lan.shutdown_and_drain) as wind_down:
            session.close()
            support.wait_for_no_plugin_threads()
        wind_down.assert_called_once()
        support.wait_until(lambda: 0xE0 in self.printer.packets, message="the MQTT DISCONNECT")

    def test_cancelling_one_request_withdraws_it_before_it_is_sent_and_the_session_carries_on(self):
        with support.fast_pacing(spacing=2.0):
            session, _ = self.open()
            opened = time.monotonic()
            cancel, outcome = Event(), []
            thread = Thread(
                target=_attempt, args=(outcome, session.request, lan.Method.STATUS), kwargs={"cancel": cancel},
                daemon=True,
            )
            thread.start()
            time.sleep(0.2)
            cancel.set()
            thread.join(1.0)
            self.assertFalse(thread.is_alive())
            self.assertIsInstance(outcome[0], Disconnected)
            time.sleep(max(0.0, opened + 2.6 - time.monotonic()))
            self.assertEqual(self.printer.count(lan.Method.STATUS), 0)
            self.printer.handlers[lan.Method.ATTRIBUTES] = {"hostname": "bench"}
            self.assertEqual(session.request(lan.Method.ATTRIBUTES)["hostname"], "bench")

    def test_cancelling_a_request_the_printer_has_not_answered_ends_the_wait_and_ignores_the_late_reply(self):
        self.printer.handlers[lan.Method.FEED] = support.Delay(0.8, {})
        with support.fast_pacing():
            session, _ = self.open()
            cancel, outcome = Event(), []
            thread = Thread(
                target=_attempt, args=(outcome, session.request, lan.Method.FEED), kwargs={"cancel": cancel},
                daemon=True,
            )
            thread.start()
            support.wait_until(lambda: self.printer.count(1024) == 1, message="the feed request")
            cancel.set()
            thread.join(1.0)
            self.assertFalse(thread.is_alive())
            self.assertIsInstance(outcome[0], Disconnected)
            time.sleep(1.0)
            self.assertEqual(session.request(lan.Method.STATUS)["machine_status"]["status"], 1)
        self.assertEqual(self.printer.count(1024), 1)

    def test_a_request_whose_cancel_is_already_set_is_never_sent(self):
        with support.fast_pacing():
            session, _ = self.open()
            cancel = Event()
            cancel.set()
            with self.assertRaises(Disconnected):
                session.request(lan.Method.STATUS, cancel=cancel)
            time.sleep(0.3)
        self.assertEqual(self.printer.count(lan.Method.STATUS), 0)

    def test_a_worker_thread_the_host_refuses_is_reported_and_leaves_nothing_open(self):
        refusals = (
            (PermissionError("denied"), "denied this plugin permission to run background threads"),
            (RuntimeError("can't start new thread"), "could not start the plugin's MQTT worker thread"),
        )
        for error, message in refusals:
            with self.subTest(error=type(error).__name__):
                session = lan.MqttSession(Event())
                session.connect(self.printer.address, self.printer.code)
                with patch.object(lan, "Thread") as thread_class:
                    thread_class.return_value.start.side_effect = error
                    with self.assertRaisesRegex(lan.LanError, message):
                        session.register(self.printer.serial)
                self.assertIsNone(session._client.socket())
                session.close()
                with self.assertRaises(lan.LanError):
                    session.request(lan.Method.STATUS)
        support.wait_for_no_plugin_threads()

    def test_a_wrong_access_code_is_reported_without_repeating_it(self):
        with self.assertRaisesRegex(lan.LanError, "refused MQTT authentication") as raised:
            self.open(code="wrong+code")
        self.assertNotIn("wrong+code", str(raised.exception))

    def test_registration_failures_have_clear_messages(self):
        self.printer.registration = "too many clients"
        with self.assertRaisesRegex(lan.LanError, "too many connected clients"):
            self.open()
        self.assertEqual(self.printer.register_attempts, 1)

    def test_missing_registration_reply_is_reported_after_the_attempts_run_out(self):
        self.printer.registration = "silent"
        with patch.object(lan, "_REGISTRATION_INTERVAL", 0.2), patch.object(lan, "_REGISTRATION_ATTEMPTS", 3), \
                self.assertRaisesRegex(lan.LanError, "did not acknowledge LAN registration"):
            self.open()
        self.assertEqual(self.printer.register_attempts, 3)

    def test_a_registration_that_lands_on_nobody_is_repeated(self):
        self.printer.registration_ignores = 1
        with patch.object(lan, "_REGISTRATION_INTERVAL", 0.3):
            session, _ = self.open()
            self.assertEqual(session.request(lan.Method.STATUS)["machine_status"]["status"], 1)
        self.assertEqual(self.printer.register_attempts, 2)

    def test_already_registered_counts_as_registered(self):
        self.printer.registration = "already registered"
        session, _ = self.open()
        self.assertEqual(session.request(lan.Method.STATUS)["machine_status"]["status"], 1)
        self.assertEqual(self.printer.register_attempts, 1)

    def test_any_other_registration_answer_is_a_refusal(self):
        self.printer.registration = "permission denied"
        with self.assertRaisesRegex(lan.LanError, "refused LAN registration"):
            self.open()

    def test_connecting_to_a_closed_port_fails_fast(self):
        self.printer.close()
        started = time.monotonic()
        with self.assertRaises(OSError):
            lan.MqttSession(Event()).connect(self.printer.address, self.printer.code)
        self.assertLess(time.monotonic() - started, 4.0)


class RejectionTests(SessionTestCase):
    def test_vendor_error_codes_are_named_and_every_message_carries_its_number(self):
        for code, wording in ((109, "filament has run out"), (1009, "printer is busy"), (1017, "no USB drive"),
                              (1021, "print file does not exist")):
            message = str(errors.rejection(code))
            self.assertIn(wording, message)
            self.assertIn(f"(code {code})", message)
        self.assertIn("(code 4242)", str(errors.rejection(4242)))
        self.assertIsInstance(errors.rejection(1026), errors.BedLevelingMissing)
        self.assertIn("does not expose", str(errors.rejection(1001)))

    def test_a_rejection_reaches_the_caller_with_its_code(self):
        self.printer.handlers[lan.Method.FILES] = {"error_code": 1017}
        with support.fast_pacing():
            session, _ = self.open()
            with self.assertRaises(lan.PrinterRejected) as raised:
                session.request(lan.Method.FILES, {"storage_media": "u-disk"})
        self.assertEqual(raised.exception.code, 1017)
        self.assertIn("no USB drive", str(raised.exception))


class HostileInputTests(SessionTestCase):
    def test_a_proxy_environment_cannot_redirect_the_connection(self):
        with socket.socket() as proxy:
            proxy.bind(("127.0.0.1", 0))
            proxy.listen()
            proxy.settimeout(0.5)
            port = proxy.getsockname()[1]

            def forbidden(*args, **kwargs):
                raise AssertionError("the proxy was used")

            fake_socks = types.SimpleNamespace(
                HTTP=1, SOCKS4=2, SOCKS5=3, create_connection=forbidden,
                get_default_proxy=lambda: (1, "127.0.0.1", port, True, None, None),
            )
            with patch.object(paho_client, "socks", fake_socks), \
                    patch.dict(os.environ, {"mqtt_proxy": f"http://127.0.0.1:{port}"}):
                session, _ = self.open()
                self.assertIsNotNone(paho_client.Client._get_proxy(session._client))
                self.assertIsNone(session._client._get_proxy())
                with support.fast_pacing():
                    self.assertEqual(session.request(lan.Method.STATUS)["machine_status"]["status"], 1)
            with self.assertRaises(TimeoutError):
                proxy.accept()

    def test_an_oversized_inbound_packet_is_refused_before_it_is_buffered(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(5)
            port = listener.getsockname()[1]

            def hostile_broker():
                peer, _ = listener.accept()
                with peer, peer.makefile("rb") as stream:
                    support.read_packet(stream)
                    support.write_packet(peer, 0x20, b"\x00\x00")
                    _, subscribe = support.read_packet(stream)
                    support.write_packet(peer, 0x90, subscribe[:2] + b"\x01\x01")
                    _, publish = support.read_packet(stream)
                    topic_end = 2 + int.from_bytes(publish[:2], "big")
                    registration = loads(publish[topic_end + 2:])
                    reply_topic = f"elegoo/{self.printer.serial}/{registration['request_id']}/register_response"
                    support.write_packet(
                        peer, 0x30,
                        support.encoded_string(reply_topic)
                        + dumps({"client_id": registration["client_id"], "error": "ok"}).encode(),
                    )
                    claim, length = 96 * 1024 * 1024, bytearray()
                    while claim >= 128:
                        length.append((claim % 128) | 128)
                        claim //= 128
                    length.append(claim)
                    peer.sendall(bytes([0x30]) + bytes(length) + b"x" * 16)
                    time.sleep(3)

            Thread(target=hostile_broker, daemon=True).start()
            with patch.object(lan, "_MQTT_PORT", port):
                tracemalloc.start()
                try:
                    session = lan.MqttSession(Event())
                    self.sessions.append(session)
                    session.connect("127.0.0.1", self.printer.code)
                    session.register("FAKE-CC2")
                    started = time.monotonic()
                    support.wait_until(lambda: session._failure is not None, 3, "the oversized packet to be refused")
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
            self.assertLess(time.monotonic() - started, 2.0)
            self.assertLess(peak, 8 * 1024 * 1024)
            with self.assertRaisesRegex(lan.LanError, "connection was lost"):
                session.request(lan.Method.STATUS)


if __name__ == "__main__":
    unittest.main()
