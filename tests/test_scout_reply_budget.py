"""A host wakeup allowance never relaxes framing, write safety or GPS age bounds."""

from dataclasses import replace
import threading

import pytest

from quartermaster.nodes.scout_poll import (Cancelled, Client, Exchange, Frame, Kind,
                                           ProtocolError, TransactionTimeout, TransportError)
from quartermaster.nodes.scout_port import AgePolicy, NodePort
from tests import test_scout_poll_host
from tests.test_scout_completion import TimedReply
from tests.test_scout_poll_host import Device, SESSION, native
from tests.test_scout_port import WIFI


shared = test_scout_poll_host.shared
REPLIES = {Kind.POLL: Kind.EMPTY, Kind.ACK: Kind.EMPTY, Kind.STATUS: Kind.STATS,
           Kind.OPEN: Kind.OPENED, Kind.CLOCK: Kind.TIME, Kind.COMMAND: Kind.COMMAND_ACK}


def exchange(io, *, extended=True):
    options = {"reply_timeout": 1.0} if extended else {}
    return Exchange(io.write, io.read, io.clock, **options)


def request(transport, kind=Kind.POLL):
    return transport.transact(Frame(kind, SESSION), {REPLIES[kind]})


def terminal(io, transport):
    writes, calls = len(io.writes), len(io.calls)
    assert transport.failed
    with pytest.raises(TransportError, match="Transport aborted"):
        request(transport)
    assert len(io.writes) == writes and len(io.calls) == calls


@pytest.mark.parametrize("value", [True, False, 0, -.1, .499, 1.001, 2 ** 4096, float("nan"), float("inf"), "1"])
def test_extended_budget_rejects_invalid_or_out_of_bounds_values(value):
    io = TimedReply()
    with pytest.raises(ProtocolError, match="reply timeout"):
        Exchange(io.write, io.read, io.clock, reply_timeout=value)
    assert not io.calls


@pytest.mark.parametrize("kind", [Kind.POLL, Kind.ACK, Kind.STATUS])
@pytest.mark.parametrize("delay", [.501, .676, .999])
def test_established_read_only_or_atomic_ack_reply_tolerates_bounded_host_stall(kind, delay):
    io = TimedReply(wire_delay=delay, completion_delay=0., response=Frame(REPLIES[kind], SESSION).encode())
    transport = exchange(io)
    reply = request(transport, kind)
    assert reply.received_at == delay and reply.roundtrip_seconds == delay
    assert io.calls == [("write", .5), ("read", 32, 1.0), ("read", 1, 0.)]
    assert len(io.writes) == 1 and not transport.failed


def test_generic_exchange_keeps_its_original_half_second_budget():
    io = TimedReply(wire_delay=.676)
    transport = exchange(io, extended=False)
    with pytest.raises(TransactionTimeout, match="reply read"):
        request(transport)
    terminal(io, transport)


@pytest.mark.parametrize("kind", [Kind.OPEN, Kind.CLOCK, Kind.COMMAND])
def test_identity_clock_and_command_reply_budgets_are_not_extended(kind):
    io = TimedReply(wire_delay=.501, response=Frame(REPLIES[kind], SESSION).encode())
    transport = exchange(io)
    with pytest.raises(TransactionTimeout, match="reply read"):
        request(transport, kind)
    assert io.calls[1][-1] == .5
    terminal(io, transport)


@pytest.mark.parametrize("kind", [Kind.POLL, Kind.ACK, Kind.STATUS, Kind.CLOSE])
@pytest.mark.parametrize("fault", ["late", "partial", "interrupted"])
def test_extended_receive_never_extends_or_retries_an_ambiguous_write(kind, fault):
    io = TimedReply()

    def write(wire, timeout):
        assert timeout == .5
        io.write(wire, timeout)
        if fault == "late":
            io.now += .501
            return len(wire)
        if fault == "interrupted":
            raise OSError("synthetic interrupted write")
        return len(wire) - 1

    transport = Exchange(write, io.read, io.clock, reply_timeout=1.0)
    with pytest.raises((TransportError, OSError)):
        transport.transact(Frame(kind, SESSION), {Kind.EMPTY}, no_reply=kind == Kind.CLOSE)
    assert len(io.writes) == 1 and len(io.calls) == 1
    terminal(io, transport)


def test_whole_receive_budget_starts_before_write_not_after_it():
    io = TimedReply(wire_delay=.65)

    def write(wire, timeout):
        io.now += .4
        return io.write(wire, timeout)

    transport = Exchange(write, io.read, io.clock, reply_timeout=1.0)
    with pytest.raises(TransactionTimeout, match="reply read"):
        request(transport)
    assert io.calls[1][-1] == pytest.approx(.6)
    terminal(io, transport)


@pytest.mark.parametrize("delay", [1., 1.001, 30.])
def test_complete_reply_at_or_after_absolute_receive_deadline_is_terminal(delay):
    io = TimedReply(wire_delay=delay)
    transport = exchange(io)
    with pytest.raises(TransactionTimeout, match="reply read"):
        request(transport)
    assert len(io.calls) == 2
    terminal(io, transport)


@pytest.mark.parametrize("fault", ["crc", "session", "kind", "sequence", "fragment", "extra", "surplus"])
def test_delayed_reply_still_requires_exact_current_frame(fault):
    frame = Frame(Kind.EMPTY, SESSION)
    if fault in ("session", "kind", "sequence", "fragment"):
        frame = replace(frame, **{fault: {"session": SESSION - 1, "kind": Kind.TIME,
                                          "sequence": 1, "fragment": 1}[fault]})
    wire = frame.encode()
    if fault == "crc":
        wire = wire[:-1] + bytes([wire[-1] ^ 1])
    if fault == "extra":
        wire += b"x"
    io = TimedReply(wire_delay=.676, response=wire, surplus=b"x" if fault == "surplus" else b"")
    transport = exchange(io)
    with pytest.raises((ProtocolError, TransportError)):
        request(transport)
    terminal(io, transport)


@pytest.mark.parametrize("second_delay,success", [(.3, True), (.501, False)])
def test_split_reply_uses_one_absolute_budget(second_delay, success):
    io = TimedReply(completion_delay=0.)
    raw = Frame(Kind.EMPTY, SESSION).encode()
    chunks = [(.5, raw[:16]), (second_delay, raw[16:])]

    def read(size, timeout):
        io.calls.append(("read", size, timeout))
        if not timeout:
            return b""
        delay, data = chunks.pop(0)
        io.now += delay
        return data

    transport = Exchange(io.write, read, io.clock, reply_timeout=1.)
    if success:
        assert request(transport).received_at == pytest.approx(.8)
        assert not transport.failed
    else:
        with pytest.raises(TransactionTimeout, match="reply read"):
            request(transport)
        terminal(io, transport)
    assert io.calls[2] == ("read", 16, .5)
    assert len(io.writes) == 1


def test_silent_or_incomplete_read_is_terminal_without_waiting_for_a_new_frame():
    io = TimedReply(wire_delay=.3, response=b"")
    transport = exchange(io)
    with pytest.raises(TransportError, match="Empty or invalid read"):
        request(transport)
    assert len(io.calls) == 2
    terminal(io, transport)


@pytest.mark.parametrize("delay,success", [(.099, True), (.1, False), (.101, False)])
def test_post_read_validation_keeps_its_separate_hundred_millisecond_bound(delay, success):
    io = TimedReply(wire_delay=.95, completion_delay=delay)
    transport = exchange(io)
    if success:
        assert request(transport).received_at == .95
    else:
        with pytest.raises(TransactionTimeout, match="surplus check"):
            request(transport)
        terminal(io, transport)


def delayed_client(shared, predicate, *, cancel=None):
    device = Device(shared)
    pending = [True]

    def read(size, timeout):
        current = Frame.decode(device.writes[-1])
        if timeout and pending[0] and predicate(current):
            pending[0] = False
            device.clock.now += .675
            if cancel is not None:
                cancel.set()
        return device.read(size, timeout)

    client = Client(Exchange(device.write, read, device.clock, reply_timeout=1.), SESSION)
    client.open()
    port = NodePort(client, AgePolicy(rate_error_ppm=10000, allow_historical_placement=True), device.clock)
    return device, client, port


def enqueue(device, suffix=b"33"):
    line = native(WIFI.replace(b":33,", b":" + suffix + b","), b"@")
    assert device.enqueue(line, uncertainty_ms=20)
    return line


def test_cpp_delayed_first_fragment_is_rejected_for_position_but_stream_continues(shared):
    device, client, port = delayed_client(shared, lambda f: f.kind == Kind.POLL and f.fragment == 0)
    enqueue(device)
    assert port.read_node_record() == (b"", None)
    assert port.rejected == 1 and port.last_rejection == "Clock roundtrip is too uncertain"
    assert client.record_sequence == 2 and client.active and not client.io.failed and not port.closed
    assert not device.lib.qm_sp2_queued()
    enqueue(device, b"34")
    line, metadata = port.read_node_record()
    assert b"A4:2B:B0:11:22:34" in line and not metadata["position_unknown"]
    assert port.rejected == 1 and client.record_sequence == 3
    assert [Frame.decode(w).kind for w in device.writes].count(Kind.ACK) == 2
    port.close()


def test_cpp_delayed_later_fragment_keeps_real_age_and_does_not_replay_ack(shared):
    device, client, port = delayed_client(shared, lambda f: f.kind == Kind.POLL and f.fragment == 1)
    enqueue(device)
    line, metadata = port.read_node_record()
    assert line and not metadata["position_unknown"]
    assert metadata["observation_age_upper_ms"] >= 775
    assert client.active and not client.io.failed and port.rejected == 0
    assert [Frame.decode(w).kind for w in device.writes].count(Kind.ACK) == 1
    port.close()


def test_cpp_delayed_ack_prefetch_does_not_relabel_next_record_as_fresh(shared):
    device, client, port = delayed_client(shared, lambda f: f.kind == Kind.ACK)
    enqueue(device)
    enqueue(device, b"34")
    line, metadata = port.read_node_record()
    assert b"A4:2B:B0:11:22:33" in line and not metadata["position_unknown"]
    assert metadata["observation_age_upper_ms"] >= 775
    assert port.read_node_record() == (b"", None)
    assert port.rejected == 1 and port.last_rejection == "Clock roundtrip is too uncertain"
    enqueue(device, b"35")
    line, metadata = port.read_node_record()
    assert b"A4:2B:B0:11:22:35" in line and not metadata["position_unknown"]
    assert [Frame.decode(w).kind for w in device.writes].count(Kind.ACK) == 3
    assert client.active and not client.io.failed
    port.close()


def test_cpp_cancellation_waits_only_for_consumed_frame_and_allows_silent_close(shared):
    cancel = threading.Event()
    device, client, port = delayed_client(shared, lambda f: f.kind == Kind.POLL, cancel=cancel)
    enqueue(device)
    with pytest.raises(Cancelled):
        client.read_record(cancel=cancel)
    assert client.cancelled and not client.io.failed
    client.close()
    assert [Frame.decode(w).kind for w in device.writes] == [Kind.OPEN, Kind.POLL, Kind.CLOSE]
    assert not device.lib.qm_sp2_active()
    port.close()


def test_reviewed_connector_opts_in_but_preserves_half_second_physical_read_wait(shared):
    from tests.test_scout_managed import connection
    device, env, leases, connector = connection(shared)
    port = connector.open()
    assert port.client.io.timeout == .5 and port.client.io.reply_timeout == 1.
    budgets, delayed = [], [False]
    original = env.read

    def read(size):
        budgets.append(env.timeout)
        if env.timeout and not delayed[0]:
            delayed[0] = True
            device.clock.now += .675
        return original(size)

    env.read = read
    port.read_node_record()
    assert delayed[0] and budgets and all(0 <= budget <= .5 for budget in budgets)
    assert port.client.active and not port.client.io.failed and leases.owner is not None
    port.close()
    assert env.closed and leases.owner is None
