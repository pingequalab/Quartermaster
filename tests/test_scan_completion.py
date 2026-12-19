"""Exclusive scan completion uses the intended interface and a bounded event stream."""

from collections import deque
import errno
import socket
import struct

import pytest

from tests.test_radiod import radiod


FAMILY = 47
GROUP = 13


def attribute(kind, value):
    return radiod.Nl80211._attr(kind, value)


def message(kind, body, seq=0):
    raw = struct.pack("IHHII", 16 + len(body), kind, 0, seq, 0) + body
    return raw + b"\0" * (-len(raw) % 4)


def family_reply(*, group=b"scan\0", seq=1):
    nested = attribute(1, group) + attribute(2, struct.pack("I", GROUP))
    fields = attribute(radiod.CTRL_ATTR_FAMILY_ID, struct.pack("H", FAMILY))
    fields += attribute(7 | 0x8000, attribute(1 | 0x8000, nested))
    return message(radiod.GENL_ID_CTRL, struct.pack("BBH", 1, 1, 0) + fields, seq)


def terminal(ifindex, command=34, family=FAMILY):
    fields = attribute(radiod.NL80211_ATTR_IFINDEX, struct.pack("I", ifindex))
    return message(family, struct.pack("BBH", command, 1, 0) + fields)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class EventSocket:
    def __init__(self, clock, packets=()):
        self.clock = clock
        self.packets = deque(packets)
        self.bound = self.sent = self.membership = None
        self.timeout = None
        self.closed = False
        self.reads = 0
        self.step = 0.0

    def bind(self, address):
        self.bound = address

    def settimeout(self, timeout):
        self.timeout = timeout

    def setsockopt(self, level, option, value):
        self.membership = level, option, value

    def send(self, value):
        self.sent = value

    def recvmsg(self, limit):
        assert limit == 65536
        self.reads += 1
        self.clock.now += self.step
        if not self.packets:
            if self.timeout == 0:
                raise BlockingIOError
            self.clock.now += self.timeout or 1.0
            raise socket.timeout
        value = self.packets.popleft()
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, tuple) else (value, [], 0, (0, 0))

    def close(self):
        self.closed = True


def collector(packets=()):
    clock = Clock()
    sock = EventSocket(clock, [family_reply(), *packets])
    opened = radiod.ScanCompletion(make_socket=lambda *args: sock, clock=clock)
    return opened, sock, clock


def test_listener_subscribes_before_constructor_returns_and_masks_nested_attributes():
    opened, sock, _ = collector()
    assert sock.bound == (0, 0)
    assert sock.membership == (270, 1, struct.pack("I", GROUP))
    assert opened.family == FAMILY
    assert struct.unpack_from("IHHII", sock.sent)[1:4] == (radiod.GENL_ID_CTRL, radiod.NLM_F_REQUEST, 1)
    opened.close()
    assert sock.closed


def test_family_resolution_ignores_unrelated_sequence():
    clock = Clock()
    sock = EventSocket(clock, [family_reply(seq=29), family_reply()])
    opened = radiod.ScanCompletion(make_socket=lambda *args: sock, clock=clock)
    assert opened.family == FAMILY and sock.reads == 2


@pytest.mark.parametrize("body", [b"", b"\0", struct.pack("i", -errno.ENOENT)])
def test_failed_family_resolution_closes_socket(body):
    clock = Clock()
    sock = EventSocket(clock, [message(radiod.NLMSG_ERROR, body, 1)])
    with pytest.raises(OSError):
        radiod.ScanCompletion(make_socket=lambda *args: sock, clock=clock)
    assert sock.closed


@pytest.mark.parametrize("packet", [b"x" * 15, struct.pack("IHHII", 0, 47, 0, 0, 0),
                                   struct.pack("IHHII", 20, 47, 0, 0, 0)])
def test_invalid_message_lengths_fail_without_advancing_forever(packet):
    with pytest.raises(OSError) as caught:
        list(radiod.ScanCompletion.messages(packet))
    assert caught.value.errno == errno.EPROTO


@pytest.mark.parametrize("raw", [b"x", struct.pack("HH", 0, 3), struct.pack("HH", 3, 3),
                                struct.pack("HH", 8, 3)])
def test_invalid_attribute_lengths_fail_without_advancing_forever(raw):
    with pytest.raises(OSError) as caught:
        list(radiod.ScanCompletion.attributes(raw))
    assert caught.value.errno == errno.EPROTO


def test_multiple_aligned_messages_and_attributes_are_preserved():
    packets = message(99, b"a", 4) + message(100, b"bc", 5)
    assert list(radiod.ScanCompletion.messages(packets)) == [(99, 4, b"a"), (100, 5, b"bc")]
    fields = attribute(0x8003, b"a") + attribute(0x4004, b"bc")
    assert list(radiod.ScanCompletion.attributes(fields)) == [(3, b"a"), (4, b"bc")]


def test_only_requested_interface_completion_finishes_wait():
    opened, sock, _ = collector([terminal(8), terminal(7, command=33), terminal(7, family=99), terminal(7)])
    assert opened.wait(7, 2) is True
    assert sock.reads == 5


def test_unrelated_abort_does_not_abort_requested_interface():
    opened, _, _ = collector([terminal(8, 35) + terminal(7)])
    assert opened.wait(7, 2) is True


def test_requested_interface_abort_is_not_success():
    opened, _, _ = collector([terminal(7, 35)])
    assert opened.wait(7, 2) is False


def test_missing_or_short_interface_attribute_cannot_complete_wait():
    body = struct.pack("BBH", 34, 1, 0) + attribute(radiod.NL80211_ATTR_IFINDEX, b"\7")
    opened, _, _ = collector([message(FAMILY, body), message(FAMILY, struct.pack("BBH", 34, 1, 0))])
    with pytest.raises(OSError) as caught:
        opened.wait(7, 2)
    assert caught.value.errno == errno.ETIMEDOUT


@pytest.mark.parametrize("packet", [(b"", [], 0, (0, 0)),
                                   (terminal(7), [], socket.MSG_TRUNC, (0, 0)),
                                   message(4, b""), message(radiod.NLMSG_ERROR, struct.pack("i", -errno.ENOBUFS))])
def test_lost_or_truncated_events_never_count_as_completed_scan(packet):
    opened, _, _ = collector([packet])
    with pytest.raises(OSError) as caught:
        opened.wait(7, 2)
    assert caught.value.errno == errno.ENOBUFS


def test_unrelated_event_storm_cannot_extend_deadline():
    opened, sock, clock = collector([terminal(99)] * 100)
    sock.step = .25
    with pytest.raises(OSError) as caught:
        opened.wait(7, 1)
    assert caught.value.errno == errno.ETIMEDOUT
    assert clock.now == 1 and len(sock.packets) == 96


def test_discard_removes_old_terminal_events_before_next_trigger():
    opened, sock, _ = collector([terminal(7), terminal(8, 35)])
    opened.discard()
    assert not sock.packets and sock.timeout == 1
    with pytest.raises(OSError) as caught:
        opened.wait(7, 1)
    assert caught.value.errno == errno.ETIMEDOUT


def test_discard_bounds_non_settling_stream_and_restores_timeout():
    opened, sock, _ = collector([terminal(8)] * 100)
    with pytest.raises(OSError) as caught:
        opened.discard()
    assert caught.value.errno == errno.ENOBUFS
    assert len(sock.packets) == 68 and sock.timeout == 1
