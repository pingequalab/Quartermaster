"""Factory discovery fixtures only: no serial, GPIO, driver, radio or network access."""

from dataclasses import FrozenInstanceError
import threading
import time
import unittest
from unittest.mock import patch

from quartermaster.nodes import scout_factory as scout


def record(index=0, channel=36, ssid=b"Test|network", auth=b"WPA2_PSK"):
    return (b"idx=%d|ch=%d|rssi=-52|auth=" % (index, channel) + auth +
            b"|bssid=02:12:34:56:78:90|ssid=" + ssid)


def reply(sequence=7, records=None, uptime=12345):
    records = [record()] if records is None else records
    seq = str(sequence).encode()
    return b"\r\n".join([b"ACK|SCAN|" + seq + b"|ok",
                           b"EVT|LIST_HEADER|" + seq + b"|count=%d|ms=%d" % (len(records), uptime),
                           *[b"EVT|LIST_LINE|" + seq + b"|" + row for row in records],
                           b"EVT|DONE|" + seq + b"|"]) + b"\r\n"


def batch(sequence=0, channel=36):
    return scout.parse_scan([reply(sequence, [record(channel=channel)])], sequence)


class ParserTests(unittest.TestCase):
    def test_all_chunk_boundaries_and_literal_ssid_delimiter(self):
        data = reply()
        expected = scout.parse_scan([data], 7)
        for boundary in range(len(data) + 1):
            self.assertEqual(scout.parse_scan([data[:boundary], data[boundary:]], 7), expected)
        self.assertEqual(scout.parse_scan([bytes([x]) for x in data], 7), expected)
        self.assertEqual(expected.observations[0].ssid, "Test|network")
        with self.assertRaises(FrozenInstanceError):
            expected.sequence = 3

    def test_requires_every_byte_through_done(self):
        data = reply()
        for end in range(len(data)):
            with self.subTest(end=end), self.assertRaises(scout.ProtocolError):
                scout.parse_scan([data[:end]], 7)

    def test_empty_batch_and_wrapping_uptime(self):
        got = scout.parse_scan([reply(records=[], uptime=0xFFFFFFFF)], 7)
        self.assertEqual(got.observations, ())
        self.assertEqual(got.scan_started_ms, 0xFFFFFFFF)
        self.assertEqual(scout.parse_scan([reply(255, [], 0)], 255).scan_started_ms, 0)

    def test_no_partial_results_before_complete_batch(self):
        parser = scout.BatchParser(7)
        parser.feed(reply().split(b"EVT|DONE")[0])
        with self.assertRaises(scout.ProtocolError):
            parser.finish()

    def test_rejects_wrong_sequence_stale_list_and_extra_output(self):
        fixtures = [reply(8), reply().replace(b"ACK|SCAN|", b"ACK|LIST|"),
                    reply().replace(b"ACK|SCAN|7|ok", b"ACK|SCAN_ALL|7|ok"),
                    reply().replace(b"EVT|LIST_LINE|7", b"EVT|LIST_LINE|8"),
                    reply() + b"\n", reply() + reply(), b"banner\n" + reply(),
                    reply().replace(b"EVT|DONE|7|", b"EVT|DONE|7|extra")]
        for data in fixtures:
            with self.subTest(data=data[:40]), self.assertRaises(scout.ProtocolError):
                scout.parse_scan([data], 7)

    def test_order_count_and_bounded_integer_fields(self):
        fixtures = [reply(records=[record(1)]), reply(records=[record(0), record(0)]),
                    reply().replace(b"count=1", b"count=0"), reply().replace(b"count=1", b"count=2"),
                    reply().replace(b"count=1", b"count=61"), reply(uptime=0x100000000),
                    reply().replace(b"ms=12345", b"ms=00012345"),
                    reply().replace(b"rssi=-52", b"rssi=-128"),
                    reply().replace(b"rssi=-52", b"rssi=10"),
                    reply(records=[record(channel=14)]), reply(records=[record(channel=6)]).replace(b"ch=6", b"ch=006")]
        for data in fixtures:
            with self.subTest(data=data[:70]), self.assertRaises(scout.ProtocolError):
                scout.parse_scan([data], 7)

    def test_rejects_control_and_injected_frame_ssids(self):
        for raw in (b"a\x00b", b"a\tb", b"a\rb", b"\x7f", b"x\nEVT|DONE|7|", "a\u202eb".encode()):
            with self.subTest(raw=raw), self.assertRaises(scout.ProtocolError):
                scout.parse_scan([reply(records=[record(ssid=raw)])], 7)

    def test_raw_ssid_byte_bound_and_invalid_utf8(self):
        raw = "é".encode() * 16
        self.assertEqual(scout.parse_scan([reply(records=[record(ssid=raw)])], 7).observations[0].ssid, "é" * 16)
        self.assertEqual(scout.parse_scan([reply(records=[record(ssid=b"\xff")])], 7).observations[0].ssid, "�")
        with self.assertRaises(scout.ProtocolError):
            scout.parse_scan([reply(records=[record(ssid=raw + b"x")])], 7)

    def test_security_does_not_invent_ciphers_or_open_unknown(self):
        for auth in scout._SECURITY:
            net = scout.parse_scan([reply(records=[record(auth=auth.encode())])], 7).observations[0].network()
            self.assertNotIn("CCMP", net["capabilities"])
            self.assertNotIn("TKIP", net["capabilities"])
            self.assertFalse({"lag", "age_ms", "gps", "time", "wps"}.intersection(net))
            self.assertEqual(net["observation_timing"], "batch")
            if auth == "UNKNOWN":
                self.assertEqual(net["security"], "UNKNOWN")
        with self.assertRaises(scout.ProtocolError):
            scout.parse_scan([reply(records=[record(auth=b"UNRECOGNIZED")])], 7)

    def test_multicast_or_zero_bssid_refused(self):
        for mac in (b"01:12:34:56:78:90", b"FF:FF:FF:FF:FF:FF", b"00:00:00:00:00:00"):
            with self.subTest(mac=mac), self.assertRaises(scout.ProtocolError):
                scout.parse_scan([reply().replace(b"02:12:34:56:78:90", mac)], 7)

    def test_byte_line_and_count_limits(self):
        for data in (b"x" * (scout.MAX_BYTES + 1), b"x" * (scout.MAX_LINE + 1)):
            with self.assertRaises(scout.ProtocolError):
                scout.parse_scan([data], 7)
        rows = [record(i) for i in range(60)]
        self.assertEqual(len(scout.parse_scan([reply(records=rows)], 7).observations), 60)

    def test_protocol_failure_cannot_be_resumed(self):
        parser = scout.BatchParser(7)
        with self.assertRaises(scout.ProtocolError):
            parser.feed(b"bad\n")
        with self.assertRaises(scout.ProtocolError):
            parser.feed(reply())
        with self.assertRaises(scout.ProtocolError):
            parser.finish()

    def test_both_supported_bands_and_hidden_ssid(self):
        got = scout.parse_scan([reply(records=[record(channel=1, ssid=b""), record(1, 165)])], 7)
        self.assertEqual([x.network()["frequency"] for x in got.observations], [2412, 5825])
        self.assertTrue(got.observations[0].network()["hidden"])


class Session:
    firmware = "1.1.0"

    def __init__(self, band="5", channel=36, block=False, fail=False, close_fail=False):
        self.scan_band, self.channel = band, channel
        self.block, self.fail, self.close_fail = block, fail, close_fail
        self.entered, self.release, self.closed = threading.Event(), threading.Event(), threading.Event()
        self.calls = []

    def scan(self, sequence, cancelled):
        self.calls.append(sequence)
        self.entered.set()
        if self.block:
            if not self.release.wait(2):
                raise TimeoutError("fake bounded session expired")
        if self.fail:
            raise scout.ProtocolError("Incomplete or invalid Scout scan batch")
        return batch(sequence, self.channel)

    def close(self):
        self.closed.set()
        if self.close_fail:
            raise RuntimeError("private session details must not escape")


class ScannerTests(unittest.TestCase):
    def make(self, session, **kwargs):
        self.requested = []

        def factory(*, band):
            self.requested.append(band)
            return session

        scanner = scout.FactoryScanner(cardputer=True, enabled=True, session_factory=factory, **kwargs)
        self.addCleanup(lambda: (session.release.set(), scanner.stop(), scanner.wait_closed(3)))
        return scanner

    def test_default_and_non_cardputer_cannot_call_factory(self):
        def forbidden(**kwargs):
            self.fail("hardware session must not be created")
        for kwargs in ({}, {"enabled": True}, {"cardputer": True},
                       {"cardputer": True, "enabled": True},
                       {"cardputer": False, "enabled": True, "session_factory": forbidden},
                       {"cardputer": True, "enabled": False, "session_factory": forbidden}):
            scanner = scout.FactoryScanner(**kwargs)
            self.assertFalse(scanner.available())
            self.assertFalse(scanner.attach(object(), lambda *args: None))
            self.assertFalse(scanner.status()["bridge_supported"])
            self.assertEqual(scanner.status()["active_bands"], [])
            scanner.stop()

    def test_complete_batch_sink_shape_and_quiet_cleanup(self):
        session = Session()
        scanner = self.make(session)
        received, delivered = [], threading.Event()
        owner = object()

        def sink(nets, adapter):
            received.append((nets, adapter))
            delivered.set()

        self.assertTrue(scanner.attach(owner, sink))
        self.assertTrue(delivered.wait(2))
        scanner.detach(owner)
        self.assertTrue(scanner.wait_closed(2))
        self.assertTrue(session.closed.is_set())
        self.assertEqual(self.requested, ["5"])
        self.assertEqual(received[0][0][0]["band"], "5")
        self.assertEqual(received[0][1]["method"], "scout")
        self.assertEqual(received[0][1]["bands"], ["5"])
        self.assertTrue(received[0][0][0]["position_unknown"])
        self.assertGreaterEqual(received[0][0][0]["scan_duration_seconds"], 0)
        self.assertGreaterEqual(received[0][0][0]["observation_end_monotonic"],
                                received[0][0][0]["observation_start_monotonic"])
        self.assertEqual(scanner.status()["sweeps"], 1)
        self.assertEqual(scanner.status()["networks"], 1)

    def test_detach_does_not_wait_for_scan_and_fences_late_batch(self):
        session = Session(block=True)
        scanner = self.make(session)
        received, owner = [], object()
        scanner.attach(owner, lambda *args: received.append(args))
        self.assertTrue(session.entered.wait(2))
        start = time.monotonic()
        scanner.detach(owner)
        self.assertLess(time.monotonic() - start, 0.2)
        self.assertFalse(scanner.attach(object(), lambda *args: None))
        self.assertEqual(scanner.status()["active_bands"], [])
        session.release.set()
        self.assertTrue(scanner.wait_closed(2))
        self.assertEqual(received, [])
        self.assertTrue(session.closed.is_set())

    def test_wrong_owner_cannot_stop_or_replace_collector(self):
        session = Session(block=True)
        scanner = self.make(session)
        owner, other = object(), object()
        scanner.attach(owner, lambda *args: None)
        self.assertTrue(session.entered.wait(2))
        scanner.detach(other)
        self.assertEqual(scanner.status()["state"], "scanning")
        self.assertFalse(scanner.attach(other, lambda *args: None))

    def test_aborted_batch_never_reaches_sink(self):
        session = Session(fail=True)
        scanner = self.make(session)
        received = []
        scanner.attach(object(), lambda *args: received.append(args))
        self.assertTrue(scanner.wait_closed(2))
        self.assertEqual(received, [])
        self.assertEqual(scanner.status()["rejected_batches"], 1)
        self.assertTrue(session.closed.is_set())

    def test_selected_band_violation_rejects_entire_batch(self):
        session = Session(channel=1)
        scanner = self.make(session)
        received = []
        scanner.attach(object(), lambda *args: received.append(args))
        self.assertTrue(scanner.wait_closed(2))
        self.assertEqual(received, [])
        self.assertIn("requested bands", scanner.status()["error"])

    def test_session_must_attest_firmware_and_requested_band(self):
        for field, value in (("scan_band", "all"), ("firmware", "unknown")):
            with self.subTest(field=field):
                session = Session()
                setattr(session, field, value)
                scanner = self.make(session)
                scanner.attach(object(), lambda *args: self.fail("unexpected sink"))
                self.assertTrue(scanner.wait_closed(2))
                self.assertEqual(session.calls, [])
                self.assertTrue(session.closed.is_set())

    def test_global_band_intersection_and_independent_default(self):
        session = Session(band="2.4", channel=6, block=True)
        scanner = self.make(session, band="all")
        self.assertTrue(scanner.attach(object(), lambda *args: None, bands=("2.4", "6")))
        self.assertTrue(session.entered.wait(2))
        self.assertEqual(self.requested, ["2.4"])
        self.assertEqual(scanner.status()["scan_band"], "all")
        self.assertEqual(scanner.status()["active_bands"], ["2.4"])
        self.assertFalse(scanner.set_band("5"))
        scanner.stop()
        session.release.set()
        self.assertTrue(scanner.wait_closed(2))
        self.assertTrue(scanner.set_band("5"))
        self.assertEqual(scanner.status()["scan_band"], "5")

    def test_excluded_bands_create_no_session(self):
        scanner = self.make(Session())
        self.assertFalse(scanner.attach(object(), lambda *args: None, bands=["2.4"]))
        self.assertEqual(self.requested, [])
        self.assertEqual(scanner.status()["state"], "filtered")

    def test_both_bands_and_24_only_deliver_requested_scope(self):
        for selected, channel, active in (("2.4", 6, ["2.4"]), ("all", 6, ["2.4", "5"])):
            with self.subTest(selected=selected):
                session = Session(band=selected, channel=channel)
                scanner = self.make(session, band=selected)
                delivered, received = threading.Event(), []
                scanner.attach(object(), lambda *args: (received.append(args), delivered.set()))
                self.assertTrue(delivered.wait(2))
                scanner.stop()
                self.assertTrue(scanner.wait_closed(2))
                self.assertEqual(received[0][1]["bands"], active)
                self.assertEqual(received[0][0][0]["band"], "2.4")

    def test_callback_can_detach_without_deadlock(self):
        scanner = self.make(Session())
        owner = object()
        scanner.attach(owner, lambda *args: scanner.detach(owner))
        self.assertTrue(scanner.wait_closed(2))
        self.assertEqual(scanner.status()["state"], "idle")

    def test_status_does_not_wait_for_callback_and_detach_fences(self):
        scanner = self.make(Session())
        owner = object()
        entered, release, detached = threading.Event(), threading.Event(), threading.Event()
        seen = []

        def sink(*args):
            self.assertEqual(scanner.status()["state"], "scanning")
            entered.set()
            release.wait(2)
            seen.append(args)

        scanner.attach(owner, sink)
        self.assertTrue(entered.wait(2))
        worker = threading.Thread(target=lambda: (scanner.detach(owner), detached.set()))
        worker.start()
        try:
            self.assertFalse(detached.wait(0.02))
            # Simulates UI holding its engine lock while a sink waits for it.
            # Metadata cannot share the sink/detach callback gate.
            start = time.monotonic()
            self.assertEqual(scanner.status()["state"], "scanning")
            self.assertLess(time.monotonic() - start, 0.2)
        finally:
            release.set()
            worker.join(2)
        self.assertTrue(detached.is_set())
        self.assertTrue(scanner.wait_closed(2))
        self.assertEqual(len(seen), 1)

    def test_overlong_collection_is_not_geologged(self):
        session = Session()
        scanner = self.make(session)
        received = []
        # Keep this finite clock local to the collector. Patching the shared
        # time module lets unrelated cleanup threads consume either timestamp.
        with patch.object(scout, "time") as clock:
            clock.monotonic.side_effect = (100.0, 131.0)
            scanner.attach(object(), lambda *args: received.append(args))
            self.assertTrue(scanner.wait_closed(2))
        self.assertEqual(received, [])
        self.assertIn("bounded collection interval", scanner.status()["error"])

    def test_close_failure_is_visible_without_private_exception(self):
        session = Session(fail=True, close_fail=True)
        scanner = self.make(session)
        scanner.attach(object(), lambda *args: None)
        self.assertTrue(scanner.wait_closed(2))
        self.assertEqual(scanner.status()["error"], "Scout quiet cleanup was not confirmed")

    def test_bad_band_rejected_without_changing_saved_choice(self):
        scanner = scout.FactoryScanner()
        with self.assertRaises(ValueError):
            scanner.set_band("6")
        self.assertEqual(scanner.status()["scan_band"], "5")


if __name__ == "__main__":
    unittest.main()
