"""Disconnected-device leases, exact restoration and crash ownership without real radios."""

import copy
import json
import multiprocessing
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

import pytest

from quartermaster.radio import autoconnect as ac
from quartermaster.radio.autoconnect import Guard


class MemoryJournal:
    def __init__(self, rows=()):
        self.rows = copy.deepcopy(list(rows))
        self.writes = []
        self.fail = False

    def read(self):
        return copy.deepcopy(self.rows)

    def write(self, rows):
        if self.fail:
            raise OSError("disk unavailable")
        self.rows = copy.deepcopy(rows)
        self.writes.append(copy.deepcopy(rows))


class FakeSystem:
    def __init__(self, journal):
        self.journal = journal
        self.generation = ":1.20"
        self.bus = "b" * 32
        self.ids = {"wlan1": ["/sys/usb/1-1", 123, 4], "wlan2": ["/sys/usb/1-2", 124, 5]}
        self.paths = {"wlan1": ac.NM_PATH + "/Devices/3", "wlan2": ac.NM_PATH + "/Devices/4"}
        self.props = {path: {"Interface": iface, "DeviceType": 2, "State": 30,
                            "Managed": True, "Autoconnect": True, "ActiveConnection": "/"}
                      for iface, path in self.paths.items()}
        self.routes = set()
        self.writes = []
        self.fail = False
        self.reads = 0

    def owner(self):
        self.reads += 1
        if self.fail:
            raise ac.Unavailable("unavailable")
        return self.generation

    def identity(self, iface):
        return copy.deepcopy(self.ids.get(iface))

    def bus_id(self):
        return self.bus

    def present(self, iface):
        return iface in self.ids

    def routed(self, iface):
        return iface in self.routes

    def path(self, owner, iface):
        assert owner == self.generation
        return self.paths[iface]

    def properties(self, owner, path):
        assert owner == self.generation
        self.reads += 1
        return dict(self.props[path])

    def set_autoconnect(self, owner, path, enabled, bus_id):
        assert owner == self.generation
        assert bus_id == self.bus
        assert enabled or any(row["path"] == path for row in self.journal.rows), "mutation must follow journal"
        if self.fail:
            raise ac.Unavailable("control unavailable")
        self.writes.append((owner, path, enabled))
        self.props[path]["Autoconnect"] = enabled


def setup():
    journal = MemoryJournal()
    system = FakeSystem(journal)
    return ac.Backend(system, journal), system, journal


def test_two_usb_devices_held_and_restored_without_touching_internal():
    backend, system, journal = setup()
    assert backend.sync(["wlan0", "wlan1", "wlan2"], now=0) == {
        "wlan0": "unavailable", "wlan1": "held", "wlan2": "held"}
    assert len(journal.rows) == 2
    assert [entry[2] for entry in system.writes] == [False, False]
    backend.sync([], now=1)
    assert [entry[2] for entry in system.writes] == [False, False, True, True]
    assert not journal.rows


def test_nm_restart_reholds_autoconnect_for_only_our_exact_managed_scan_lease():
    backend, system, journal = setup()
    backend.sync(["wlan1"], now=0)
    system.generation = ":1.25"
    item = system.props[system.paths["wlan1"]]
    item.update(Managed=False, State=10, Autoconnect=True)
    system.managed_scan_reserved = lambda iface, identity: iface == "wlan1" and identity == system.ids["wlan1"]
    assert backend.sync(["wlan1"], now=20)["wlan1"] == "held"
    assert item["Autoconnect"] is False and item["Managed"] is False
    assert journal.rows[0]["owner"] == ":1.25"
    backend.restore()
    assert item["Autoconnect"] is True and item["Managed"] is False


@pytest.mark.parametrize("reserved,routed,active", [(False, False, "/"), (True, True, "/"),
                                                   (True, False, "/active/7")])
def test_unmanaged_without_valid_idle_reservation_is_never_changed(reserved, routed, active):
    backend, system, journal = setup()
    item = system.props[system.paths["wlan1"]]
    item.update(Managed=False, State=10, ActiveConnection=active)
    system.managed_scan_reserved = lambda *_: reserved
    if routed:
        system.routes.add("wlan1")
    backend.sync(["wlan1"])
    assert item["Autoconnect"] is True and not system.writes and not journal.rows


@pytest.mark.parametrize("state", [0, 10, 20, 40, 50, 60, 70, 80, 90, 100, 110, 120])
def test_only_disconnected_state_is_eligible(state):
    backend, system, journal = setup()
    system.props[system.paths["wlan1"]]["State"] = state
    assert backend.sync(["wlan1"])["wlan1"] == ("connected" if 40 <= state <= 110 else "unavailable")
    assert not system.writes and not journal.rows


@pytest.mark.parametrize("field,value", [("Managed", False), ("ActiveConnection", "/active/5"), ("DeviceType", 1)])
def test_unmanaged_activating_and_nonwifi_untouched(field, value):
    backend, system, journal = setup()
    system.props[system.paths["wlan1"]][field] = value
    backend.sync(["wlan1"])
    assert not system.writes and not journal.rows


def test_external_default_route_is_protected_even_if_nm_says_disconnected():
    backend, system, journal = setup()
    system.routes.add("wlan1")
    assert backend.sync(["wlan1"])["wlan1"] == "connected"
    assert not system.writes and not journal.rows


def test_already_disabled_is_not_enabled_on_exit():
    backend, system, journal = setup()
    system.props[system.paths["wlan1"]]["Autoconnect"] = False
    assert backend.sync(["wlan1"])["wlan1"] == "already-blocked"
    backend.restore()
    assert not system.writes and not journal.rows


def test_same_device_cache_avoids_process_calls_on_every_housekeeping_pass():
    backend, system, _ = setup()
    backend.sync(["wlan1"], now=0)
    reads = system.reads
    for second in range(1, 15):
        backend.sync(["wlan1"], now=second)
    assert system.reads == reads
    assert len(system.writes) == 1


def test_disconnect_and_new_device_reusing_name_never_restores_old_value_to_new_device():
    backend, system, journal = setup()
    backend.sync(["wlan1"], now=0)
    system.ids["wlan1"][2] = 99
    backend.restore()
    assert len(system.writes) == 1 and not journal.rows


def test_nm_restart_never_replays_old_restoration():
    backend, system, journal = setup()
    backend.sync(["wlan1"], now=0)
    system.generation = ":1.30"
    backend.restore()
    assert len(system.writes) == 1 and not journal.rows


def test_bus_restart_with_reused_nm_owner_and_object_never_replays_restoration():
    backend, system, journal = setup()
    backend.sync(["wlan1"], now=0)
    system.bus = "c" * 32
    backend.restore()
    assert len(system.writes) == 1 and not journal.rows
    assert backend.status["wlan1"] == "unavailable"


def test_hotplug_gets_new_lease_without_waiting_for_recheck_period():
    backend, system, journal = setup()
    backend.sync(["wlan1"], now=0)
    system.ids["wlan1"][2] = 99
    system.paths["wlan1"] = ac.NM_PATH + "/Devices/15"
    system.props[system.paths["wlan1"]] = dict(system.props[ac.NM_PATH + "/Devices/3"], Autoconnect=True)
    assert backend.sync(["wlan1"], now=1)["wlan1"] == "held"
    assert len(journal.rows) == 1 and journal.rows[0]["identity"][2] == 99
    assert len(system.writes) == 2


def test_user_reenable_wins_without_repeated_blocking():
    backend, system, journal = setup()
    backend.sync(["wlan1"], now=0)
    system.props[system.paths["wlan1"]]["Autoconnect"] = True
    assert backend.sync(["wlan1"], now=20)["wlan1"] == "user-override"
    backend.sync(["wlan1"], now=100)
    backend.restore()
    assert len(system.writes) == 1 and not journal.rows


def test_journal_failure_prevents_mutation():
    backend, system, journal = setup()
    journal.fail = True
    assert backend.sync(["wlan1"])["wlan1"] == "error"
    assert not system.writes and not backend.leases


def test_timeout_after_mutation_retains_recovery_record():
    backend, system, journal = setup()
    setter = system.set_autoconnect
    def uncertain(owner, path, enabled, bus_id):
        setter(owner, path, enabled, bus_id)
        raise ac.Unavailable("timeout")
    system.set_autoconnect = uncertain
    assert backend.sync(["wlan1"])["wlan1"] == "error"
    assert len(journal.rows) == 1
    system.set_autoconnect = setter
    ac.Backend(system, journal)  # Simulates recovery after abrupt worker termination.
    assert not journal.rows
    assert system.writes[-1][2] is True


def test_recovery_failure_retains_journal():
    backend, system, journal = setup()
    backend.sync(["wlan1"])
    system.fail = True
    backend.restore()
    assert journal.rows and backend.status["wlan1"] == "restore-pending"


def test_usb_sysfs_identity_is_not_interface_name_alone(tmp_path):
    net = tmp_path / "net"
    node = net / "wlan1"
    node.mkdir(parents=True)
    (node / "phy80211").mkdir()
    (node / "ifindex").write_text("4")
    device = node / "device"
    device.mkdir()
    system = ac.System(net=net)
    assert system.identity("wlan1") is None
    (device / "idVendor").write_text("0e8d")
    assert system.identity("wlan1")[2] == 4
    assert system.identity("../wlan1") is None


def test_typed_dbus_snapshot_and_unique_owner_target():
    calls = []
    properties = {"Interface": "wlan1", "State": 30, "DeviceType": 2, "Managed": True,
                  "Autoconnect": True, "ActiveConnection": "/"}
    system = ac.System()
    def call(*args):
        calls.append(args)
        return properties
    system.call = call
    assert system.properties(":1.20", ac.NM_PATH + "/Devices/3")["State"] == 30
    assert calls[0][0] == ":1.20"
    properties["Autoconnect"] = "false"
    with pytest.raises(ac.Unavailable):
        system.properties(":1.20", ac.NM_PATH + "/Devices/3")


@pytest.mark.parametrize("ipv4,ipv6", [
    ("wlan1 00000000 01010101 0003 0 0 0 00000000\n", ""),
    ("", "0" * 32 + " 00 " + "0" * 32 + " 00 " + "0" * 32 + " 00000001 00000000 00000000 00000001 wlan1\n"),
])
def test_both_default_route_families_protected(monkeypatch, ipv4, ipv6):
    def read(path, *args, **kwargs):
        return "Iface Destination Gateway Flags RefCnt Use Metric Mask\n" + ipv4 if path.name == "route" else ipv6
    monkeypatch.setattr(Path, "read_text", read)
    assert ac.System().routed("wlan1")
    assert not ac.System().routed("wlan2")


def test_worker_restores_on_parent_eof():
    backend, system, _ = setup()
    parent, child = socket.socketpair()
    thread = threading.Thread(target=ac._serve, args=(child, backend))
    thread.start()
    parent.sendall(b'["wlan1"]\n')
    assert json.loads(parent.recv(4096)) == {"wlan1": "held"}
    parent.close()
    thread.join(2)
    child.close()
    assert not thread.is_alive() and system.writes[-1][2] is True


def test_guard_only_passes_external_names_and_sync_is_nonblocking(monkeypatch):
    started = threading.Event()
    finish = threading.Event()
    def run(self):
        started.set()
        finish.wait(2)
    monkeypatch.setattr(Guard, "_run", run)
    guard = Guard()
    guard.sync([{"interface": "wlan0", "external": False}, {"interface": "wlan1", "external": True},
                {"interface": "wlan1", "external": True}, {"interface": "bad;name", "external": True}])
    assert started.wait(1)
    assert guard.status == {"wlan1": "pending"}
    assert guard._wanted == ["wlan1"]
    finish.set()
    guard.close()


def test_recovery_requires_success_before_a_new_lease():
    backend, system, journal = setup()
    backend.sync(["wlan1"])
    system.fail = True
    resumed = ac.Backend(system, journal)
    assert resumed.sync(["wlan2"]) == {"wlan2": "restore-pending"}
    assert len(system.writes) == 1
    system.fail = False
    assert resumed.sync(["wlan2"])["wlan2"] == "held"
    assert [row[2] for row in system.writes] == [False, True, False]


def test_activation_racing_the_lease_is_not_disconnected_or_left_blocked():
    backend, system, journal = setup()
    setter = system.set_autoconnect
    def activating(owner, path, enabled, bus_id):
        setter(owner, path, enabled, bus_id)
        system.props[path]["State"] = 40
    system.set_autoconnect = activating
    assert backend.sync(["wlan1"])["wlan1"] == "connected"
    assert [row[2] for row in system.writes] == [False, True]
    assert not journal.rows


def test_worker_explicit_close_acknowledges_actual_restoration():
    backend, system, _ = setup()
    parent, child = socket.socketpair()
    thread = threading.Thread(target=ac._serve, args=(child, backend))
    thread.start()
    parent.sendall(b'["wlan1"]\n')
    assert json.loads(parent.recv(4096)) == {"wlan1": "held"}
    parent.sendall(b'{"close":true}\n')
    assert json.loads(parent.recv(4096)) == {"wlan1": "restored"}
    assert system.writes[-1][2] is True
    parent.close()
    thread.join(2)
    child.close()
    assert not thread.is_alive()


def test_worker_close_ack_reports_restore_failure_and_retains_journal():
    backend, system, journal = setup()
    parent, child = socket.socketpair()
    thread = threading.Thread(target=ac._serve, args=(child, backend))
    thread.start()
    parent.sendall(b'["wlan1"]\n')
    assert json.loads(parent.recv(4096)) == {"wlan1": "held"}
    system.fail = True
    parent.sendall(b'{"close":true}\n')
    assert json.loads(parent.recv(4096)) == {"wlan1": "restore-pending"}
    thread.join(2)
    parent.close()
    child.close()
    assert not thread.is_alive() and journal.rows


def test_worker_parse_failure_also_restores():
    backend, system, _ = setup()
    parent, child = socket.socketpair()
    def serve():
        try:
            ac._serve(child, backend)
        except ValueError:
            pass
    thread = threading.Thread(target=serve)
    thread.start()
    parent.sendall(b'["wlan1"]\n')
    assert json.loads(parent.recv(4096)) == {"wlan1": "held"}
    parent.sendall(b'bad json\n')
    thread.join(2)
    parent.close()
    child.close()
    assert not thread.is_alive() and system.writes[-1][2] is True


def test_coordinator_roundtrip_acknowledges_restore_without_launching_programs(monkeypatch):
    backend, system, _ = setup()
    class Process:
        def __init__(self, args, **kwargs):
            assert args[1:3] == ["-I", "-B"]
            assert kwargs["start_new_session"]
            self.sock = socket.socket(fileno=os.dup(kwargs["pass_fds"][0]))
            def run():
                try:
                    ac._serve(self.sock, backend)
                finally:
                    self.sock.close()
            self.thread = threading.Thread(target=run)
            self.thread.start()

        def wait(self, timeout):
            self.thread.join(timeout)
            if self.thread.is_alive():
                raise subprocess.TimeoutExpired("test", timeout)

    monkeypatch.setattr(ac.sys, "platform", "linux")
    monkeypatch.setattr(ac.subprocess, "Popen", Process)
    guard = Guard()
    guard.sync([{"interface": "wlan1", "external": True}])
    deadline = time.monotonic() + 2
    while guard.status.get("wlan1") != "held" and time.monotonic() < deadline:
        time.sleep(.005)
    assert guard.status == {"wlan1": "held"}
    assert guard.close() == {"wlan1": "restored"}
    assert system.writes[-1][2] is True


def test_excess_adapters_are_reported_not_silently_ignored(monkeypatch):
    finished = threading.Event()
    monkeypatch.setattr(Guard, "_run", lambda self: finished.wait(2))
    guard = Guard()
    guard.sync([{"interface": "wlan%d" % n, "external": True} for n in range(10)])
    assert guard.status["wlan8"] == guard.status["wlan9"] == "unavailable"
    assert len(guard._wanted) == ac.MAX_ADAPTERS
    finished.set()
    guard.close()


@pytest.mark.skipif(os.name != "posix", reason="Linux worker journal uses flock")
def test_journal_secure_permissions_atomic_save_and_exclusive_owner(tmp_path):
    journal = ac.Journal(tmp_path / "lease")
    try:
        journal.write([])
        assert journal.read() == []
        assert (journal.path.stat().st_mode & 0o777) == 0o600
        with pytest.raises(OSError):
            ac.Journal(tmp_path / "lease")
        assert len(list((tmp_path / "lease").glob("state-*"))) == 0
    finally:
        journal.close()


@pytest.mark.skipif(os.name != "posix", reason="Linux worker journal uses flock")
def test_journal_rejects_shared_directory_and_symlink(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o777)
    shared.chmod(0o777)
    with pytest.raises(ac.Unavailable):
        ac.Journal(shared)
    link = tmp_path / "link"
    link.symlink_to(shared)
    with pytest.raises(ac.Unavailable):
        ac.Journal(link)


def test_private_dbus_connection_has_bounded_calls_and_never_requests_interactive_auth(monkeypatch):
    dbus = pytest.importorskip("dbus")
    class Reply:
        def __init__(self, values):
            self.values = values

        @staticmethod
        def get_type():
            return dbus.lowlevel.MESSAGE_TYPE_METHOD_RETURN

        def get_args_list(self):
            return self.values

    class Bus:
        def __init__(self):
            self.messages = []
            self.connected = True

        def get_is_connected(self):
            return self.connected

        def send_message_with_reply_and_block(self, message, timeout_s, /):
            assert timeout_s == 2.0
            assert message.get_auto_start() is False
            if hasattr(message, "get_allow_interactive_authorization"):
                assert not message.get_allow_interactive_authorization()
            self.messages.append(message)
            return Reply(["b" * 32] if message.get_member() == "GetId" else [])
    bus = Bus()
    system = ac.System(bus=bus)
    system.set_autoconnect(":1.20", ac.NM_PATH + "/Devices/3", False, "b" * 32)
    assert len(bus.messages) == 2
    written = bus.messages[-1]
    assert written.get_destination() == ":1.20"
    assert written.get_member() == "Set"
    assert str(written.get_signature()) == "ssv"
    assert isinstance(written.get_args_list()[2], dbus.Boolean)
    assert not written.get_args_list()[2]
    bus.connected = False
    with pytest.raises(ac.BusGone):
        system.bus_id()
    assert len(bus.messages) == 2


def test_dbus_connection_is_never_replaced_after_disconnect():
    pytest.importorskip("dbus")
    class DisconnectedBus:
        @staticmethod
        def get_is_connected():
            return False
    bus = DisconnectedBus()
    system = ac.System(bus=bus)
    with pytest.raises(ac.BusGone):
        system.owner()
    assert system.bus is bus


@pytest.mark.skipif(os.name != "posix", reason="Linux worker uses fork for a simulated SIGTERM")
def test_worker_sigterm_restores_held_lease_without_real_dbus(monkeypatch):
    context = multiprocessing.get_context("fork")
    changed = context.Queue()
    journal = MemoryJournal()
    journal.close = lambda: None
    system = FakeSystem(journal)
    system.close = lambda: None
    setter = system.set_autoconnect
    def record(owner, path, enabled, bus_id):
        setter(owner, path, enabled, bus_id)
        changed.put(enabled)
    system.set_autoconnect = record
    monkeypatch.setattr(ac, "Journal", lambda: journal)
    monkeypatch.setattr(ac, "System", lambda: system)
    parent, child = socket.socketpair()
    def run():
        parent.close()
        ac._worker(child.detach())
    process = context.Process(target=run)
    process.start()
    child.close()
    try:
        parent.settimeout(3)
        parent.sendall(b'["wlan1"]\n')
        assert json.loads(parent.recv(4096)) == {"wlan1": "held"}
        assert changed.get(timeout=2) is False
        process.terminate()
        assert changed.get(timeout=2) is True
        process.join(3)
        assert not process.is_alive() and process.exitcode == 0
    finally:
        parent.close()
        if process.is_alive():
            process.kill()
            process.join(2)
        changed.close()
