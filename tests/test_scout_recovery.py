"""Bounded host-only recovery against the real portable Scout protocol core."""

from dataclasses import replace
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from quartermaster.nodes import esp32, scout_managed
from quartermaster.nodes.scout_poll import ClockCheckTimeout, Frame, Kind, ProtocolError, TransportError
from quartermaster.system import faults, hardware
from tests import test_scout_managed
from tests.test_scout_managed import connection, pump
from tests.test_scout_poll_host import Device, native
from tests.test_nodes import AIR1, TWO, node_cfg


shared = test_scout_managed.shared


def advance_firmware(device, seconds):
    device.clock.now += seconds
    expired = device.lib.qm_sp2_tick(device.uptime)
    if expired.release_tx:
        # uplink.c handles the same CLOSED event without touching the host GPS.
        device.node.running = False


def recoverable(shared):
    device, env, leases, connector = connection(shared)
    env.out_waiting = 0
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    device.change_reply = lambda frame: frame.encode()[:-2] + b"!\n"
    with pytest.raises(OSError):
        port.read_node_record()
    assert leases.mark == scout_managed.RECOVERY_MARK and leases.owner is None
    assert port.client.io.failed and device.lib.qm_sp2_active()
    device.change_reply = lambda frame: frame.encode()
    connector.recovery = True
    connector.nonce = lambda: 456
    return device, env, leases, connector


@pytest.mark.parametrize("timeouts", [1, 2, 3, 4, 5])
def test_periodic_clock_timeout_retries_only_query_before_request(shared, timeouts):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    device.clock.now += 3
    writes, calls, start = len(device.writes), [], device.clock()

    def slow_clock(remaining):
        calls.append(remaining)
        assert len(device.writes) == writes and not device.pending
        if len(calls) <= timeouts:
            advance_firmware(device, .4)
            raise subprocess.TimeoutExpired("clock-query", .4)

    env.clock = slow_clock
    assert port.read_node_record() == (b"", None)
    assert calls[:timeouts] == [.4] * timeouts
    assert 0 < calls[-1] <= .4
    assert device.clock() - start < 3.0
    assert leases.mark is None and leases.owner is not None and not port.closed
    assert Frame.decode(device.writes[-1]).kind == Kind.POLL
    port.close()


def test_exhausted_clock_timeout_is_distinct_and_never_sends_serial_request(shared):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    device.clock.now += 3
    writes, calls, start = len(device.writes), [], device.clock()

    def timeout(remaining):
        calls.append(remaining)
        advance_firmware(device, remaining)
        raise subprocess.TimeoutExpired("clock-query", remaining)

    env.clock = timeout
    with pytest.raises(OSError) as failure:
        port.read_node_record()
    assert "core clock check timed out" in str(failure.value.__cause__)
    assert "environment changed" not in str(failure.value.__cause__)
    assert calls == pytest.approx([.4] * 5 + [.15])
    assert device.clock() - start == pytest.approx(3.0)
    assert len(device.writes) == writes and port.closed and env.closed
    assert leases.owner is None and leases.mark == scout_managed.RECOVERY_MARK


@pytest.mark.parametrize("delay,recovers", [(1.0, True), (3.1, False)])
def test_success_returned_after_query_deadline_needs_a_new_fresh_check(shared, delay, recovers):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    device.clock.now += 3
    before, calls = len(device.writes), []

    def delayed_success(remaining):
        calls.append(remaining)
        assert len(device.writes) == before and not device.pending
        if len(calls) == 1:
            advance_firmware(device, delay)

    env.clock = delayed_success
    if recovers:
        assert port.read_node_record() == (b"", None)
        assert len(calls) == 2 and not port.closed and leases.mark is None
        port.close()
    else:
        with pytest.raises(OSError):
            port.read_node_record()
        assert len(calls) == 1 and len(device.writes) == before
        assert port.closed and leases.mark == scout_managed.RECOVERY_MARK


@pytest.mark.parametrize("boundary", ["data-fragment", "record-ack", "command-fragment"])
@pytest.mark.parametrize("fails", [False, True])
def test_bounded_query_wait_preserves_retained_fragments_without_replaying(shared, boundary, fails):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    line = native(b"L,1," + b"x" * 80, b"@")
    if boundary != "command-fragment":
        assert device.enqueue(line)
    start, prior_commands = len(device.writes), len(device.node.commands)
    guard = port.client.io.before_transaction
    queries, paused = [], []

    def slow_clock(remaining):
        queries.append(remaining)
        assert len(device.writes) == paused[0] and not device.pending
        if fails or len(queries) <= 4:
            advance_firmware(device, remaining)
            raise subprocess.TimeoutExpired("clock-query", remaining)

    def boundary_guard():
        previous = Frame.decode(device.writes[-1])
        kind = port.client.io._kind
        at_boundary = (boundary == "record-ack" and kind == "ACK" or
                       boundary == "data-fragment" and kind == "POLL" and
                       device.responses[-1].kind == Kind.DATA and device.responses[-1].fragment == 0 or
                       boundary == "command-fragment" and kind == "COMMAND" and
                       previous.kind == Kind.COMMAND and previous.fragment == 0)
        if not paused and at_boundary:
            advance_firmware(device, 2.1)
            paused.append(len(device.writes))
            env.clock = slow_clock
        guard()

    port.client.io.before_transaction = boundary_guard
    operation = (lambda: port.write(native(b"HELLO"))) if boundary == "command-fragment" else port.read_node_record
    if fails:
        with pytest.raises(OSError):
            operation()
        assert len(device.writes) == paused[0] and port.closed
        assert leases.mark == scout_managed.RECOVERY_MARK
        assert len(device.node.commands) == prior_commands
    else:
        result = operation()
        assert len(queries) == 5 and not port.closed and leases.mark is None
        assert device.lib.qm_sp2_active()
        if boundary == "command-fragment":
            assert result == len(native(b"HELLO"))
            assert device.node.commands[prior_commands:] == ["HELLO"]
        else:
            assert result[0] == line and device.lib.qm_sp2_queued() == 0
        frames = [Frame.decode(wire) for wire in device.writes[start:]]
        identities = [(frame.kind, frame.sequence, frame.fragment) for frame in frames]
        assert len(identities) == len(set(identities))
        port.close()


def test_query_retry_does_not_reopen_or_replay_an_already_expiring_firmware_lease(shared):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    before, queries = len(device.writes), []
    advance_firmware(device, 28.5)

    def timeout_then_success(remaining):
        queries.append(remaining)
        if len(queries) <= 4:
            advance_firmware(device, remaining)
            raise subprocess.TimeoutExpired("clock-query", remaining)

    env.clock = timeout_then_success
    with pytest.raises(OSError):
        port.read_node_record()
    assert not device.lib.qm_sp2_active() and port.closed
    assert leases.mark == scout_managed.RECOVERY_MARK
    # Expiry is not recoverable by these host-only retries. A silent old-session
    # request is terminal, and must not be followed by OPEN, replay or CLOSE.
    frames = [Frame.decode(wire) for wire in device.writes[before:]]
    assert len(frames) == 1 and frames[0].kind == Kind.STATUS


@pytest.mark.parametrize("change", ["wrong-clock", "changed-routing", "cancel"])
def test_later_retry_still_rejects_changed_clock_routing_or_cancellation(shared, change):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    device.clock.now += 3
    before, calls = len(device.writes), []
    cancelled = [False]
    connector.cancelled = lambda: cancelled[0]

    def clock(remaining):
        calls.append(remaining)
        if len(calls) <= 3:
            advance_firmware(device, remaining)
            raise subprocess.TimeoutExpired("clock-query", remaining)
        if change == "wrong-clock":
            raise ValueError("Wrong core clock")
        if change == "changed-routing":
            env.state = replace(env.state, powered=False)
        else:
            cancelled[0] = True

    env.clock = clock
    with pytest.raises((OSError, ValueError)):
        port.read_node_record()
    assert len(calls) == 4 and len(device.writes) == before
    assert port.closed and env.closed and leases.owner is None


@pytest.mark.parametrize("frozen", [False, True])
def test_clock_retries_obey_outer_deadline_and_fixed_attempt_bound(frozen):
    current, queries, pauses = [100.0], [], []

    def clock(remaining):
        queries.append(remaining)
        if not frozen:
            current[0] += remaining
        raise subprocess.TimeoutExpired("clock-query", remaining)

    def pause(seconds):
        pauses.append(seconds)
        if not frozen:
            current[0] += seconds

    with pytest.raises(ClockCheckTimeout):
        scout_managed._check_clock(SimpleNamespace(clock=clock), lambda: 100.3 - current[0],
                                   lambda: False, pause, lambda: current[0])
    assert len(queries) == (6 if frozen else 1)
    assert all(0 < timeout <= .3 for timeout in queries)
    assert all(0 < seconds <= .25 for seconds in pauses)
    assert current[0] == pytest.approx(100.0 if frozen else 100.3)


@pytest.mark.parametrize("cancel_after", [1, 4])
def test_cancel_during_retry_backoff_prevents_another_clock_query(cancel_after):
    current, queries, pauses = [100.0], [], []

    def clock(remaining):
        queries.append(remaining)
        current[0] += remaining
        raise subprocess.TimeoutExpired("clock-query", remaining)

    def pause(seconds):
        pauses.append(seconds)
        current[0] += seconds

    with pytest.raises(TransportError, match="cancelled"):
        scout_managed._check_clock(SimpleNamespace(clock=clock), lambda: .4,
                                   lambda: len(pauses) >= cancel_after, pause, lambda: current[0])
    assert len(queries) == len(pauses) == cancel_after
    assert all(0 < seconds <= .25 for seconds in pauses)


def test_clock_retry_before_record_ack_keeps_original_observation_time(shared):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    received = port.received
    line = native(b"W,6,14,A4:2B:B0:11:22:33,-55,36,5180,3,4,4,1c,54657374", b"@")
    assert device.enqueue(line, uncertainty_ms=20)
    guard, queries, held = port.client.io.before_transaction, [], []

    def slow_clock(remaining):
        queries.append(remaining)
        if len(queries) <= 4:
            advance_firmware(device, remaining)
            raise subprocess.TimeoutExpired("clock-query", remaining)

    def ack_guard():
        if not held and port.client.io._kind == "ACK":
            advance_firmware(device, 2.1)
            held.append(True)
            env.clock = slow_clock
        guard()

    port.client.io.before_transaction = ack_guard
    adjusted, metadata = port.read_node_record()
    assert held and len(queries) == 5 and adjusted.startswith(b"@W,")
    assert metadata["observation_age_lower_ms"] > 4200
    assert metadata["observation_age_upper_ms"] >= metadata["observation_age_lower_ms"]
    assert metadata["observation_age_at_monotonic"] == device.clock()
    assert port.received == received + 1 and port.rejected == 0 and not port.closed
    assert device.lib.qm_sp2_queued() == 0 and leases.mark is None
    port.close()


@pytest.mark.parametrize("change", ["wrong-clock", "changed-routing", "cancel"])
def test_retry_does_not_hide_clock_validation_or_routing_change_or_cancel(shared, change):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    port = connector.open()
    device.clock.now += 3
    writes, calls = len(device.writes), []

    def clock(remaining):
        calls.append(remaining)
        if change == "wrong-clock":
            raise ValueError("Wrong core clock")
        if len(calls) == 1:
            if change == "changed-routing":
                env.state = replace(env.state, powered=False)
            else:
                connector.cancelled = lambda: True
            raise subprocess.TimeoutExpired("clock-query", .4)

    env.clock = clock
    # The connector captures its cancellation callback, just as the UI event
    # callable remains stable while its state changes.
    connector.cancelled = lambda: change == "cancel" and bool(calls)
    with pytest.raises((OSError, ValueError)):
        port.read_node_record()
    assert len(calls) == (2 if change == "changed-routing" else 1)
    assert len(device.writes) == writes and leases.owner is None and env.closed


def test_initial_clock_query_can_retry_before_open_without_touching_uart(shared):
    device, env, leases, connector = connection(shared)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    calls = []

    def clock(remaining):
        calls.append(remaining)
        if len(calls) == 1:
            assert env.opens == 0 and not device.writes
            raise subprocess.TimeoutExpired("clock-query", .4)

    env.clock = clock
    port = connector.open()
    assert len(calls) == 3 and leases.mark is None
    port.close()


@pytest.mark.parametrize("stage", ["before-open", "periodic"])
def test_cancellation_during_successful_clock_query_sends_no_followup_request(shared, stage):
    device, env, leases, connector = connection(shared)
    cancelled = [False]
    connector.cancelled = lambda: cancelled[0]
    port = None if stage == "before-open" else connector.open()
    device.clock.now += 3
    before = len(device.writes)

    def clock(remaining):
        cancelled[0] = True

    env.clock = clock
    if stage == "before-open":
        with pytest.raises(scout_managed.ConnectionCancelled):
            connector.open()
        assert env.opens == 0
    else:
        with pytest.raises(OSError):
            port.read_node_record()
        assert port.closed and env.closed
    assert len(device.writes) == before and leases.owner is None


@pytest.mark.parametrize("periodic", [False, True])
def test_cancel_permits_only_clean_close_at_consumed_frame_boundary(shared, periodic):
    device, env, leases, connector = connection(shared)
    cancelled = [False]
    connector.cancelled = lambda: cancelled[0]
    port = connector.open()
    before = len(device.writes)
    if periodic:
        device.clock.now += 3
    cancelled[0] = True
    port.close()
    assert [Frame.decode(wire).kind for wire in device.writes[before:]] == [Kind.CLOSE]
    assert leases.owner is None and leases.mark is None and env.closed


def test_changed_host_during_close_always_releases_serial_and_owned_lease(shared):
    device, env, leases, connector = connection(shared)
    port = connector.open()
    before = len(device.writes)
    device.clock.now += 3
    env.state = replace(env.state, powered=False)
    port.close()
    assert len(device.writes) == before and leases.owner is None and env.closed
    assert leases.mark == scout_managed.RECOVERY_MARK


def test_explicit_recovery_waits_for_lease_then_verifies_new_identity(shared, tmp_path, monkeypatch):
    from quartermaster.system.power import Rails
    device, env, leases, connector = recoverable(shared)
    power = tmp_path / "power"
    power.write_text("0")
    rails = Rails([power], keep=lambda _: False)
    assert rails.on("gps")
    monkeypatch.setattr(Path, "write_text", lambda *args, **kwargs: pytest.fail("Recovery cannot write power"))
    connector.rails = rails
    monkeypatch.setattr(hardware, "TOP_PORT_POWER", power)
    device.node.running = True
    env.stale = b"\x80stale-tail"
    before, began, original = len(device.writes), device.clock(), device.write

    def write(wire, timeout):
        assert device.clock() - began >= scout_managed.RECOVERY_SECONDS
        assert leases.mark == scout_managed.RECOVERY_MARK
        assert power.read_text() == "1" and "gps" in rails._users[power]
        if len(device.writes) == before:
            assert Frame.decode(wire).kind == Kind.OPEN
            assert Frame.decode(wire).session == 456
            assert not device.lib.qm_sp2_active() and not device.node.running
        return original(wire, timeout)

    device.write = write
    port = connector.open()
    assert port.verified_identity[2] == TWO and port.client.session == 456
    assert leases.mark is None and leases.owner is not None
    assert power.read_text() == "1" and not env.stale
    assert device.node.commands == ["HELLO", "HELLO"]
    device.write = original
    port.close()
    assert leases.mark is None and leases.owner is None and "gps" in rails._users[power]
    assert power.read_text() == "1"


@pytest.mark.parametrize("failure", ["cancel", "busy", "unmarked", "wrong-firmware", "wrong-identity", "no-reply",
                                    "pending-output", "unknown-output"])
def test_recovery_failure_keeps_quarantine_and_releases_only_own_port(shared, failure):
    device, env, leases, connector = recoverable(shared)
    before = len(device.writes)
    if failure == "cancel":
        connector.cancelled = lambda: device.clock() >= 102
    elif failure == "busy":
        leases.owner = "other-owner"
    elif failure == "unmarked":
        leases.mark = None
    elif failure == "wrong-firmware":
        device.node.firmware = "different"
    elif failure == "wrong-identity":
        connector.profile = replace(connector.profile, expected_factory_id="112233445566")
    elif failure == "pending-output":
        env.out_waiting = 4
    elif failure == "unknown-output":
        del env.out_waiting
    else:
        device.change_reply = lambda _: b""
    with pytest.raises((OSError, ValueError, TransportError, AttributeError)):
        connector.open()
    assert leases.mark == (None if failure == "unmarked" else scout_managed.RECOVERY_MARK)
    assert leases.owner == ("other-owner" if failure == "busy" else None)
    if failure in ("busy", "unmarked", "cancel", "pending-output", "unknown-output"):
        assert len(device.writes) == before
    if failure == "cancel":
        assert connector.error == "Scout connection was cancelled"
        assert connector.progress_snapshot()["phase"] == "cancelled"
    else:
        assert "fully off" in connector.error


def test_no_recovery_on_other_platform_or_without_profile(shared):
    device, env, leases, connector = recoverable(shared)
    before = len(device.writes)
    connector.cardputer = False
    with pytest.raises(ValueError):
        connector.open()
    assert len(device.writes) == before and leases.mark == scout_managed.RECOVERY_MARK


def test_manager_recovery_refuses_active_recording_before_any_io(shared):
    device, env, leases, connector = recoverable(shared)
    manager = esp32.NodeManager(allow_scout=True, threads=False, clock=device.clock)
    owner = object()
    manager.attach(owner, lambda *args: None)
    before = len(device.writes)
    with pytest.raises(ValueError, match="Stop and save"):
        manager.connect_scout(connector)
    assert len(device.writes) == before and manager.owner is owner
    assert leases.mark == scout_managed.RECOVERY_MARK


def test_inactive_partial_open_cannot_be_assumed_cleared_by_lease_wait(shared):
    device, env, leases, connector = connection(shared)
    env.out_waiting = 0
    leases.mark = scout_managed.RECOVERY_MARK
    connector.recovery = True
    connector.nonce = lambda: 456
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    # The MCU received a prefix of OPEN but never established an active lease.
    for byte in Frame(Kind.OPEN, 123).encode()[:8]:
        result = device.lib.qm_sp2_feed(byte, device.uptime)
        assert not result.emit
    assert not device.lib.qm_sp2_active()
    with pytest.raises(TransportError):
        connector.open()
    assert [Frame.decode(wire).kind for wire in device.writes] == [Kind.OPEN]
    assert not device.lib.qm_sp2_active() and not device.node.commands
    assert leases.mark == scout_managed.RECOVERY_MARK and leases.owner is None
    assert "fully off" in connector.error


@pytest.mark.parametrize("counter", ["record_sequence", "command_sequence"])
def test_sequence_limit_has_fixed_reason_without_wrap_or_replay(shared, counter):
    device, env, leases, connector = connection(shared)
    port = connector.open()
    setattr(port.client, counter, 65536)
    before = len(device.writes)
    with pytest.raises(OSError):
        if counter == "record_sequence":
            port.read_node_record()
        else:
            port.write(native(b"HELLO"))
    assert len(device.writes) == before and leases.owner is None
    assert leases.mark == scout_managed.RECOVERY_MARK
    assert port.status_snapshot()["failure_reason"] == "session-limit"


@pytest.mark.parametrize("fresh", [False, True])
def test_recovery_never_reuses_last_attempted_session(shared, fresh):
    device, env, leases, connector = recoverable(shared)
    candidates, before = iter([123, 123, 456 if fresh else 123]), len(device.writes)
    connector.nonce = lambda: next(candidates)
    if fresh:
        port = connector.open()
        assert port.client.session == 456 and leases.mark is None
        port.close()
    else:
        with pytest.raises(ValueError, match="fresh session"):
            connector.open()
        assert len(device.writes) == before and leases.mark == scout_managed.RECOVERY_MARK


@pytest.mark.parametrize("delay", [.25, .45])
def test_completed_write_can_use_remaining_frame_budget_without_extra_deadline(delay):
    from types import SimpleNamespace
    now, chunks, budgets = [0.0], [], []
    serial = SimpleNamespace(write_timeout=.2)

    def write(part):
        budgets.append(serial.write_timeout)
        chunks.append(part)
        now[0] += delay if len(chunks) == 1 else .001
        return len(part)

    serial.write = write
    count = scout_managed._write_request(serial, b"x" * 24, .5, lambda: now[0],
                                         pause=lambda seconds: now.__setitem__(0, now[0] + seconds))
    assert count == 24 and len(chunks) == 6 and .25 < now[0] < .5
    assert budgets[0] == .5 and all(0 < left <= .5 for left in budgets)
    assert budgets[-1] < .5 - delay


@pytest.mark.parametrize("fault", ["partial", "timeout", "late-complete"])
def test_failed_write_never_sends_remaining_suffix_or_extends_original_deadline(fault):
    from serial import SerialTimeoutException
    from types import SimpleNamespace
    now, chunks = [0.0], []
    serial = SimpleNamespace(write_timeout=.2)

    def write(part):
        chunks.append(part)
        if fault == "timeout":
            now[0] += serial.write_timeout
            raise SerialTimeoutException("synthetic")
        if fault == "late-complete":
            now[0] += .5
            return len(part)
        return 2

    serial.write = write
    with pytest.raises(TransportError):
        scout_managed._write_request(serial, b"x" * 24, .5, lambda: now[0],
                                     pause=lambda seconds: now.__setitem__(0, now[0] + seconds))
    assert len(chunks) == 1 and now[0] <= .501


@pytest.mark.parametrize("wireless", [False, True])
@pytest.mark.parametrize("end", ["same-drive", "new-drive", "sink-fails", "stop-in-sink"])
def test_continuation_write_failure_preserves_only_completed_current_batches(shared, wireless, end):
    from serial import SerialTimeoutException
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    if wireless:
        manager.set_hub(TWO, True)
        pump(manager, device)
        assert manager.pair()
        pump(manager, device)
        assert manager.admit(AIR1, "Air node")
        pump(manager, device)
    manager.set_ble(AIR1 if wireless else TWO, True)
    got, got_ble, later, owner = [], [], [], object()

    def sink(records, adapter):
        got.extend((record, adapter) for record in records)
        if end == "sink-fails":
            raise OSError("Synthetic sink failure")
        if end == "stop-in-sink":
            manager.detach(owner)

    manager.attach(owner, sink, got_ble.extend)
    pump(manager, device)
    source = device.node.airs[AIR1] if wireless else device.node
    source_id = AIR1 if wireless else TWO
    assert source.wifi("00:11:22:33:44:55", b"accepted", age=0)
    assert source.ble("00:11:22:33:44:77", name=b"accepted", age=0)
    if wireless:
        device.node.tick()
    device.flush()
    buffered = manager.air[AIR1] if wireless else manager.links[TWO]
    for _ in range(20):
        manager.pump()
        if buffered._wifi and buffered._ble:
            break
    assert len(buffered._wifi) == len(buffered._ble) == 1 and not got and not got_ble
    link = manager.links[TWO]
    assert source.wifi("00:11:22:33:44:66", b"incomplete" * 3, age=0)
    if wireless:
        device.node.tick()
    device.flush()
    failed = []

    def interrupt(frame):
        if frame.kind == Kind.POLL and frame.fragment >= 1:
            failed.append(frame)
            if end == "new-drive":
                manager.detach(owner)
                manager.attach(object(), lambda records, adapter: later.extend(records))
            raise SerialTimeoutException("Synthetic continuation write failure")
        return frame.encode()

    device.change_request = interrupt
    for _ in range(20):
        manager.pump()
        if link.closed:
            break
    assert len(failed) == 1 and link.closed and env.closed and leases.owner is None
    assert leases.mark == scout_managed.RECOVERY_MARK and TWO not in manager.links
    assert not later
    assert [record["bssid"] for record, _ in got] == ([] if end == "new-drive" else ["00:11:22:33:44:55"])
    assert [record["address"] for record in got_ble] == (["00:11:22:33:44:77"] if end == "same-drive" else [])
    for record, adapter in got:
        assert record["transport_source"] == source_id and record["transport_hub"] == TWO
        assert adapter["additive"] and record["lag"] >= 0
    before = len(device.writes)
    link.pump()
    link.stop()
    assert len(device.writes) == before
    status = manager.node(TWO)
    assert status["transport"] == scout_managed.TRANSPORT
    assert status["transport_status"]["failure_reason"] == "write-timeout"


def test_four_hour_wrapping_runtime_reaches_wire_record_ceiling_without_replaying(shared):
    device = Device(shared, uptime=0xffffff00)
    client = device.client()
    line = native(b"L,1,x", b"@")
    for sequence in range(1, 65536):
        device.clock.now += .22
        assert device.enqueue(line)
        record = client.read_record()
        assert record.sequence == sequence and record.opaque == line and record.position_unknown
        if sequence % 1000 == 0:
            device.writes.clear()
            device.responses.clear()
    assert device.clock() - 100 > 4 * 3600
    assert client.record_sequence == 65536 and client.status()[2] & 1
    before = len(device.writes)
    with pytest.raises(ProtocolError, match="Record sequence exhausted"):
        client.read_record()
    assert client.io.failed and not client.active and len(device.writes) == before
    assert client.io.failure_reason == "session-limit"


@pytest.mark.parametrize("fault", ["flood", "late-data", "backward", "frozen", "cancel"])
def test_lease_wait_has_fixed_read_iteration_time_and_cancellation_bounds(fault):
    now, calls, reads = [100.0], [], []

    def pause(seconds):
        calls.append(seconds)
        if fault != "frozen":
            now[0] += seconds
        if fault == "backward":
            now[0] -= 1

    def read(size, timeout):
        reads.append((size, timeout))
        if fault == "flood" or fault == "late-data" and now[0] >= 132:
            return b"x" * size
        return b""

    with pytest.raises((TransportError, ValueError)):
        scout_managed._recover_idle(read, lambda: None, lambda: now[0], pause,
                                    lambda: fault == "cancel" and len(calls) == 2)
    assert len(reads) <= 800 and all(size == 32 and timeout == 0 for size, timeout in reads)
    assert all(0 < seconds <= .05 for seconds in calls)


@pytest.mark.parametrize("now,remaining", [(100, 32), (100.01, 32), (131.99, 1), (132, 0),
                                         (135, 0), (99, None), (float("nan"), None), (True, None)])
def test_countdown_reports_remaining_wait_without_advancing_transport(now, remaining):
    connector = scout_managed.ScoutConnector(monotonic=lambda: now)
    connector._waiting(132)
    assert connector.progress_snapshot() == {"phase": "waiting", "remaining_seconds": remaining}


@pytest.mark.parametrize("received_open", [False, True])
def test_unanswered_initial_open_can_recover_in_same_manager(shared, received_open):
    device, env, leases, connector = connection(shared)
    env.out_waiting = 0
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    original_read = env.read
    device.change_request = lambda frame: frame.encode() if received_open else b""
    device.change_reply = lambda frame: b""

    def unanswered(size):
        if env.timeout:
            advance_firmware(device, env.timeout)
        return b""

    env.read = unanswered
    with pytest.raises(TransportError):
        manager.connect_scout(connector)
    assert device.lib.qm_sp2_active() is received_open
    assert leases.mark == scout_managed.RECOVERY_MARK and leases.owner is None and env.closed
    assert not manager.links and not manager._scout_connecting
    assert connector.progress_snapshot()["phase"] == "failed"

    env.read = original_read
    device.change_request = lambda frame: frame.encode()
    device.change_reply = lambda frame: frame.encode()
    connector.recovery, connector.nonce = True, lambda: 456
    before, began, original_write, countdown = len(device.writes), device.clock(), device.write, []

    def pause(seconds):
        countdown.append(connector.progress_snapshot())
        advance_firmware(device, seconds)

    def write(wire, timeout):
        if len(device.writes) == before:
            assert device.clock() - began >= scout_managed.RECOVERY_SECONDS
            assert connector.progress_snapshot() == {"phase": "verifying", "remaining_seconds": None}
            assert Frame.decode(wire).kind == Kind.OPEN and Frame.decode(wire).session == 456
        return original_write(wire, timeout)

    connector.pause, device.write = pause, write
    assert manager.connect_scout(connector) == TWO
    assert countdown[0] == {"phase": "waiting", "remaining_seconds": 32}
    assert countdown[-1]["remaining_seconds"] == 1
    assert all(item["phase"] == "waiting" for item in countdown)
    assert connector.progress_snapshot() == {"phase": "connected", "remaining_seconds": None}
    assert leases.mark is None and not manager._scout_connecting and env.opens == 2
    manager.disconnect_scout()
    assert not manager.links and leases.owner is None


@pytest.mark.parametrize("phase", ["preparing", "waiting", "host-guard", "identity", "identity-record"])
def test_explicit_recovery_cancellation_is_quiet_and_can_retry(shared, monkeypatch, phase):
    device, env, leases, connector = recoverable(shared)
    notes, stop = [], [False]
    monkeypatch.setattr(faults, "note", lambda message: notes.append(message))
    before, began, original_clock, original_read = len(device.writes), device.clock(), env.clock, env.read
    if phase == "preparing":
        def cancel_clock(remaining):
            original_clock(remaining)
            stop[0] = True
        env.clock = cancel_clock
    elif phase == "waiting":
        connector.cancelled = lambda: device.clock() >= began + 1
    elif phase == "host-guard":
        def cancel_read(size):
            if connector.progress_snapshot()["phase"] == "verifying":
                stop[0] = True
            return original_read(size)
        env.read = cancel_read
    elif phase == "identity-record":
        def cancel_reply(frame):
            if frame.kind == Kind.DATA:
                stop[0] = True
            return frame.encode()
        device.change_reply = cancel_reply
    else:
        connector.cancelled = lambda: len(device.writes) >= before + 2
    if phase in ("preparing", "host-guard", "identity-record"):
        connector.cancelled = lambda: stop[0]
    with pytest.raises((TransportError, OSError)):
        connector.open()
    assert notes == [] and env.closed and leases.owner is None
    assert leases.mark == scout_managed.RECOVERY_MARK
    assert connector.error == "Scout connection was cancelled"
    assert connector.progress_snapshot() == {"phase": "cancelled", "remaining_seconds": None}
    if phase not in ("identity", "identity-record"):
        assert len(device.writes) == before
    else:
        assert Frame.decode(device.writes[-1]).kind == Kind.CLOSE
    env.clock, env.read = original_clock, original_read
    device.change_reply = lambda frame: frame.encode()
    connector.cancelled, connector.nonce = lambda: False, lambda: 789
    retry_at = device.clock()
    port = connector.open()
    assert device.clock() - retry_at >= scout_managed.RECOVERY_SECONDS
    assert leases.mark is None and port.verified_identity[2] == TWO and not notes
    port.close()


@pytest.mark.parametrize("failure", ["release", "close"])
def test_cancellation_does_not_hide_real_cleanup_failure(shared, monkeypatch, failure):
    device, env, leases, connector = recoverable(shared)
    notes = []
    monkeypatch.setattr(faults, "note", lambda message: notes.append(message))
    before, began = len(device.writes), device.clock()
    if failure == "release":
        connector.cancelled = lambda: device.clock() >= began + 1
        def failed_close():
            raise OSError("Synthetic release failure")
        env.close = failed_close
    else:
        connector.cancelled = lambda: len(device.writes) >= before + 2
        def fail_close(frame):
            if frame.kind == Kind.CLOSE:
                raise OSError("Synthetic CLOSE failure")
            return frame.encode()
        device.change_request = fail_close
    with pytest.raises((TransportError, OSError)):
        connector.open()
    assert notes == ["Scout GPIO transport"] and leases.owner is None
    assert leases.mark == scout_managed.RECOVERY_MARK
    assert connector.progress_snapshot()["phase"] == "failed"
    assert "fully off" in connector.error and "cancelled" not in connector.error

