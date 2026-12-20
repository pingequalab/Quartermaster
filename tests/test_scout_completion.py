"""Offline physical-read and bounded host-completion timing regressions."""
from dataclasses import replace

import pytest

from quartermaster.nodes.scout_poll import (ClockSample, Exchange, Frame, Kind,
                                           ProtocolError, TransactionTimeout, TransportError)
from quartermaster.nodes.scout_port import AgePolicy, translate
from tests.test_scout_port import fixture as age_fixture

SESSION = 0x12345678


class TimedReply:
    def __init__(self, *, wire_delay=.456, completion_delay=.057, surplus=b"", response=None, start=0.):
        self.now = start
        self.wire_delay, self.completion_delay = wire_delay, completion_delay
        self.response = response if response is not None else Frame(Kind.EMPTY, SESSION).encode()
        self.surplus = surplus
        self.calls, self.writes = [], []

    def clock(self):
        return self.now

    def write(self, wire, timeout):
        self.writes.append(wire)
        self.calls.append(("write", timeout))
        return len(wire)

    def read(self, size, timeout):
        self.calls.append(("read", size, timeout))
        self.now += self.wire_delay if timeout else self.completion_delay
        return self.response if timeout else self.surplus

    def exchange(self):
        return Exchange(self.write, self.read, self.clock)


def poll(transport):
    return transport.transact(Frame(Kind.POLL, SESSION), {Kind.EMPTY})


def assert_terminal(transport, io):
    assert transport.failed and len(io.writes) == 1
    with pytest.raises(TransportError, match="Transport aborted"):
        poll(transport)
    assert len(io.writes) == 1


@pytest.mark.parametrize("wire_delay,completion_delay", [(.456, .02), (.456, .057), (.499, .099)])
def test_timely_full_reply_survives_bounded_nonblocking_completion_delay(wire_delay, completion_delay):
    io = TimedReply(wire_delay=wire_delay, completion_delay=completion_delay)
    transport = io.exchange()
    reply = poll(transport)
    assert reply.received_at == wire_delay
    assert reply.roundtrip_seconds == wire_delay
    assert io.now == pytest.approx(wire_delay + completion_delay)
    assert io.calls == [("write", .5), ("read", 32, .5), ("read", 1, 0.)]
    assert not transport.failed


@pytest.mark.parametrize("delay", [.5, .501])
def test_late_full_read_gets_no_completion_allowance(delay):
    io = TimedReply(wire_delay=delay, completion_delay=0.)
    transport = io.exchange()
    with pytest.raises(TransactionTimeout, match="reply read"):
        poll(transport)
    assert len(io.calls) == 2
    assert_terminal(transport, io)


def test_pause_before_successful_full_read_deadline_check_is_still_terminal():
    io = TimedReply()
    samples = 0

    def clock():
        nonlocal samples
        if io.now:
            samples += 1
            return .456 if samples == 1 else .513
        return io.now

    transport = Exchange(io.write, io.read, clock)
    with pytest.raises(TransactionTimeout, match=r"reply read.*31/31.*31B at 456ms"):
        poll(transport)
    assert len(io.calls) == 2
    assert_terminal(transport, io)


@pytest.mark.parametrize("surplus", [b"x", None, bytearray()])
def test_completion_allowance_still_requires_empty_bytes_surplus(surplus):
    io = TimedReply(surplus=surplus)
    transport = io.exchange()
    with pytest.raises(TransportError, match="Unexpected bytes"):
        poll(transport)
    assert_terminal(transport, io)


@pytest.mark.parametrize("fault", ["crc", "session", "kind", "sequence", "fragment", "extra"])
def test_completion_allowance_never_admits_invalid_complete_reply(fault):
    frame = Frame(Kind.EMPTY, SESSION)
    if fault in ("session", "kind", "sequence", "fragment"):
        frame = replace(frame, **{fault: {"session": SESSION + 1, "kind": Kind.TIME,
                                          "sequence": 1, "fragment": 1}[fault]})
    wire = frame.encode()
    if fault == "crc":
        wire = wire[:-1] + bytes((wire[-1] ^ 1,))
    elif fault == "extra":
        wire += b"x"
    io = TimedReply(response=wire)
    transport = io.exchange()
    with pytest.raises((ProtocolError, TransportError)):
        poll(transport)
    assert_terminal(transport, io)


def test_partial_reply_does_not_receive_a_fresh_deadline():
    io = TimedReply(wire_delay=.3, response=Frame(Kind.EMPTY, SESSION).encode()[:16])
    transport = io.exchange()
    with pytest.raises(TransactionTimeout, match="reply read"):
        poll(transport)
    assert all(call[-1] > 0 for call in io.calls if call[0] == "read")
    assert_terminal(transport, io)


@pytest.mark.parametrize("wire_delay,surplus_delay,decode_delay",
                         [(.456, .101, 0.), (.456, 0., .101), (.456, .06, .05), (0., .1, 0.)])
def test_completion_has_one_bounded_budget_for_surplus_and_validation(monkeypatch, wire_delay, surplus_delay, decode_delay):
    io = TimedReply(wire_delay=wire_delay, completion_delay=surplus_delay)
    decode = Frame.decode

    def delayed_decode(wire):
        io.now += decode_delay
        return decode(wire)

    monkeypatch.setattr(Frame, "decode", staticmethod(delayed_decode))
    transport = io.exchange()
    with pytest.raises(TransactionTimeout, match="surplus check|reply validation"):
        poll(transport)
    assert_terminal(transport, io)


def test_completion_clock_must_remain_monotonic():
    io = TimedReply(completion_delay=-.01)
    transport = io.exchange()
    with pytest.raises(ProtocolError, match="backwards"):
        poll(transport)
    assert_terminal(transport, io)


def test_delayed_validation_cannot_make_delivered_observation_younger():
    record, anchor, _ = age_fixture()
    policy = AgePolicy(rate_error_ppm=10000, allow_historical_placement=True)
    converted = []
    for delay in (0., .057):
        io = TimedReply(completion_delay=delay, start=record.first_request_at)
        reply = poll(io.exchange())
        sample = ClockSample(1800, reply.sent_at, reply.received_at, 0, 0)
        received = replace(record, clock=sample, first_reply_at=reply.received_at,
                           last_fragment_at=io.now + .01, acknowledged_at=io.now + .02)
        converted.append(translate(received, io.now + .03, anchor, policy))
        assert sample.received_at - sample.sent_at == pytest.approx(.456)
    before, after = converted
    assert after.observation_age_lower_ms >= before.observation_age_lower_ms + 56
    assert after.observation_age_upper_ms >= before.observation_age_upper_ms + 56
    assert after.uncertainty_ms == pytest.approx(before.uncertainty_ms, abs=1)
    assert not before.position_unknown and not after.position_unknown
