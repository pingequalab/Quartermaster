"""Source-clock fixtures only. No GPIO, USB, radio or physical timing claim."""

import itertools
import json
import random

import pytest

from quartermaster.logbook.timed_position import TimedPositions
from quartermaster.nodes import esp32, observation_timing as timing
from quartermaster.nodes.scout_poll import ProtocolError, validate_command
from quartermaster.nodes.scout_port import Unplaceable, native_fields
from quartermaster.nodes.scout_companion_transport import RecordBuffer
from tests.test_core import FIX, NOW


WIFI = ["W", "1", "0", "02:00:00:00:00:01", "-50", "36", "5180", "3", "4", "0", "00", "74657374"]
BLE = ["B", "2", "0", "02:00:00:00:00:02", "0", "-55", "00", "", ""]
BOOT = "12345678"


def tokens():
    values = itertools.count(1)
    return lambda: "%016x" % next(values)


def source():
    result = timing.SourceClock(tokens())
    result.reset((1, 1), 99.0, "source")
    return result


def probe(clock, sent, received, uptime, boot=BOOT):
    clock.next_probe = sent
    session, token = clock.request(sent)
    clock.sent(session, token, sent)
    return clock.receive(["T", "1", session, token, boot, "%08x" % (uptime & 0xffffffff)], received)


def envelope(clock, earliest, latest, body=WIFI, boot=BOOT):
    return ["O", "1", clock.session, boot, "%08x" % (earliest & 0xffffffff),
            "%08x" % (latest & 0xffffffff), *body]


def native(fields):
    body = ",".join(fields).encode("ascii")
    return b"@" + body + b"*%02X\n" % esp32.xor(body)


def ready_source():
    clock = source()
    assert probe(clock, 100, 100.02, 1000)
    assert probe(clock, 102, 102.02, 3000)
    return clock


def test_two_fresh_consistent_samples_are_required():
    clock = source()
    record = envelope(clock, 1100, 1200)
    assert clock.observation(record, 101)["position_unknown"]
    assert probe(clock, 100, 100.02, 1000)
    assert clock.observation(record, 101)["position_unknown"]
    assert probe(clock, 102, 102.02, 3000)
    placed = clock.observation(record, 103)
    assert not placed["position_unknown"]
    assert placed["observation_oldest_monotonic"] <= 100.1
    assert placed["observation_latest_monotonic"] >= 100.2


@pytest.mark.parametrize("rate", [.99, 1.0, 1.01])
def test_accepted_intervals_contain_true_rf_times_with_drift_wrap_and_quantization(rate):
    rng = random.Random(12)
    for wrap in (0, 0xfffffc00):
        accepted = 0
        for _ in range(100):
            clock = source()
            epoch, offset = 100.0, wrap
            uptime = lambda host: int((host - epoch) * 1000 * rate + offset) & 0xffffffff
            first_sample, second_sample = 100.007, 102.013
            assert probe(clock, 100, 100.02, uptime(first_sample))
            assert probe(clock, 102, 102.03, uptime(second_sample))
            start = rng.uniform(100.3, 104.0)
            end = start + rng.uniform(.01, .6)
            now = max(104.8, end + .1)
            record = clock.observation(envelope(clock, uptime(start), uptime(end)), now)
            if not record["position_unknown"]:
                accepted += 1
                assert record["observation_oldest_monotonic"] <= start
                assert record["observation_latest_monotonic"] >= end
        assert accepted == 100


@pytest.mark.parametrize("change", ["wrong-token", "wrong-session", "not-written", "too-slow", "backward-host"])
def test_probe_is_request_correlated_and_bounded(change):
    clock = source()
    session, token = clock.request(100)
    if change != "not-written":
        clock.sent(session, token, 100)
    if change == "wrong-token":
        token = "ffffffffffffffff"
    if change == "wrong-session":
        session = "ffffffffffffffff"
    received = 100.6 if change == "too-slow" else 99.9 if change == "backward-host" else 100.01
    assert not clock.receive(["T", "1", session, token, BOOT, "000003e8"], received)
    assert clock.anchor is None


@pytest.mark.parametrize("boot,uptime", [("12345679", 5000), (BOOT, 1), (BOOT, 50000)])
def test_reboot_or_inconsistent_progress_retires_session(boot, uptime):
    clock = ready_source()
    old = envelope(clock, 3100, 3200)
    previous_session = clock.session
    assert not probe(clock, 104, 104.02, uptime, boot)
    assert clock.session != previous_session
    assert clock.anchor is None and not clock.confirmed
    assert clock.observation(old, 104.1) is None


@pytest.mark.parametrize("earliest,latest,now", [
    (3100, 4300, 104.5), (3100, 3200, 108), (3100, 3200, 102.1),
    (3200, 3100, 104), (0x80000000, 0x80000010, 104), (0, 1, 104),
])
def test_stale_future_wide_ambiguous_and_pre_activity_intervals_remain_unknown(earliest, latest, now):
    clock = ready_source()
    record = clock.observation(envelope(clock, earliest, latest), now)
    assert record is None or record["position_unknown"]


def test_session_change_and_wrong_boot_never_borrow_previous_mapping():
    clock = ready_source()
    assert clock.observation(envelope(clock, 3100, 3200, boot="ffffffff"), 104)["position_unknown"]
    old = envelope(clock, 3100, 3200)
    clock.reset((2, 1), 103, "source")
    assert clock.observation(old, 104) is None


def test_pending_probe_and_scheduler_state_are_bounded():
    clock = source()
    first = clock.request(100)
    assert first and clock.request(100.2) is None
    clock.expire(100.6)
    assert clock.pending is None and clock.request(100.7) is None
    assert clock.request(102)


def test_wire_record_is_atomic_and_leaves_flow2_allowlists_unchanged():
    clock = ready_source()
    line = native(envelope(clock, 3100, 3200))
    relay = native(["R", "abcdef123456", "@" + envelope(clock, 3100, 3200)[0],
                    *envelope(clock, 3100, 3200)[1:]])
    assert len(relay) <= 240
    assert timing.companion_fields(line)[1] == b"O"
    assert timing.companion_fields(relay)[1:] == (b"O", 2, "abcdef123456")
    with pytest.raises(Unplaceable):
        native_fields(line)
    buffer = RecordBuffer(lambda: 100.0)
    emitted = []
    for byte in line:
        emitted.extend(buffer.feed(bytes((byte,))))
    assert emitted == [(line, 100.0)]
    command = esp32.command("CLOCK", clock.session, "0000000000000002")
    assert timing.companion_command(command) == command
    with pytest.raises(ProtocolError):
        validate_command(command)
    assert timing.companion_command(esp32.command("TO", "abcdef123456", "CLOCK", clock.session,
                                                  "0000000000000002"))


@pytest.mark.parametrize("edit", [
    lambda p: p.__setitem__(2, "0" * 16), lambda p: p.__setitem__(2, "F" * 16),
    lambda p: p.__setitem__(3, "0" * 8),
    lambda p: p.__setitem__(4, "10"), lambda p: p.__setitem__(6, "B"), lambda p: p.append("extra"),
])
def test_invalid_timing_forms_cannot_enter_companion_transport(edit):
    fields = envelope(ready_source(), 3100, 3200)
    edit(fields)
    with pytest.raises(ProtocolError):
        timing.companion_fields(native(fields))


class Listener:
    def __init__(self):
        self.owner, self.recording_generation, self._recording_started = object(), 1, 99.0
        self.rows = []

    def sightings(self, link, wifi, ble, **_):
        self.rows.extend(wifi + ble)

    def restarted(self, link):
        pytest.fail("Clock replies must not change native sequence accounting")


class Port:
    def __init__(self):
        self.written = []

    def write(self, line):
        self.written.append(line)
        return len(line)


def node(caps=("wifi24", "wifi5", "compat", "obsclock1"), transport=""):
    listener = Listener()
    link = esp32.NodeLink("/example", Port(), listener, lambda: 104.0)
    link.ready = True
    link.hello = {"id": "abcdef123456", "firmware": "test", "board": "scout-c5", "capabilities": caps}
    link.transport = transport
    link._timing_context()
    link._observation_clock.token_factory = tokens()
    clock = link._observation_clock
    assert probe(clock, 100, 100.02, 1000)
    assert probe(clock, 102, 102.02, 3000)
    return link, listener


@pytest.mark.parametrize("transport", ["", "scout-gpio-sync2w-v1"])
def test_wired_usb_and_gpio_use_same_atomic_timing_and_ble_stays_unknown(transport):
    link, listener = node(transport=transport)
    metadata = {"position_unknown": True, "transport": transport} if transport else None
    link._fields(envelope(link._observation_clock, 3100, 3200), 104, metadata)
    link._fields(BLE, 104, metadata)
    link._flush()
    assert len(listener.rows) == 2
    wifi, ble = listener.rows
    assert not wifi["position_unknown"] and ble["position_unknown"]
    assert wifi["age_ms"] > 1800 and wifi["lag"] > 1.8
    assert "observation_oldest_monotonic" not in ble
    positions = TimedPositions()
    for second in range(100, 105):
        positions.observe(dict(FIX, longitude=FIX["longitude"] + (second - 100) * .001,
                               age_seconds=0, utc=None), second, NOW + second - 100)
    when, fix = positions.place(wifi, 104)
    assert when is not None and fix is not None
    assert fix["longitude"] < FIX["longitude"] + .003
    assert TimedPositions().place(wifi, 104) == (None, None)
    assert positions.place(ble, 104) == (None, None)


def test_no_metadata_lending_to_raw_wifi_or_next_recording():
    link, listener = node()
    old = envelope(link._observation_clock, 3100, 3200)
    link._fields(old, 104)
    link._fields(["W", "2", *WIFI[2:]], 104)
    link._flush()
    assert listener.rows[1]["position_unknown"]
    listener.recording_generation += 1
    listener._recording_started = 104
    link._fields(old, 104.1)
    link._flush()
    assert len(listener.rows) == 2


def test_legacy_native_usb_remains_ordinary_and_legacy_companion_stays_unknown():
    for caps, unknown in [(('wifi24',), False), (('wifi24', 'compat'), True)]:
        listener = Listener()
        link = esp32.NodeLink("/example", Port(), listener, lambda: 104)
        link.ready, link.hello = True, {"id": "abcdef123456", "capabilities": caps}
        link._fields(WIFI, 104)
        link._flush()
        assert listener.rows[0].get("position_unknown", False) is unknown
        link._timing_tick(104)
        assert not link._outbox


def test_hub_clock_does_not_place_independently_clocked_leaf():
    hub, listener = node()
    leaf = esp32.AirLink("abcdef654321", hub, listener, lambda: 104)
    leaf.hello = dict(hub.hello, id=leaf.id)
    leaf._timing_context()
    leaf._observation_clock.token_factory = tokens()
    hub.riders = (leaf,)
    clock = leaf._observation_clock
    assert probe(clock, 100, 100.02, 900000)
    assert probe(clock, 102, 102.02, 902000)
    leaf._fields(envelope(clock, 902100, 902200), 104)
    leaf._flush()
    record = listener.rows[0]
    assert not record["position_unknown"] and record["air"]
    assert record["transport_source"] == leaf.id and record["transport_hub"] == hub.node_id
    assert record["observation_oldest_monotonic"] < 102.1
    assert record["observation_latest_monotonic"] > 102.2


def test_scheduler_is_fair_bounded_and_does_not_probe_outside_recording():
    hub, listener = node()
    now = [104.0]
    hub.clock = lambda: now[0]
    leaves = tuple(esp32.AirLink("%012x" % index, hub, listener, lambda: 104) for index in range(1, 8))
    for leaf in leaves:
        leaf.hello = dict(hub.hello, id=leaf.id)
    hub.riders = leaves
    # Expire unanswered requests. This must not produce a separate 4 Hz stream
    # for every leaf, and each source must get a turn without blocking scans.
    for step in range(101):
        now[0] = 104 + step * .1
        hub._timing_tick(now[0])
        hub._drain()
    commands = hub.port.written
    assert len(commands) <= 20
    assert all(command.startswith((b"#CLOCK,", b"#TO,")) for command in commands)
    assert all(any(leaf.id.encode() in command for command in commands) for leaf in leaves)
    listener.owner = None
    hub._outbox.clear()
    hub._timing_tick(120)
    assert not hub._outbox
    assert all(source._observation_clock.session is None for source in (hub, *leaves))


def test_control_queue_has_priority_and_stalled_writer_cannot_accumulate_probes():
    link, _ = node()
    link.send("STOP")
    for tick in range(100):
        link._timing_tick(104 + tick)
    assert list(link._outbox) == [esp32.command("STOP")]


def test_stop_and_role_commands_retire_evidence_before_new_records():
    for command in ("STOP", "START", "HUB", "USB", "PLAN"):
        link, listener = node()
        old = envelope(link._observation_clock, 3100, 3200)
        link.send(command)
        link._fields(old, 104)
        link._flush()
        assert not listener.rows


def test_golden_clock_vector_matches_firmware_contract():
    fields = ["T", "1", "0123456789abcdef", "1111111111111111", "55aa1234", "000003e8"]
    assert native(fields) == b"@T,1,0123456789abcdef,1111111111111111,55aa1234,000003e8*15\n"
    assert timing.companion_fields(native(fields))[1] == b"T"


def test_generic_usb_fragment_across_recording_boundary_cannot_borrow_new_session():
    link, listener = node()
    old = native(envelope(link._observation_clock, 3100, 3200))
    link._take(old[:40], 104)
    listener.recording_generation += 1
    listener._recording_started = 104
    link._take(old[40:], 104.1)
    link._flush()
    assert not listener.rows


def test_clock_probe_marks_before_physical_write_and_replies_ignore_native_sequence():
    link, _ = node()
    clock = link._observation_clock
    clock.next_probe = 103
    request = clock.request(103)
    link.send("CLOCK", *request)
    link._drain()
    assert clock.pending == (*request, 104.0, True)
    link.seq = 25
    link._fields(["T", "1", *request, BOOT, "%08x" % 5000], 104.02)
    assert link.seq == 25 and clock.confirmed


def test_companion_legacy_leaf_never_gets_hub_time_or_arrival_gps():
    hub, listener = node()
    leaf = esp32.AirLink("abcdef654321", hub, listener, lambda: 104)
    leaf.hello = {"id": leaf.id, "capabilities": ("wifi24",)}
    leaf._fields(WIFI, 104)
    leaf._flush()
    assert listener.rows[0]["position_unknown"]
    assert "observation_oldest_monotonic" not in listener.rows[0]


def test_gps_only_at_arrival_never_places_an_earlier_timed_event():
    link, listener = node()
    link._fields(envelope(link._observation_clock, 1100, 1200), 104)
    link._flush()
    positions = TimedPositions()
    positions.observe(dict(FIX, age_seconds=0, utc=None), 104, NOW)
    assert positions.place(listener.rows[0], 104) == (None, None)


def test_oversize_timing_record_is_not_a_generic_usb_escape_from_transport_limit():
    link, listener = node()
    fields = envelope(link._observation_clock, 3100, 3200, body=[*WIFI[:-1], "61" * 240])
    link._take(native(fields), 104)
    link._flush()
    assert link.bad == 1 and not listener.rows


def test_unknown_clock_does_not_relabel_frozen_inner_age_as_recent():
    link, listener = node()
    link._observation_clock.confirmed = False
    link._fields(envelope(link._observation_clock, 3100, 3200), 104)
    link._flush()
    assert len(listener.rows) == 1
    record = listener.rows[0]
    assert record["position_unknown"] and record["observation_age_unknown"]
    assert record["age_ms"] is None and record["lag"] is None


def test_known_stale_interval_is_dropped_even_if_inner_legacy_age_says_zero():
    link, listener = node()
    assert probe(link._observation_clock, 120, 120.02, 21000)
    link._fields(envelope(link._observation_clock, 3100, 3200), 120.2)
    link._flush()
    assert not listener.rows


@pytest.mark.parametrize("relay", [False, True])
def test_native_obsclock_capability_preserves_legacy_ble_without_claiming_timing_proof(relay):
    hub, listener = node(caps=("wifi24", "ble", "obsclock1"))
    link = esp32.AirLink("abcdef654321", hub, listener, lambda: 104) if relay else hub
    if relay:
        link.hello = dict(hub.hello, id=link.id)
    link._fields([*BLE[:2], "1200", *BLE[3:]], 104)
    link._flush()
    record = listener.rows[0]
    assert not record.get("position_unknown")
    assert "observation_timing" not in record
    assert "observation_oldest_monotonic" not in record
    assert record["lag"] == pytest.approx(1.2)


@pytest.mark.parametrize("transport", ["", "scout-gpio-sync2w-v1"])
def test_native_ble_leaf_through_companion_does_not_inherit_native_hub_legacy_exception(transport):
    hub, listener = node(transport=transport)
    leaf = esp32.AirLink("abcdef654321", hub, listener, lambda: 104)
    leaf.hello = {"id": leaf.id, "capabilities": ("wifi24", "ble", "obsclock1")}
    leaf._fields(BLE, 104)
    leaf._flush()
    assert listener.rows[0]["position_unknown"]
    assert "observation_oldest_monotonic" not in listener.rows[0]


def unknown_record(address="00:25:DF:11:22:33"):
    link, listener = node()
    link._observation_clock.confirmed = False
    body = [*WIFI]
    body[3] = address
    link._fields(envelope(link._observation_clock, 3100, 3200, body=body), 104)
    link._flush()
    return listener.rows[0]


def test_unknown_o_age_survives_drive_and_saved_log_consumer_without_arrival_gps(tmp_path):
    from tests.test_scout_factory_integration import ADAPTERS, Source, make, network
    from tests.test_engine import rows_of
    source = Source()
    drive = make("drive", tmp_path, source)
    drive.start()
    try:
        source.emit(unknown_record())
        assert drive.status()["wifi"] == 1 and drive.rows == 0
        assert drive.skipped_no_fix == 1
        drive._wifi_sink([network("00:25:DF:11:22:34")], ADAPTERS[0])
    finally:
        drive.stop()
    assert len(rows_of(drive.log_path)) == 1
    assert rows_of(drive.log_path)[0][0] == "00:25:df:11:22:34"


def test_unknown_o_age_survives_recon_and_json_log_without_arrival_gps(tmp_path):
    from tests.test_scout_factory_integration import Source, make
    source = Source()
    mode = make("recon", tmp_path, source)
    mode.start()
    try:
        source.emit(unknown_record())
        record = mode.device("wifi", "00:25:DF:11:22:33")
        assert record["category"] == "axon" and not record["places"]
        assert "best_fix" not in record
    finally:
        mode.stop()
    assert "receiver" not in json.loads(mode.log_path.read_text().splitlines()[0])


def test_unknown_o_age_survives_alert_audio_and_log_without_arrival_gps(tmp_path):
    from tests.test_drive_watch import watch
    from tests.test_scout_alert_positions import records
    watcher = watch(tmp_path, drive_alert_types=["flock"])
    watcher.offer_wifi([unknown_record("B4:1E:52:00:00:01")])
    watcher.drain()
    assert watcher.player.calls == [("caw", "flock")]
    record = records(watcher)[0]
    assert record["position_unknown"] and "receiver" not in record
