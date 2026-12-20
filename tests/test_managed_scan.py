"""Exclusive scanner ownership is restored only after its helper proves idle."""

import copy
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

from quartermaster.radio import managed_scan as ms
from quartermaster.radio import autoconnect as ac
from quartermaster.radio.helper_client import HelperError

RECOVERY_READER = ms.recovery_rows


class Journal:
    def __init__(self, rows=()):
        self.rows = copy.deepcopy(list(rows))
        self.writes = []
        self.fail = False

    def read(self):
        return copy.deepcopy(self.rows)

    def write(self, rows):
        if self.fail:
            raise OSError("storage unavailable")
        self.rows = copy.deepcopy(rows)
        self.writes.append(copy.deepcopy(rows))


class System:
    def __init__(self, journal, order):
        self.journal, self.order = journal, order
        self.ident = ["/sys/devices/usb1/1-1", 100, 7]
        self.phy_name = "phy1"
        self.name, self.bus = ":1.30", "a" * 32
        self.object = ac.NM_PATH + "/Devices/7"
        self.props = {"Interface": "wlan1", "DeviceType": 2, "State": 30,
                      "Managed": True, "Autoconnect": False, "ActiveConnection": "/"}
        self.route, self.uncertain, self.exists = False, False, True
        self.changes = []

    def identity(self, iface):
        return copy.deepcopy(self.ident) if iface == "wlan1" and self.exists else None

    def present(self, iface):
        return self.exists

    def phy(self, iface):
        return self.phy_name

    def owner(self):
        return self.name

    def bus_id(self):
        return self.bus

    def path(self, owner, iface):
        assert owner == self.name and iface == "wlan1"
        return self.object

    def properties(self, owner, path):
        assert owner == self.name and path == self.object
        return dict(self.props)

    def routed(self, iface):
        return self.route

    def set_managed(self, owner, path, value, bus_id):
        assert owner == self.name and path == self.object and bus_id == self.bus
        assert value or self.journal.rows, "ownership write must follow durable journal"
        self.props.update(Managed=value, State=30 if value else 10)
        self.changes.append((owner, path, value))
        self.order.append("managed:" + str(value))
        if self.uncertain:
            self.uncertain = False
            raise ac.Unavailable("reply lost after write")


class Helper:
    features = {ms.FEATURE}

    def __init__(self, journal, order):
        self.journal, self.order = journal, order
        self.fail = {}
        self.calls = []

    def request(self, command, **args):
        self.calls.append((command, args))
        self.order.append(command)
        if command == "exclusive_scan":
            assert self.journal.rows[0]["scan_sent"] is True
            assert "session_live" not in self.journal.rows[0]
        if command in self.fail:
            raise self.fail[command]
        return {"text": "BSS test", "settled": True}

    def close(self):
        self.order.append("helper-close")


def setup(rows=()):
    order, journal = [], Journal(rows)
    system, helper = System(journal, order), Helper(journal, order)
    lease = ms.Lease(system, journal, connect=lambda: (helper, "", ""), sleep=lambda _: None)
    return lease, system, journal, helper, order


def test_open_scan_close_serializes_journal_scan_drain_and_ownership_restore():
    lease, system, journal, helper, order = setup()
    assert lease.open("wlan1", expected_phy="phy1", expected_ifindex=7) == {"state": "ready"}
    assert not system.props["Managed"]
    assert journal.rows[0]["scan_sent"] is False
    assert lease.scan([5180, 5955])["text"] == "BSS test"
    assert lease.close()
    assert system.props["Managed"] and not journal.rows
    assert order == ["managed:False", "exclusive_start", "exclusive_scan", "exclusive_release",
                     "managed:True", "helper-close"]
    assert helper.calls[0][1]["expected_phy"] == "phy1" and helper.calls[0][1]["expected_ifindex"] == 7


@pytest.mark.parametrize("exc,category", [
    (TimeoutError("private timeout detail"), "timeout"),
    (HelperError("command failed: device or resource busy (-16)"), "busy"),
    (HelperError("command failed: no buffer space available (-105)"), "buffers"),
    (PermissionError("private permission detail"), "permission"),
    (ms.Pending("USB scan adapter identity changed"), "identity"),
    (ms.Pending("Waiting for USB automatic connection protection"), "guard"),
    (ms.Declined("Adapter is in use; scanning all bands"), "connection"),
    (ac.BusGone("private bus address"), "network-manager"),
    (HelperError("private network name"), "helper"),
    (ValueError("private malformed message"), "invalid"),
    (OSError("private filename"), "io"),
    (RuntimeError("private observation"), "unknown"),
])
def test_failure_record_is_whitelisted_and_does_not_export_original_text(exc, category):
    assert ms.failure_record(exc, "scan") == {"phase": "scan", "category": category}
    assert ms.failure_record(exc, "private-phase")["phase"] == "request"


@pytest.mark.parametrize("value", [None, [], "private", {"phase": [], "category": "busy"},
                                    {"phase": "scan", "category": {}},
                                    {"phase": "private", "category": "busy"},
                                    {"phase": "scan", "category": "private"}])
def test_invalid_failure_fields_are_discarded(value):
    assert ms.checked_failure(value) == {}


@pytest.mark.parametrize("cleanup_ok", [True, False])
def test_scan_failure_keeps_cause_through_worker_cleanup_and_proxy(cleanup_ok):
    lease, system, journal, helper, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    helper.fail["exclusive_scan"] = HelperError("private radio detail: no buffer space available (-105)")
    if not cleanup_ok:
        helper.fail["exclusive_release"] = HelperError("private cleanup failure")
    parent, child = socket.socketpair()
    parent.settimeout(2)
    thread = threading.Thread(target=ms.serve, args=(child, lease))
    proxy = ms.Proxy("wlan1", expected_phy="phy1", expected_ifindex=7, journal_key="a" * 32)
    proxy.sock, proxy.state, proxy.purpose = parent, "ready", "popular"
    thread.start()
    try:
        with pytest.raises(HelperError, match=r"Popular-channel scan failed \(scan; buffers\)"):
            proxy.request("scan", iface="wlan1", freqs=[5180])
        assert proxy.last_failure == {"phase": "scan", "category": "buffers"}
        assert proxy.state == ("fallback" if cleanup_ok else "pending")
        assert system.props["Managed"] is cleanup_ok
        assert bool(journal.rows) is not cleanup_ok
        thread.join(2)
        assert not thread.is_alive()
    finally:
        parent.close()
        child.close()
        thread.join(2)


@pytest.mark.parametrize("stage,category", [("preflight", "connection"), ("ownership", "network-manager"),
                                           ("reserve", "busy")])
def test_acquisition_failure_preserves_stage_before_cleanup(stage, category):
    lease, system, _, helper, _ = setup()
    if stage == "preflight":
        system.props["State"] = 100
    elif stage == "ownership":
        system.uncertain = True
    else:
        helper.fail["exclusive_start"] = HelperError("device or resource busy (-16)")
    parent, child = socket.socketpair()
    parent.settimeout(2)
    thread = threading.Thread(target=ms.serve, args=(child, lease))
    thread.start()
    try:
        ms._send(parent, {"cmd": "open", "iface": "wlan1", "phy": "phy1", "ifindex": 7})
        reply = ms._receive(parent, ms.MAX_REPLY)
        assert reply == {"state": "fallback", "failure": {"phase": stage, "category": category}}
        assert system.props["Managed"]
    finally:
        parent.close()
        child.close()
        thread.join(2)


def test_proxy_keeps_failure_diagnostic_after_successful_restore(monkeypatch):
    proxy = ms.Proxy("wlan1", journal_key="a" * 32)
    proxy.sock = Socket()
    proxy.last_failure = {"phase": "scan", "category": "timeout"}
    monkeypatch.setattr(ms, "_send", lambda *args: None)
    monkeypatch.setattr(ms, "_receive", lambda *args: {"state": "restored"})
    assert proxy._call({"cmd": "close"}) == {"state": "restored"}
    assert proxy.last_failure == {"phase": "scan", "category": "timeout"}


@pytest.mark.parametrize("phy,ifindex", [("phy2", 7), ("phy1", 8), ("phy9", 10)])
def test_replacement_before_worker_identity_capture_is_never_leased(phy, ifindex):
    lease, system, journal, helper, _ = setup()
    system.phy_name, system.ident[2] = phy, ifindex
    with pytest.raises(ms.Declined, match="changed"):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert system.changes == [] and journal.writes == [] and helper.calls == []


@pytest.mark.parametrize("phy,ifindex", [(None, None), ("phy1", True), ("phy1", 0), ("wlan1", 7), ("phy1", "7")])
def test_open_requires_a_valid_discovery_fingerprint(phy, ifindex):
    lease, system, journal, helper, _ = setup()
    with pytest.raises(ms.Declined, match="not confirmed"):
        lease.open("wlan1", expected_phy=phy, expected_ifindex=ifindex)
    assert system.changes == [] and journal.writes == [] and helper.calls == []


def test_replacement_while_connecting_helper_is_rechecked_before_journaling():
    lease, system, journal, helper, _ = setup()

    def connect():
        system.phy_name = "phy2"
        return helper, "", ""
    lease.connect = connect
    with pytest.raises(ms.Declined, match="changed"):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert not system.changes and not journal.writes and not helper.calls


def test_phy_change_after_journal_write_is_rechecked_before_managed_mutation():
    lease, system, journal, _, _ = setup()
    write = journal.write

    def changed(rows):
        write(rows)
        system.phy_name = "phy2"
    journal.write = changed
    with pytest.raises(ms.Declined, match="changed"):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert not system.changes and not journal.rows


def test_sysfs_phy_accessor_is_read_only_and_rejects_invalid_identity(tmp_path):
    path = tmp_path / "wlan1" / "phy80211" / "name"
    path.parent.mkdir(parents=True)
    path.write_text("phy5\n")
    system = ac.System(net=tmp_path)
    assert system.phy("wlan1") == "phy5"
    assert system.phy("../../other") is None and system.phy("wlan2") is None
    path.write_text("wrong\n")
    assert system.phy("wlan1") is None


def test_old_helper_is_refused_before_changing_managed():
    lease, system, journal, helper, _ = setup()
    helper.features = {"scan_freqs"}
    with pytest.raises(ms.Declined, match="update"):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert system.changes == [] and not journal.rows


@pytest.mark.parametrize("field,value", [("State", 100), ("Managed", False), ("ActiveConnection", "/active/4")])
def test_connected_or_user_unmanaged_radio_is_never_taken(field, value):
    lease, system, journal, helper, _ = setup()
    system.props[field] = value
    with pytest.raises(ms.Declined):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert system.changes == [] and not journal.rows and helper.calls == []


def test_external_default_route_is_protected():
    lease, system, journal, _, _ = setup()
    system.route = True
    with pytest.raises(ms.Declined):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert not system.changes and not journal.rows


def test_driver_that_cannot_reserve_idle_radio_is_restored_before_fallback():
    lease, system, journal, helper, _ = setup()
    helper.fail["exclusive_start"] = HelperError("driver cannot prove idle")
    with pytest.raises(HelperError):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert not system.props["Managed"]
    assert lease.close() and system.props["Managed"] and not journal.rows
    assert [change[-1] for change in system.changes] == [False, True]


def test_uncertain_start_is_durable_and_new_worker_must_drain_before_managed_restore():
    lease, system, journal, helper, order = setup()
    helper.fail["exclusive_start"] = HelperError("reply lost while settling previous scan")
    with pytest.raises(HelperError):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert journal.rows[0]["start_sent"] and not journal.rows[0]["scan_sent"]
    recovered = ms.Lease(system, journal, connect=lambda: (helper, "", ""))
    with pytest.raises(HelperError):
        recovered.close()
    assert not system.props["Managed"] and journal.rows
    helper.fail.clear()
    recovered.close()
    assert order[-4:] == ["exclusive_start", "exclusive_release", "managed:True", "helper-close"]


def test_active_fallback_after_nm_restart_waits_for_autoconnect_guard_but_stop_can_restore():
    lease, system, journal, _, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    lease.scan([5180])
    system.props["Autoconnect"] = True
    with pytest.raises(ms.Pending, match="connection protection"):
        lease.close(recording=True)
    assert not system.props["Managed"] and journal.rows
    assert lease.close(recording=False)
    assert system.props["Managed"] and system.props["Autoconnect"] and not journal.rows


def test_active_fallback_proceeds_once_guard_is_verified_on_the_new_nm_owner():
    lease, system, journal, _, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    system.props["Autoconnect"] = True
    system.name = ":1.77"
    with pytest.raises(ms.Pending):
        lease.close(recording=True)
    system.props["Autoconnect"] = False
    assert lease.close(recording=True) and not journal.rows
    assert system.changes[-1][0] == ":1.77" and system.changes[-1][-1] is True


def test_lost_reply_after_managed_write_is_recovered_from_journal():
    lease, system, journal, _, _ = setup()
    system.uncertain = True
    with pytest.raises(ac.Unavailable):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert journal.rows and not system.props["Managed"]
    assert lease.close() and system.props["Managed"] and not journal.rows


def test_uncertain_scan_and_failed_drain_never_restore_networkmanager_or_erase_journal():
    lease, system, journal, helper, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    helper.fail["exclusive_scan"] = HelperError("reply lost")
    with pytest.raises(HelperError):
        lease.scan([5180])
    helper.fail["exclusive_release"] = HelperError("scan still in flight")
    with pytest.raises(HelperError):
        lease.close()
    assert not system.props["Managed"] and journal.rows[0]["scan_sent"]
    assert [change[-1] for change in system.changes] == [False]
    assert "session_live" not in lease.row


def test_durable_scan_marker_failure_prevents_sending_any_scan():
    lease, system, journal, helper, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    journal.fail = True
    with pytest.raises(OSError):
        lease.scan([5180])
    assert all(command != "exclusive_scan" for command, _ in helper.calls)
    journal.fail = False
    lease.close()
    assert system.props["Managed"]


def test_recovery_after_worker_or_networkmanager_restart_drains_before_restoring_fresh_owner():
    lease, system, journal, helper, order = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    lease.scan([5180])
    # The saved journal has no live-session assertion. A new helper connection
    # must recover the old closed reservation before ownership can return to NM.
    recovered = ms.Lease(system, journal, connect=lambda: (helper, "", ""))
    system.name, system.object = ":1.99", ac.NM_PATH + "/Devices/20"
    assert recovered.close()
    assert order[-4:] == ["exclusive_start", "exclusive_release", "managed:True", "helper-close"]
    assert system.changes[-1] == (":1.99", system.object, True)
    assert not journal.rows
    starts = [args for command, args in helper.calls if command == "exclusive_start"]
    assert all(args["expected_phy"] == "phy1" and args["expected_ifindex"] == 7 for args in starts)


def test_interface_replacement_never_receives_previous_devices_managed_restore():
    lease, system, journal, _, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    system.ident[-1] += 1
    assert lease.close() and not journal.rows
    assert [change[-1] for change in system.changes] == [False]


def test_identity_temporarily_unavailable_retains_recovery_without_touching_an_adapter():
    lease, system, journal, _, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    system.ident = None
    with pytest.raises(ms.Pending, match="identity unavailable"):
        lease.close()
    assert journal.rows and [change[-1] for change in system.changes] == [False]


def test_user_managed_override_does_not_skip_uncertain_scan_cleanup():
    lease, system, journal, helper, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    lease.scan([5180])
    system.props["Managed"] = True
    helper.fail["exclusive_release"] = HelperError("cannot prove idle after user override")
    with pytest.raises(HelperError):
        lease.close()
    assert system.props["Managed"] and journal.rows
    assert [change[-1] for change in system.changes] == [False]


@pytest.mark.parametrize("initial", [[], [{"iface": "wlan1"}], [{"iface": "wlan1", "managed": True,
                            "identity": ["/sys/usb", 1, 2], "scan_sent": "yes"}]])
def test_invalid_recovery_is_not_silently_dropped(initial):
    if not initial:
        lease, _, _, _, _ = setup(initial)
        assert lease.close()
    else:
        with pytest.raises(ms.Pending):
            setup(initial)


@pytest.mark.parametrize("change", [{"session_live": True}, {"identity": ["/sys/usb", True, 2]},
                                    {"identity": ["/sys/usb", 1, 0]}, {"identity": ["/tmp/usb", 1, 2]}])
def test_recovery_never_trusts_persisted_live_session_or_invalid_kernel_identity(change):
    with pytest.raises(ms.Pending):
        setup([dict(row(), **change)])


@pytest.mark.parametrize("ending", ["eof", "partial", "close", "bad-frequency"])
def test_socket_end_and_invalid_requests_restore_the_lease(ending):
    lease, system, journal, _, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    lease.scan([5180])
    parent, child = socket.socketpair()
    parent.settimeout(2)

    def serve():
        try:
            ms.serve(child, lease)
        finally:
            child.close()
    thread = threading.Thread(target=serve)
    thread.start()
    if ending == "partial":
        parent.sendall(b'{"cmd":"sc')
        parent.close()
    elif ending == "eof":
        parent.close()
    else:
        ms._send(parent, {"cmd": "close"} if ending == "close" else {"cmd": "scan", "freqs": [2400]})
        assert ms._receive(parent, ms.MAX_REPLY)["state"] in ("restored", "fallback")
        parent.close()
    thread.join(3)
    assert not thread.is_alive() and system.props["Managed"] and not journal.rows


def test_systemexit_during_scan_still_drains_and_restores_in_server_finally():
    lease, system, journal, helper, order = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    helper.fail["exclusive_scan"] = SystemExit()
    parent, child = socket.socketpair()
    exits = []

    def serve():
        try:
            ms.serve(child, lease)
        except SystemExit:
            exits.append(True)
        finally:
            child.close()
    thread = threading.Thread(target=serve)
    thread.start()
    ms._send(parent, {"cmd": "scan", "freqs": [5180]})
    thread.join(3)
    parent.close()
    assert exits == [True] and system.props["Managed"] and not journal.rows
    assert order[-3:] == ["exclusive_release", "managed:True", "helper-close"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX worker SIGTERM")
@pytest.mark.parametrize("background_thread", [False, True])
def test_actual_worker_sigterm_drains_inflight_fake_helper_and_restores(background_thread):
    parent, child = socket.socketpair()
    trace, writer = socket.socketpair()
    reader = trace.makefile("rb")
    parent.settimeout(3)
    process, background = None, None
    stop, running, seen = threading.Event(), threading.Event(), []

    def receive(timeout):
        trace.settimeout(timeout)
        line = reader.readline(8192)
        assert line.endswith(b"\n"), "worker trace ended before cleanup was confirmed"
        value = json.loads(line)
        seen.append(value)
        return value

    def wait_in_parent():
        running.set()
        stop.wait()

    try:
        if background_thread:
            background = threading.Thread(target=wait_in_parent, name="managed-scan-test-parent")
            background.start()
            assert running.wait(3) and background.is_alive()
        fixture = Path(__file__).parent / "fixtures" / "managed_scan_worker.py"
        process = subprocess.Popen([sys.executable, "-I", "-B", str(fixture),
                                    str(child.fileno()), str(writer.fileno())],
                                   pass_fds=(child.fileno(), writer.fileno()), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True)
        child.close()
        writer.close()
        ms._send(parent, {"cmd": "open", "iface": "wlan1", "phy": "phy1", "ifindex": 7})
        assert ms._receive(parent, ms.MAX_REPLY) == {"state": "ready"}
        assert [receive(1) for _ in range(2)] == ["managed:False", "exclusive_start"]
        ms._send(parent, {"cmd": "scan", "freqs": [5180]})
        assert receive(3) == {"state": "scan-entered", "scan_sent": True}
        deadline = time.monotonic() + 3
        os.kill(process.pid, signal.SIGTERM)
        assert [receive(min(1, max(0, deadline - time.monotonic()))) for _ in range(3)] == [
            "exclusive_release", "managed:True", "helper-close"]
        assert receive(min(1, max(0, deadline - time.monotonic()))) == {"managed": True, "journal": []}
        assert process.wait(timeout=max(0, deadline - time.monotonic())) == 0
    except BaseException as exc:
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            exc.add_note("Worker stderr: " + process.stderr.read())
        exc.add_note("Worker trace: " + repr(seen))
        raise
    finally:
        parent.close()
        child.close()
        writer.close()
        reader.close()
        trace.close()
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            process.stderr.close()
        stop.set()
        if background is not None:
            background.join(3)
            assert not background.is_alive()


class Process:
    def __init__(self, live=False):
        self.live = live

    def poll(self):
        return None if self.live else 0


class Socket:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_proxy_carries_discovery_fingerprint_to_worker_without_recapturing_it(monkeypatch):
    proxy, calls = ms.Proxy("wlan1", expected_phy="phy1", expected_ifindex=7), []
    monkeypatch.setattr(proxy, "_start", lambda: calls.append("start"))

    def call(value):
        calls.append(value)
        proxy.state = "ready"
        return {"state": "ready"}
    monkeypatch.setattr(proxy, "_call", call)
    proxy.open()
    assert calls == ["start", {"cmd": "open", "iface": "wlan1", "phy": "phy1", "ifindex": 7}]


def test_restore_only_proxy_cannot_open_without_a_discovery_fingerprint(monkeypatch):
    proxy = ms.Proxy("")
    monkeypatch.setattr(proxy, "_start", lambda: pytest.fail("no unverified ownership request"))
    with pytest.raises(ms.Declined, match="not confirmed"):
        proxy.open()


def test_pending_proxy_recovers_with_close_only_never_reopens_or_reacquires(monkeypatch):
    proxy, calls = ms.Proxy("wlan1"), []
    proxy.state, proxy.process = "pending", Process()

    def start():
        calls.append("start-worker")
        proxy.sock, proxy.process = Socket(), Process(live=True)

    def call(value):
        calls.append(value)
        proxy.state = "restored"
        return {"state": "restored"}
    monkeypatch.setattr(proxy, "_start", start)
    monkeypatch.setattr(proxy, "_call", call)
    assert proxy.restore()
    assert calls == ["start-worker", {"cmd": "close", "recording": False}]
    assert proxy.sock is None
    assert proxy.restore() and len(calls) == 2


def test_pending_live_worker_gets_eof_before_any_new_worker_can_be_started(monkeypatch):
    proxy, sock = ms.Proxy("wlan1"), Socket()
    proxy.state, proxy.process, proxy.sock = "pending", Process(live=True), sock
    monkeypatch.setattr(proxy, "_start", lambda: pytest.fail("old worker still owns lease"))
    assert not proxy.restore() and sock.closed and proxy.sock is None


def test_restore_that_cannot_confirm_cleanup_stays_pending(monkeypatch):
    proxy = ms.Proxy("wlan1")

    def start():
        proxy.sock, proxy.process = Socket(), Process(live=True)

    def call(_):
        raise ms.Pending("still draining")
    monkeypatch.setattr(proxy, "_start", start)
    monkeypatch.setattr(proxy, "_call", call)
    assert not proxy.restore() and proxy.state == "pending" and proxy.sock is None


def row():
    return {"iface": "wlan1", "identity": ["/sys/devices/usb1/1-1", 100, 7],
            "managed": True, "scan_sent": True}


def test_startup_without_recovery_record_does_not_start_a_worker_or_access_devices():
    def forbidden(*_):
        pytest.fail("no recovery work expected")
    recovery = ms.Recovery(read_rows=lambda: [], identity=forbidden, proxy_factory=forbidden)
    assert recovery.status == "clear" and recovery.thread is None
    assert not recovery.blocked({"interface": "wlan1", "external": True})
    assert not recovery.blocked({"interface": "wlan0", "external": False})
    recovery.close()


def test_pending_startup_recovery_blocks_only_its_own_physical_adapter_and_retries_off_thread():
    now, calls, allow = [10.0], [], threading.Event()

    class Proxy:
        def restore(self, recording=False):
            calls.append(now[0])
            assert allow.wait(2)
            return len(calls) > 1
    recovery = ms.Recovery(read_rows=lambda: [row()], identity=lambda _: row()["identity"],
                           proxy_factory=lambda _: Proxy(), clock=lambda: now[0])
    try:
        assert recovery.blocked({"interface": "wlan1", "external": True})
        assert not recovery.blocked({"interface": "wlan2", "external": True})
        assert not recovery.blocked({"interface": "wlan0", "external": False})
        allow.set()
        recovery.thread.join(2)
        assert recovery.status == "pending"
        assert recovery.blocked({"interface": "wlan1"}) and len(calls) == 1
        now[0] = 12.0
        recovery.blocked({"interface": "wlan1"})
        recovery.thread.join(2)
        assert recovery.status == "restored" and not recovery.blocked({"interface": "wlan1"})
        assert calls == [10.0, 12.0]
    finally:
        allow.set()
        recovery.close()


def test_missing_or_replaced_old_device_is_recovered_without_blocking_new_device():
    gate = threading.Event()

    class Proxy:
        def restore(self, recording=False):
            assert gate.wait(2)
            return True
    recovery = ms.Recovery(read_rows=lambda: [row()], identity=lambda _: ["/sys/usb2/2-1", 101, 8],
                           proxy_factory=lambda _: Proxy())
    try:
        assert not recovery.blocked({"interface": "wlan1", "external": True})
        assert not recovery.blocked({"interface": "wlan2", "external": True})
        gate.set()
        recovery.thread.join(2)
        assert recovery.status == "restored"
    finally:
        gate.set()
        recovery.close()


def test_unreadable_journal_blocks_external_usb_only_without_guessing_restoration():
    def bad():
        raise ms.Pending("invalid journal")

    def forbidden(*_):
        pytest.fail("corrupt ownership must not be guessed")
    recovery = ms.Recovery(read_rows=bad, proxy_factory=forbidden)
    assert recovery.status == "recovery-unavailable" and recovery.thread is None
    assert recovery.blocked({"interface": "wlan1", "external": True})
    assert not recovery.blocked({"interface": "wlan0", "external": False})
    recovery.close()


@pytest.mark.parametrize("selected,protected", [((), False), (("wlan2",), False), (("wlan1",), True)])
def test_recovery_requires_recording_protection_only_for_selected_old_adapter(selected, protected):
    seen = []

    class Proxy:
        def restore(self, recording=False):
            seen.append(recording)
            return True
    recovery = ms.Recovery(read_rows=lambda: [row()], proxy_factory=lambda _: Proxy(), selected=selected)
    recovery.thread.join(2)
    assert seen == [protected]
    recovery.close()


def test_stop_retries_pending_startup_recovery_without_recording_guard_off_ui_thread():
    entered, proceed, finished, seen = threading.Event(), threading.Event(), threading.Event(), []

    class Proxy:
        def restore(self, recording=False):
            seen.append(recording)
            if recording:
                entered.set()
                assert proceed.wait(2)
                return False
            finished.set()
            return True
    recovery = ms.Recovery(read_rows=lambda: [row()], proxy_factory=lambda _: Proxy(), selected=("wlan1",))
    assert entered.wait(1)
    recovery.close()
    assert not finished.is_set(), "close must not block the caller waiting for in-flight cleanup"
    proceed.set()
    assert finished.wait(2)
    recovery.thread.join(2)
    assert seen == [True, False] and recovery.status == "restored"


def test_missing_journal_reader_does_not_create_anything_or_read_boot_id(tmp_path):
    missing = tmp_path / "absent"
    assert RECOVERY_READER(missing) == [] and not missing.exists()


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="Linux ownership and O_NOFOLLOW semantics")
def test_old_boot_journal_needs_no_restore_and_current_boot_record_is_validated(tmp_path):
    directory = tmp_path / "recovery"
    directory.mkdir(mode=0o700)
    record = directory / "state.json"
    record.write_text(json.dumps({"boot": "old", "leases": [row()]}))
    record.chmod(0o600)
    assert RECOVERY_READER(directory, boot="new") == []
    assert RECOVERY_READER(directory, boot="old") == [row()]
    record.write_text(json.dumps({"boot": "old", "leases": [{"iface": "wlan1"}]}))
    with pytest.raises(ms.Pending):
        RECOVERY_READER(directory, boot="old")
    record.write_text(json.dumps({"leases": [row()]}))
    with pytest.raises(ms.Pending):
        RECOVERY_READER(directory, boot="old")


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="Linux ownership and O_NOFOLLOW semantics")
def test_recovery_reader_refuses_symlink_or_public_permissions(tmp_path):
    directory = tmp_path / "recovery"
    directory.mkdir(mode=0o700)
    record = directory / "state.json"
    target = tmp_path / "other"
    target.write_text(json.dumps({"boot": "old", "leases": [row()]}))
    target.chmod(0o600)
    record.symlink_to(target)
    with pytest.raises(OSError):
        RECOVERY_READER(directory, boot="old")
    record.unlink()
    record.write_text(target.read_text())
    record.chmod(0o644)
    with pytest.raises(ms.Pending):
        RECOVERY_READER(directory, boot="old")
