"""Scout writes keep one deadline and never replay an ambiguous burst."""

import errno
import os
import sys
import threading
import time

import pytest

from quartermaster.nodes import scout_managed
from quartermaster.nodes.scout_poll import Exchange, Frame, Kind, TransportError, WriteTimeout


REQUEST = bytes(range(24))
FD = 73


class Clock:
    def __init__(self):
        self.now = 10.0
        self.pauses = []

    def __call__(self):
        return self.now

    def pause(self, seconds):
        self.pauses.append(seconds)
        self.now += seconds


def request(clock, serial=None):
    # object() has no serial settings: the descriptor path must not use them.
    return scout_managed._write_request(serial or object(), REQUEST, .5, clock, clock.pause, fd=FD)


def test_descriptor_writes_exact_bursts_without_serial_settings_or_post_write_wait(monkeypatch):
    clock, parts = Clock(), []

    def write(fd, part):
        assert fd == FD
        parts.append(part)
        return len(part)

    monkeypatch.setattr(scout_managed.os, "write", write)
    monkeypatch.setattr(scout_managed.select, "select", lambda *args: pytest.fail("Full writes need no readiness wait"))
    assert request(clock) == len(REQUEST)
    assert parts == [REQUEST[offset:offset + 4] for offset in range(0, 24, 4)]
    assert clock.pauses == [.001] * 5


def test_eagain_wait_retries_only_the_unaccepted_burst_with_remaining_budget(monkeypatch):
    clock, parts, budgets = Clock(), [], []

    def write(fd, part):
        parts.append(part)
        if len(parts) == 2:
            clock.now += .1
            raise BlockingIOError(errno.EAGAIN, "busy")
        return len(part)

    def ready(readers, writers, errors, timeout):
        assert (readers, writers, errors) == ([], [FD], [])
        budgets.append(timeout)
        clock.now += .1
        return [], [FD], []

    monkeypatch.setattr(scout_managed.os, "write", write)
    monkeypatch.setattr(scout_managed.select, "select", ready)
    assert request(clock) == 24
    assert parts == [REQUEST[:4], REQUEST[4:8], REQUEST[4:8],
                     REQUEST[8:12], REQUEST[12:16], REQUEST[16:20], REQUEST[20:24]]
    assert budgets == pytest.approx([.399])
    assert clock.pauses == [.001] * 5


@pytest.mark.parametrize("count", [0, 1, 3, 5, None, True, "private request content"])
def test_zero_partial_or_invalid_return_is_terminal_without_a_suffix(monkeypatch, count):
    clock, parts = Clock(), []

    def write(fd, part):
        parts.append(part)
        return count

    monkeypatch.setattr(scout_managed.os, "write", write)
    monkeypatch.setattr(scout_managed.select, "select", lambda *args: pytest.fail("Partial writes cannot be retried"))
    with pytest.raises(TransportError, match="Incomplete Scout request burst") as failure:
        request(clock)
    assert parts == [REQUEST[:4]] and not clock.pauses
    expected = str(count) if type(count) is int and 0 <= count <= 4 else "unknown"
    assert "current_accepted_bytes=" + expected in str(failure.value)
    assert "private request content" not in str(failure.value)


@pytest.mark.parametrize("number", [errno.EIO, errno.EINTR, errno.EBADF])
def test_other_write_errors_are_terminal_with_unknown_acceptance(monkeypatch, number):
    clock, parts = Clock(), []

    def write(fd, part):
        parts.append(part)
        if len(parts) == 2:
            clock.now += .05
            raise OSError(number, "synthetic")
        return len(part)

    monkeypatch.setattr(scout_managed.os, "write", write)
    monkeypatch.setattr(scout_managed.select, "select", lambda *args: pytest.fail("Only EAGAIN permits waiting"))
    with pytest.raises(TransportError, match="write interrupted") as failure:
        request(clock)
    report = str(failure.value)
    assert len(parts) == 2
    assert "burst=2, confirmed_prior_bytes=4, current_accepted_bytes=unknown" in report
    assert "write_ms=50" in report and "ready_waits=0" in report


def test_late_complete_write_reports_returned_bytes_but_never_sends_next_burst(monkeypatch):
    clock, parts = Clock(), []

    def write(fd, part):
        parts.append(part)
        if len(parts) == 2:
            clock.now += .5
        return len(part)

    monkeypatch.setattr(scout_managed.os, "write", write)
    with pytest.raises(WriteTimeout, match="timed out during write") as failure:
        request(clock)
    report = str(failure.value)
    assert len(parts) == 2
    assert "burst=2, confirmed_prior_bytes=4, current_accepted_bytes=4" in report
    assert "elapsed_ms=501, write_ms=500, remaining_before_write_ms=499" in report


@pytest.mark.parametrize("readiness", ["timeout", "late-ready", "error"])
def test_readiness_failure_never_resubmits_a_burst(monkeypatch, readiness):
    clock, writes, waits = Clock(), [], []

    def write(fd, part):
        writes.append(part)
        raise BlockingIOError(errno.EWOULDBLOCK, "busy")

    def ready(readers, writers, errors, timeout):
        waits.append(timeout)
        if readiness == "error":
            raise OSError(errno.EIO, "synthetic readiness failure")
        clock.now += timeout
        return ([], [FD], []) if readiness == "late-ready" else ([], [], [])

    monkeypatch.setattr(scout_managed.os, "write", write)
    monkeypatch.setattr(scout_managed.select, "select", ready)
    with pytest.raises(TransportError) as failure:
        request(clock)
    assert len(writes) == len(waits) == 1 and not clock.pauses
    assert "current_accepted_bytes=0" in str(failure.value)


def test_spurious_readiness_with_a_frozen_clock_has_a_fixed_retry_bound(monkeypatch):
    clock, writes, waits = Clock(), [], []

    def write(fd, part):
        writes.append(part)
        raise BlockingIOError(errno.EAGAIN, "busy")

    def ready(readers, writers, errors, timeout):
        waits.append(timeout)
        return [], [FD], []

    monkeypatch.setattr(scout_managed.os, "write", write)
    monkeypatch.setattr(scout_managed.select, "select", ready)
    with pytest.raises(TransportError, match="readiness retry limit"):
        request(clock)
    assert len(waits) == scout_managed.WRITE_READY_WAITS
    assert len(writes) == len(waits) + 1
    assert all(part == REQUEST[:4] for part in writes) and not clock.pauses


def test_expiry_while_pacing_prevents_another_write(monkeypatch):
    clock, writes = Clock(), []

    def write(fd, part):
        writes.append(part)
        return len(part)

    def delayed_pause(seconds):
        clock.now += .5

    monkeypatch.setattr(scout_managed.os, "write", write)
    with pytest.raises(WriteTimeout, match="before write"):
        scout_managed._write_request(object(), REQUEST, .5, clock, delayed_pause, fd=FD)
    assert writes == [REQUEST[:4]]


def test_fallback_timeout_setter_cannot_start_a_write_after_the_deadline():
    clock = Clock()

    class DelayedSettings:
        @property
        def write_timeout(self):
            return .2

        @write_timeout.setter
        def write_timeout(self, value):
            clock.now += .5

        def write(self, part):
            pytest.fail("Expired settings operation must not be followed by a write")

    with pytest.raises(WriteTimeout, match="before write") as failure:
        scout_managed._write_request(DelayedSettings(), REQUEST, .5, clock, clock.pause)
    assert "current_accepted_bytes=0" in str(failure.value)


def test_write_failure_keeps_exchange_terminal_without_ack_replay_or_cleanup(monkeypatch):
    clock, writes = Clock(), []

    def write(fd, part):
        writes.append(part)
        return 2

    monkeypatch.setattr(scout_managed.os, "write", write)
    exchange = Exchange(lambda data, timeout: scout_managed._write_request(
        object(), data, timeout, clock, clock.pause, fd=FD),
        lambda *args: pytest.fail("An incomplete request must not start reading"), clock)
    ack = Frame(Kind.ACK, 1, 1, 0)
    with pytest.raises(TransportError, match="Incomplete Scout request burst"):
        exchange.transact(ack, {Kind.EMPTY})
    assert exchange.failed and exchange.failure_reason == "write-interrupted"
    for frame in (ack, Frame(Kind.CLOSE, 1)):
        with pytest.raises(TransportError, match="Transport aborted"):
            exchange.transact(frame, set(), no_reply=True)
    assert len(writes) == 1


@pytest.mark.skipif(sys.platform != "linux", reason="Linux nonblocking descriptor integration")
def test_real_nonblocking_pipe_preserves_bytes_after_backpressure(monkeypatch):
    reader, writer = os.pipe()
    os.set_blocking(writer, False)
    filled = 0
    begin = threading.Event()
    drained = []
    original_select = scout_managed.select.select

    def ready(readers, writers, errors, timeout):
        begin.set()
        return original_select(readers, writers, errors, timeout)

    def drain():
        if not begin.wait(2):
            return
        left = filled
        while left:
            chunk = os.read(reader, min(4096, left))
            if not chunk:
                return
            left -= len(chunk)
        drained.append(filled)

    worker = None
    try:
        while True:
            try:
                filled += os.write(writer, b"x" * 4096)
            except BlockingIOError:
                break
        monkeypatch.setattr(scout_managed.select, "select", ready)
        worker = threading.Thread(target=drain, daemon=True)
        worker.start()
        assert scout_managed._write_request(object(), REQUEST, .5, time.monotonic, fd=writer) == 24
        worker.join(2)
        assert not worker.is_alive() and drained == [filled]
        assert os.read(reader, 24) == REQUEST
    finally:
        begin.set()
        os.close(writer)
        if worker is not None:
            worker.join(2)
        os.close(reader)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux raw PTY integration")
def test_real_nonblocking_raw_pty_needs_no_post_write_readiness_wait(monkeypatch):
    import pty
    import tty

    master, slave = pty.openpty()
    original_select = scout_managed.select.select
    try:
        tty.setraw(slave)
        os.set_blocking(slave, False)
        os.set_blocking(master, False)
        monkeypatch.setattr(scout_managed.select, "select", lambda *args: pytest.fail("Full PTY writes need no wait"))
        assert scout_managed._write_request(object(), REQUEST, .5, time.monotonic, fd=slave) == 24
        received = bytearray()
        deadline = time.monotonic() + 2
        while len(received) < len(REQUEST):
            remaining = deadline - time.monotonic()
            assert remaining > 0 and original_select([master], [], [], remaining)[0]
            received.extend(os.read(master, len(REQUEST) - len(received)))
        assert received == REQUEST
    finally:
        os.close(slave)
        os.close(master)
