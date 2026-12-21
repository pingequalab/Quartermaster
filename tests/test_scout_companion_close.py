"""Expected close versus real interruption, without GPIO or radio access."""

import signal
import subprocess
import threading

import pytest

from quartermaster.nodes import esp32, scout_companion_transport as transport
from tests.test_scout_companion_transport import FakeProcess, fake_worker, port_without_reader


class ExitProcess(FakeProcess):
    def __init__(self, code=0):
        super().__init__()
        self.code = code
        self.waiting, self.release = threading.Event(), threading.Event()
        self.release.set()

    def poll(self):
        return self.code if self.dead else None

    def wait(self, timeout):
        self.waiting.set()
        if not self.release.wait(timeout):
            raise subprocess.TimeoutExpired("fixture", timeout)
        return self.code


class Available:
    def __init__(self):
        self.event, self.waiting = threading.Event(), threading.Event()

    def wait(self, _timeout):
        self.waiting.set()
        assert self.event.wait(2), "The close fixture did not wake its blocked read"

    def set(self):
        self.event.set()

    def clear(self):
        self.event.clear()


@pytest.mark.parametrize("code", [0, 1, 125, -signal.SIGTERM])
def test_stop_while_pump_reads_suppresses_only_confirmed_clean_close(monkeypatch, code):
    with monkeypatch.context() as setup:
        port = port_without_reader(setup)
    port.process = process = ExitProcess(code)
    process.release.clear()
    port._available = available = Available()
    link = esp32.NodeLink("/synthetic-companion", port)
    link.transport = transport.TRANSPORT
    reports, failures = [], []
    monkeypatch.setattr(esp32.faults, "note", reports.append)

    def run(action):
        try:
            action()
        except BaseException as error:
            failures.append(error)

    reader = threading.Thread(target=run, args=(link.pump,))
    closer = threading.Thread(target=run, args=(link.stop,))
    reader.start()
    try:
        assert available.waiting.wait(2)
        closer.start()
        assert process.waiting.wait(2)
        assert not port.closed_by_host
        assert reader.is_alive()  # Closed flag alone must not be a cancellation receipt.
    finally:
        process.release.set()
        reader.join(3)
        if closer.ident is not None:
            closer.join(3)
    assert not reader.is_alive() and not closer.is_alive() and not failures
    assert port.closed_by_host is (code == 0)
    assert reports == ([] if code == 0 else ["Scout Companion transport"])
    assert process.terminated == 1 and link.closed


@pytest.mark.parametrize("flag,value", [("forced_kill", True), ("restoration_failed", True),
                                       ("cleanup_confirmed", False)])
def test_unsafe_process_shutdown_is_not_a_clean_close(monkeypatch, flag, value):
    port = port_without_reader(monkeypatch)
    setattr(port.process, flag, value)
    port.close()
    assert not port.closed_by_host and port.failure_reason == "close-interrupted"
    with pytest.raises(OSError) as error:
        port.read_node_record()
    assert not isinstance(error.value, transport.ClosedByHost)


@pytest.mark.parametrize("reason", ["reply-interrupted", "write-interrupted"])
def test_existing_transport_failure_wins_over_later_requested_close(monkeypatch, reason):
    port = port_without_reader(monkeypatch)
    port.failure_reason = reason
    port.close()
    assert not port.closed_by_host and port.failure_reason == reason
    with pytest.raises(OSError) as error:
        port.read_node_record()
    assert not isinstance(error.value, transport.ClosedByHost)


def test_already_exited_worker_cannot_be_reclassified_as_host_close(monkeypatch):
    port = port_without_reader(monkeypatch)
    port.process.dead = True
    port.close()
    assert not port.closed_by_host and port.process.terminated == 0
    with pytest.raises(OSError) as error:
        port.read_node_record()
    assert not isinstance(error.value, transport.ClosedByHost)


def test_late_concurrent_write_failure_revokes_clean_close_receipt(monkeypatch):
    port = port_without_reader(monkeypatch)
    port.close()
    assert port.closed_by_host
    port.failure_reason = "write-interrupted"
    assert not port.closed_by_host
    with pytest.raises(OSError) as error:
        port.read_node_record()
    assert not isinstance(error.value, transport.ClosedByHost)


def test_forced_kill_path_cannot_report_clean_cancellation(monkeypatch):
    port = port_without_reader(monkeypatch)
    waits, kills = [], []

    def wait(timeout):
        waits.append(timeout)
        if len(waits) == 1:
            raise subprocess.TimeoutExpired("fixture", timeout)
        return 0

    monkeypatch.setattr(port.process, "wait", wait)
    monkeypatch.setattr(port.process, "kill", lambda: kills.append(True), raising=False)
    port.close()
    assert waits == [2, 2] and kills == [True]
    assert not port.closed_by_host and port.failure_reason == "close-interrupted"


def test_generic_read_error_is_reported_even_if_host_close_was_requested(monkeypatch):
    port = port_without_reader(monkeypatch)
    link = esp32.NodeLink("/synthetic-companion", port)
    link.transport = transport.TRANSPORT
    reports = []
    monkeypatch.setattr(esp32.faults, "note", reports.append)

    def interrupted():
        link._ending = ""
        raise OSError("actual read failure")

    monkeypatch.setattr(port, "read_node_record", interrupted)
    assert not link.pump()
    assert reports == ["Scout Companion transport"] and link.error == esp32.SCOUT_INTERRUPTED


def test_typed_cancellation_without_a_link_stop_request_is_still_reported(monkeypatch):
    port = port_without_reader(monkeypatch)
    port.close()
    link = esp32.NodeLink("/synthetic-companion", port)
    link.transport = transport.TRANSPORT
    reports = []
    monkeypatch.setattr(esp32.faults, "note", reports.append)
    assert not link.pump()
    assert reports == ["Scout Companion transport"] and link.error == esp32.SCOUT_INTERRUPTED


@pytest.mark.parametrize("cleanup_failure", [None, "pins", "lock"])
def test_worker_intentional_signal_returns_only_after_owned_cleanup(monkeypatch, cleanup_failure):
    calls, output = fake_worker(monkeypatch)
    handlers = {}
    monkeypatch.setattr(signal, "signal", lambda number, handler: handlers.update({number: handler}))

    def stop_at_read(*_args):
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(transport.os, "read", stop_at_read)
    if cleanup_failure == "pins":
        original = transport._PinOwner.close

        def failed_cleanup(owner):
            original(owner)
            raise OSError("synthetic cleanup failure")

        monkeypatch.setattr(transport._PinOwner, "close", failed_cleanup)
    if cleanup_failure == "lock":
        def failed_lock_close(_fd):
            raise OSError("synthetic cleanup failure")

        monkeypatch.setattr(transport.os, "close", failed_lock_close)
    if cleanup_failure is not None:
        with pytest.raises(OSError, match="cleanup failure"):
            transport._worker()
    else:
        transport._worker()
        assert calls[-3:] == ["exit", "release", "close_lock"]
        handlers[signal.SIGTERM](signal.SIGTERM, None)  # A repeated signal cannot interrupt cleanup.
    assert output and calls.count("release") == 1


def test_worker_uart_exit_is_still_best_effort_while_owned_pins_are_released(monkeypatch):
    calls, _ = fake_worker(monkeypatch)
    import sys
    engine = sys.modules["quartermaster.vendor.pingequa_sync2w.scout_sync2w"].Sync2wHostEngine

    def failed_exit(_self):
        calls.append("exit")
        raise OSError("synthetic unavailable UART exit")

    monkeypatch.setattr(engine, "send_exit_to_uart", failed_exit)
    transport._worker()
    assert calls[-3:] == ["exit", "release", "close_lock"]


def test_worker_untyped_interruption_is_not_a_successful_shutdown(monkeypatch):
    calls, _ = fake_worker(monkeypatch)

    def interrupted(*_args):
        raise InterruptedError("unexpected interrupt")

    monkeypatch.setattr(transport.os, "read", interrupted)
    with pytest.raises(InterruptedError, match="unexpected interrupt"):
        transport._worker()
    assert calls[-3:] == ["exit", "release", "close_lock"]
