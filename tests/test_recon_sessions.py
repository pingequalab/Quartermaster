"""A stopped Recon session cannot resume through a delayed radio or upkeep call."""

import threading

import pytest

from quartermaster.modes import recon_engine
from quartermaster.radio.wifi import ScanUnavailable
from quartermaster.system import ownership
from tests.fakes import NoBle, QuietFleet, Silent


OLD = {"address": "02:00:00:00:00:01", "address_type": 1, "rssi": -40, "name": "Old observation"}
NEW = dict(OLD, address="02:00:00:00:00:02", name="Current observation")


class Gps:
    def snapshot(self):
        return {"valid": False}


class BlockedScanner:
    def __init__(self, result):
        self.result = result
        self.entered, self.release = threading.Event(), threading.Event()
        self.calls = self.closed = 0

    def scan(self):
        self.calls += 1
        self.entered.set()
        assert self.release.wait(5), "test did not release its synthetic scan"
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def close(self):
        # As with a pending D-Bus reply, closing discovery does not unblock the caller.
        self.closed += 1


def make(tmp_path, **kwargs):
    return recon_engine.Recon({"ble_interval": 3600, "recon_sound": False}, kwargs.pop("gps", Gps()),
                              root=tmp_path, adapters=[], fleet=QuietFleet, sound=Silent(), deep=None, **kwargs)


@pytest.mark.parametrize("old_result", [[OLD], ScanUnavailable("Old controller unavailable"),
                                       RuntimeError("Old controller failed")])
def test_late_bluetooth_scan_must_retire_before_the_next_session(tmp_path, monkeypatch, old_result):
    old, current = BlockedScanner(old_result), BlockedScanner([NEW])
    scanners = iter((old, current))
    monkeypatch.setattr(recon_engine, "BleScanner", lambda **kwargs: next(scanners))
    monkeypatch.setattr(recon_engine, "STOP_TIMEOUT", 0.01)
    mode = make(tmp_path)
    processed = threading.Event()
    original_batch = mode._ble_batch

    def batch(seen, previous):
        original_batch(seen, previous)
        processed.set()

    monkeypatch.setattr(mode, "_ble_batch", batch)
    old_worker = None
    try:
        mode.start()
        assert old.entered.wait(2)
        old_worker, old_stop = mode._threads[-1], mode._stop
        mode.stop()
        assert mode.state == "stopping" and old_worker.is_alive()
        assert old.closed == 0 and ownership.owner() == "recon"
        with pytest.raises(RuntimeError, match="still finishing"):
            mode.start()
        with pytest.raises(ownership.Busy):
            ownership.claim("wardrive")
        mode.errors["ble"] = "Last session status"
        old.release.set()
        old_worker.join(2)
        assert not old_worker.is_alive() and old.calls == 1
        assert old.closed == 1 and mode.state == "idle" and ownership.owner() is None
        assert mode.counters["observations"] == 0 and not mode.devices
        assert mode.errors["ble"] == "Last session status"
        mode.cfg["ble_source"] = "internal"
        mode.start()
        assert current.entered.wait(2)
        assert old_stop.is_set() and mode._stop is not old_stop
        assert mode.ble is current
        current.release.set()
        assert processed.wait(2)
        assert mode.counters["observations"] == 1
        assert set(mode.devices) == {("ble", NEW["address"])}
        assert "ble" not in mode.errors
    finally:
        old.release.set()
        current.release.set()
        mode.stop()
        if old_worker is not None:
            old_worker.join(2)


def test_a_caller_supplied_scanner_cannot_revive_the_previous_worker(tmp_path, monkeypatch):
    old, current = BlockedScanner([OLD]), BlockedScanner([NEW])

    class Scanner:
        def __init__(self):
            self.calls = iter((old, current))

        def scan(self):
            return next(self.calls).scan()

        def close(self):
            pass

    monkeypatch.setattr(recon_engine, "STOP_TIMEOUT", 0.01)
    mode = make(tmp_path, ble=Scanner())
    old_worker = None
    try:
        mode.start()
        assert old.entered.wait(2)
        old_worker, old_stop = mode._threads[-1], mode._stop
        mode.stop()
        assert old_worker.is_alive() and mode.state == "stopping"
        with pytest.raises(RuntimeError, match="still finishing"):
            mode.start()
        old.release.set()
        old_worker.join(2)
        assert old_stop.is_set() and not old_worker.is_alive()
        assert not mode.devices and mode.counters["observations"] == 0
        assert mode.state == "idle"
        mode.start()
        assert current.entered.wait(2)
    finally:
        old.release.set()
        current.release.set()
        mode.stop()
        if old_worker is not None:
            old_worker.join(2)


def test_late_scan_reopening_discovery_keeps_ownership_until_final_close(tmp_path, monkeypatch):
    entered, release, closing, closed = [threading.Event() for _ in range(4)]
    finish_close = threading.Event()

    class ReopeningScanner:
        discovery = False
        closes = 0

        def scan(self):
            entered.set()
            assert release.wait(5), "test did not release its synthetic BlueZ call"
            # A delayed discovery-state reply can cause BleScanner.scan() to open discovery again.
            self.discovery = True
            return [OLD]

        def close(self):
            self.closes += 1
            closing.set()
            assert finish_close.wait(5), "test did not release its synthetic discovery close"
            self.discovery = False
            closed.set()

    scanner = ReopeningScanner()
    mode = make(tmp_path, ble=scanner)
    monkeypatch.setattr(recon_engine, "STOP_TIMEOUT", 0.01)
    worker = None
    try:
        mode.start()
        assert entered.wait(2)
        worker = mode._threads[-1]
        mode.stop()
        assert not closing.is_set() and mode.state == "stopping"
        release.set()
        assert closing.wait(2) and scanner.discovery
        assert ownership.owner() == "recon" and not closed.is_set()
        with pytest.raises(ownership.Busy):
            ownership.claim("wardrive")
        with pytest.raises(RuntimeError, match="still finishing"):
            mode.start()
        finish_close.set()
        worker.join(2)
        assert not worker.is_alive() and closed.is_set() and scanner.closes == 1
        assert not scanner.discovery and not mode.devices
        assert mode.state == "idle" and ownership.owner() is None
        # Ownership is released only after the old scanner's last possible discovery operation is over.
        ownership.claim("wardrive")
        ownership.release("wardrive")
        mode.ble = NoBle()
        mode.start()
        assert mode.state == "running" and scanner.closes == 1
    finally:
        release.set()
        finish_close.set()
        mode.stop()
        if worker is not None:
            worker.join(2)


def test_a_late_housekeeping_gps_snapshot_cannot_replace_the_new_position_history(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    old_fix = {"valid": False, "source": "old snapshot"}
    blocked = []

    class DelayedGps(Gps):
        def snapshot(self):
            if threading.current_thread().name == "recon-housekeeping" and not blocked:
                blocked.append(threading.current_thread())
                entered.set()
                assert release.wait(5), "test did not release its synthetic GPS read"
                return old_fix
            return super().snapshot()

    mode = make(tmp_path, gps=DelayedGps(), ble=NoBle())
    remembered = []
    original_remember = mode._remember_position

    def remember(fix):
        remembered.append(fix)
        original_remember(fix)

    monkeypatch.setattr(mode, "_remember_position", remember)
    monkeypatch.setattr(recon_engine, "STOP_TIMEOUT", 0.01)
    old_worker = None
    try:
        mode.start()
        assert entered.wait(2)
        old_worker, old_stop = blocked[0], mode._stop
        mode.stop()
        assert mode.state == "idle" and old_worker.is_alive()
        mode.start()
        release.set()
        old_worker.join(2)
        assert old_stop.is_set() and not old_worker.is_alive()
        assert old_fix not in remembered and mode.state == "running"
    finally:
        release.set()
        mode.stop()
        if old_worker is not None:
            old_worker.join(2)


def test_a_late_adapter_inventory_cannot_refresh_the_new_fleet(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    current_adapters = [{"interface": "wlan2", "bands": ["5"], "label": "Current radio"}]
    stale_adapters = [{"interface": "wlan1", "bands": ["2.4"], "label": "Old radio"}]

    def adapters():
        if threading.current_thread().name == "delayed-recon-adapters":
            entered.set()
            assert release.wait(5), "test did not release its synthetic adapter inventory"
            return stale_adapters
        return current_adapters

    monkeypatch.setattr(recon_engine.hardware, "wifi_adapters", adapters)
    monkeypatch.setattr(recon_engine, "STOP_TIMEOUT", 0.01)
    mode = make(tmp_path, ble=NoBle())
    old_worker = None
    try:
        mode.start()
        mode._hotplug = True
        old_worker = threading.Thread(target=mode._follow_adapters, args=(mode._stop,),
                                      name="delayed-recon-adapters")
        mode._threads.append(old_worker)
        old_worker.start()
        assert entered.wait(2)
        mode.stop()
        assert mode.state == "idle" and old_worker.is_alive()
        mode.start()
        fleet = mode.fleet
        mode.errors["wifi"] = "Current radio status"
        release.set()
        old_worker.join(2)
        assert not old_worker.is_alive()
        assert mode.fleet is fleet and mode.adapters == current_adapters
        assert fleet.adapters == current_adapters
        assert mode.errors["wifi"] == "Current radio status"
    finally:
        release.set()
        mode.stop()
        if old_worker is not None:
            old_worker.join(2)
