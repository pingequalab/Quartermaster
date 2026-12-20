"""A partial start must release radios and keep observations already accepted by the mode."""

import csv
import functools
import json
import os
import threading

import pytest

from quartermaster.aircraft import adsb
from quartermaster.lora import mesh
from quartermaster.modes import engine
from quartermaster.modes.engine import Wardrive
from quartermaster.modes.recon_engine import Recon
from quartermaster.radio import deepscan
from quartermaster.radio.wifi import WifiFleet
from quartermaster.system import ownership, radio_choices


NOW = 1795000000
FIX = {"valid": True, "latitude": 25.1234567, "longitude": -77.1234567, "hdop": .8,
       "age_seconds": 0.0, "altMSL": 10.0, "satellites": 12, "status": "fix"}
ADAPTERS = [{"interface": name, "external": True, "bands": ["5"], "phy": "phy" + name[-1]}
            for name in ("wlan1", "wlan2")]
NETWORK = {"bssid": "00:25:DF:11:22:33", "ssid": "Test network", "rssi": -55, "security": "WPA2",
           "capabilities": "[WPA2-PSK][ESS]", "band": "5", "channel": 36, "frequency": 5180}


@pytest.fixture(autouse=True)
def offline_host(monkeypatch):
    monkeypatch.setattr(engine.hardware, "os_release", lambda: "test")
    yield
    ownership.release("wardrive")
    ownership.release("recon")


class Gps:
    def snapshot(self):
        return dict(FIX)

    def close(self):
        raise AssertionError("A mode does not own the shared GPS")


class Ble:
    closed = 0

    def scan(self):
        return []

    def close(self):
        self.closed += 1


class Silent:
    def play(self, *args, **kwargs):
        pass


class Fleet:
    def __init__(self, adapters, sink, interval):
        self.adapters, self.sink = adapters, sink
        self.closed = 0

    def start(self):
        self.sink([dict(NETWORK)], self.adapters[0])

    def stop(self):
        self.closed += 1


class Scanner:
    def __init__(self, adapter):
        self.adapter, self.interface = adapter, adapter["interface"]
        self.halt, self.entered = threading.Event(), threading.Event()

    def scan(self):
        self.entered.set()
        self.halt.wait(5)
        return []


class Nodes:
    dragon_sink = None

    def __init__(self):
        self.owner = None
        self.detached = []

    def in_use(self):
        return True

    def wifi_bands(self):
        return ()

    def attach(self, owner, wifi_sink, ble_sink, **kwargs):
        self.owner = owner

    def detach(self, owner):
        self.detached.append(owner)
        if self.owner is owner:
            self.owner = None


class Scout:
    def __init__(self):
        self.owner = self.sink = None
        self.detached = []

    def available(self):
        return True

    def attach(self, owner, sink, **kwargs):
        self.owner, self.sink = owner, sink
        return True

    def detach(self, owner):
        self.detached.append(owner)
        self.owner = self.sink = None


def make(kind, root, *, fleet=Fleet, scout=None, nodes=None, rows="track"):
    cfg = {"ble": False, "log_rows": rows, "adsb": False, "lora": False, "power_guard": False,
           "deep_scan": False, "drive_alerts": False, "recon_sound": False}
    args = dict(root=root, adapters=ADAPTERS, fleet=fleet, ble=Ble(), gps=Gps(), deep=None,
                clock=lambda: NOW, scout=scout, nodes=nodes)
    if kind == "recon":
        return Recon(cfg, sound=Silent(), **args)
    return Wardrive(cfg, guard=None, alerts=None, **args)


def refuse_thread(monkeypatch, name):
    start = threading.Thread.start
    made = []

    def launch(thread):
        made.append(thread)
        if thread.name == name:
            raise RuntimeError("cannot start worker")
        return start(thread)

    monkeypatch.setattr(threading.Thread, "start", launch)
    return made


def check_released(mode, kind):
    assert mode.state == ("idle" if kind == "recon" else "stopped")
    assert mode._stop.is_set()
    assert all(not thread.is_alive() for thread in mode._threads)
    assert mode.gps.snapshot() == FIX
    assert ownership.owner() is None
    if kind == "drive":
        assert os.path.realpath(str(mode.logs)) not in engine._writing
        assert mode.writer is None
    else:
        assert mode._log is None
    # Optional name persistence may finish after radios are already released.
    # Drain it here before assertions about every thread constructed by the test.
    assert mode.wifi_names.close(timeout=2.0)


def recorded(mode, kind):
    if kind == "recon":
        return [json.loads(line)["address"] for line in mode.log_path.read_text().splitlines()]
    return [row[0].upper() for path in mode.log_paths
            for row in csv.reader(path.read_text().splitlines()[2:])]


@pytest.mark.parametrize("failed", ["wifi-wlan1", "wifi-wlan2"])
def test_fleet_start_failure_stops_started_workers_and_can_be_stopped_again(monkeypatch, failed):
    fleet = WifiFleet(ADAPTERS, lambda *args: None, scanner=Scanner)
    made = refuse_thread(monkeypatch, failed)
    with pytest.raises(RuntimeError, match="cannot start worker"):
        fleet.start()
    fleet.stop()
    assert fleet.stopped.is_set()
    assert not fleet.running and not fleet._workers
    assert all(not worker.is_alive() for worker in made)
    assert fleet.events.closed


def test_failed_hotplug_can_retry_without_stopping_the_existing_adapter(monkeypatch):
    fleet = WifiFleet(ADAPTERS[:1], lambda *args: None, scanner=Scanner)
    fleet.start()
    first = fleet.scanners[0]
    try:
        assert first.entered.wait(2)
        with monkeypatch.context() as patch:
            refuse_thread(patch, "wifi-wlan2")
            with pytest.raises(RuntimeError, match="cannot start worker"):
                fleet.refresh(ADAPTERS)
        assert not first.halt.is_set() and set(fleet._workers) == {"wlan1"}
        fleet.refresh(ADAPTERS)
        assert len(fleet.scanners) == 2 and fleet.scanners[1].entered.wait(2)
    finally:
        fleet.stop()
    assert not fleet._workers


def test_failed_hotplug_thread_construction_does_not_leave_a_false_running_entry(monkeypatch):
    fleet = WifiFleet(ADAPTERS[:1], lambda *args: None, scanner=Scanner)
    fleet.start()
    thread_class = threading.Thread

    def construct(*args, **kwargs):
        if kwargs.get("name") == "wifi-wlan2":
            raise RuntimeError("cannot construct worker")
        return thread_class(*args, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(threading, "Thread", construct)
            with pytest.raises(RuntimeError, match="cannot construct worker"):
                fleet.refresh(ADAPTERS)
        assert set(fleet.running) == set(fleet._workers) == {"wlan1"}
        fleet.refresh(ADAPTERS)
        assert len(fleet.scanners) == 2 and fleet.scanners[1].entered.wait(2)
    finally:
        fleet.stop()


@pytest.mark.parametrize("kind", ["drive", "recon"])
@pytest.mark.parametrize("failed", ["wifi-wlan1", "wifi-wlan2"])
def test_mode_rolls_back_a_real_fleet_worker_start_failure(tmp_path, monkeypatch, kind, failed):
    mode = make(kind, tmp_path, fleet=functools.partial(WifiFleet, scanner=Scanner))
    refuse_thread(monkeypatch, failed)
    with pytest.raises(RuntimeError, match="cannot start worker"):
        mode.start()
    mode.stop()
    check_released(mode, kind)
    assert not mode.fleet._workers
    other = "recon" if kind == "drive" else "wardrive"
    ownership.claim(other)
    ownership.release(other)


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_refused_ownership_does_not_stop_the_other_mode_or_unused_resources(tmp_path, kind):
    mode = make(kind, tmp_path)
    other = "recon" if kind == "drive" else "wardrive"
    ownership.claim(other)
    try:
        with pytest.raises(ownership.Busy):
            mode.start()
        assert ownership.owner() == other
        assert mode.fleet is None and mode.ble.closed == 0
    finally:
        ownership.release(other)


@pytest.mark.parametrize("kind,failed", [("drive", "wardrive-housekeeping"), ("drive", "ble"),
                                        ("recon", "recon-housekeeping"), ("recon", "recon-ble")])
@pytest.mark.parametrize("rows", ["track", "extremes"])
def test_later_worker_failure_saves_accepted_records_and_detaches_nodes(tmp_path, monkeypatch, kind, failed, rows):
    nodes = Nodes()
    mode = make(kind, tmp_path, nodes=nodes, rows=rows)
    mode.cfg["ble"] = True
    with monkeypatch.context() as patch:
        made = refuse_thread(patch, failed)
        with pytest.raises(RuntimeError, match="cannot start worker"):
            mode.start()
    check_released(mode, kind)
    assert mode.fleet.closed == 1 and mode.ble.closed == 1
    assert nodes.owner is None and nodes.detached == [mode]
    assert all(not worker.is_alive() for worker in made)
    assert recorded(mode, kind) == [NETWORK["bssid"]]
    saved = mode.log_path.read_bytes()
    mode.stop()
    assert mode.log_path.read_bytes() == saved
    # A subsequent launch must own a new set of workers and must not be blocked by the failed start.
    mode.start()
    mode.stop()
    check_released(mode, kind)


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_constructor_failure_after_helper_open_releases_partial_resources(tmp_path, monkeypatch, kind):
    class Resource:
        closed = 0

        def stop(self):
            self.closed += 1

    helper, guard = Resource(), Resource()

    def fail_fleet(*args):
        raise RuntimeError("fleet constructor failed")

    mode = make(kind, tmp_path, fleet=fail_fleet)

    def open_helper(adapters):
        mode.deep = helper
        return adapters

    monkeypatch.setattr(mode, "_deep_scan", open_helper)
    if kind == "drive":
        def open_guard(adapters):
            mode.guard = guard
            return dict(stagger=0, sky=0, nodes=0)
        monkeypatch.setattr(mode, "_guard_on", open_guard)
    with pytest.raises(RuntimeError, match="fleet constructor failed"):
        mode.start()
    check_released(mode, kind)
    assert helper.closed == 1
    assert guard.closed == (1 if kind == "drive" else 0)


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_scout_observations_survive_late_failure_and_old_callback_is_fenced(tmp_path, monkeypatch, kind):
    scout = Scout()
    mode = make(kind, tmp_path, scout=scout)
    start = mode._scout.start
    callbacks = []

    def late_failure(bands):
        start(bands)
        callbacks.append(scout.sink)
        scout.sink([dict(NETWORK, bssid="00:25:DF:11:22:44")], ADAPTERS[0])
        raise RuntimeError("failure after Scout attached")

    monkeypatch.setattr(mode._scout, "start", late_failure)
    with pytest.raises(RuntimeError, match="failure after Scout attached"):
        mode.start()
    check_released(mode, kind)
    assert scout.owner is None and scout.detached == [mode]
    expected = [NETWORK["bssid"], "00:25:DF:11:22:44"]
    assert recorded(mode, kind) == expected
    callbacks[0]([dict(NETWORK, bssid="00:25:DF:11:22:55")], ADAPTERS[0])
    assert recorded(mode, kind) == expected


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_one_close_error_does_not_skip_other_sources_or_saved_records(tmp_path, monkeypatch, kind):
    nodes = Nodes()
    mode = make(kind, tmp_path, nodes=nodes)

    def detach(owner):
        nodes.owner = None
        raise OSError("node close failed")

    monkeypatch.setattr(nodes, "detach", detach)
    failed = "wardrive-housekeeping" if kind == "drive" else "recon-housekeeping"
    refuse_thread(monkeypatch, failed)
    with pytest.raises(RuntimeError, match="cannot start worker"):
        mode.start()
    check_released(mode, kind)
    assert mode.fleet.closed == 1 and mode.ble.closed == 1
    assert recorded(mode, kind) == [NETWORK["bssid"]]


def test_optional_resources_are_closed_when_their_start_fails(tmp_path):
    made = []

    class Partial:
        def __init__(self, *args, **kwargs):
            self.closed = 0
            made.append(self)

        def start(self, *args):
            raise RuntimeError("optional worker failed")

        def stop(self):
            self.closed += 1

    mode = make("drive", tmp_path)
    mode.guard_class = mode.alerts = Partial
    mode.cfg.update(power_guard=True, drive_alerts=True)
    mode.start()
    try:
        assert mode.state == "running" and mode.guard is None and mode.watch is None
        assert len(made) == 2 and all(item.closed == 1 for item in made)
    finally:
        mode.stop()
    assert recorded(mode, "drive") == [NETWORK["bssid"]]


def test_save_error_during_rollback_does_not_hide_startup_error_or_keep_ownership(tmp_path, monkeypatch):
    mode = make("drive", tmp_path)

    def no_summary():
        raise RuntimeError("summary failed")

    monkeypatch.setattr(mode, "_write_summary", no_summary)
    refuse_thread(monkeypatch, "wardrive-housekeeping")
    with pytest.raises(RuntimeError, match="cannot start worker"):
        mode.start()
    check_released(mode, "drive")
    assert recorded(mode, "drive") == [NETWORK["bssid"]]


def test_unstarted_compaction_worker_is_drained_on_save(tmp_path, monkeypatch):
    mode = make("drive", tmp_path, rows="extremes")
    mode.start()
    with monkeypatch.context() as patch:
        refuse_thread(patch, "wardrive-parts")
        writer = mode.writer
        writer.close()
        try:
            with pytest.raises(RuntimeError, match="cannot start worker"):
                mode._rotate(writer)
        finally:
            mode.writer = None
    mode.stop()
    check_released(mode, "drive")
    assert recorded(mode, "drive") == [NETWORK["bssid"]]
    assert mode._parts.unfinished_tasks == 0 and mode._finisher is None and mode._finishing == 0


@pytest.mark.parametrize("kind", ["aircraft", "lora"])
def test_radio_stop_is_safe_when_its_worker_never_started(tmp_path, monkeypatch, kind):
    def no_radio(*args, **kwargs):
        raise AssertionError("The startup failure must not access a radio")

    if kind == "aircraft":
        source = adsb.Receiver(tmp_path, Gps(), launcher=no_radio, runner=no_radio, dongles=no_radio,
                               feeds=(), which=no_radio, tools=no_radio)
    else:
        source = mesh.Listener(tmp_path, Gps(), no_radio, [])
    refuse_thread(monkeypatch, kind)
    with pytest.raises(RuntimeError, match="cannot start worker"):
        source.start(NOW)
    source.stop()
    source.stop()
    assert source._stop.is_set() and not source._thread.is_alive()


@pytest.mark.parametrize("kind", ["drive", "recon"])
@pytest.mark.parametrize("failed", ["deepscan-feed", "deepscan"])
def test_partial_monitor_start_restores_the_adapter_before_fallback_scanning(tmp_path, monkeypatch, kind, failed):
    from tests.test_all_listen import MultiClient
    adapters = [dict(ADAPTERS[0], driver="mt7921u", monitor=True, freqs=[5180, 5745])]
    client = MultiClient(adapters)
    created = []

    def deep_factory(cfg):
        deep = deepscan.DeepScan(cfg, connect=lambda: (client, "ready", ""))
        created.append(deep)
        return deep

    class RestoredFleet(Fleet):
        def start(self):
            assert not client.live and client.closed
            super().start()

    scout = Scout()
    mode = make(kind, tmp_path, fleet=RestoredFleet, scout=scout)
    mode.adapters = adapters
    mode.cfg.update(deep_scan=True, deep_scan_all="usb")
    mode.deep_class = deep_factory
    with monkeypatch.context() as patch:
        refuse_thread(patch, failed)
        mode.start()
    try:
        assert mode.state == "running" and mode.deep is None and len(created) == 1
        assert created[0].client is None and not created[0]._worker.is_alive()
        assert all(not thread.is_alive() for thread in created[0]._threads)
        assert scout.owner is mode and mode.gps.snapshot() == FIX
        scout.sink([dict(NETWORK, bssid="00:25:DF:11:22:44")], adapters[0])
    finally:
        mode.stop()
    check_released(mode, kind)
    assert recorded(mode, kind) == [NETWORK["bssid"], "00:25:DF:11:22:44"]


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_failed_helper_cleanup_aborts_fallback_but_still_closes_the_lease(tmp_path, kind):
    calls = []

    class Client:
        def close(self):
            calls.append("close")

    class BrokenDeep:
        def __init__(self, cfg):
            self.client = Client()

        def open(self):
            return True

        def plan_roles(self, *args):
            pass

        def start(self, *args):
            raise RuntimeError("monitor worker did not start")

        def stop(self):
            calls.append("stop")
            raise OSError("worker cleanup failed")

    mode = make(kind, tmp_path)
    mode.cfg["deep_scan"] = True
    mode.deep_class = BrokenDeep
    with pytest.raises(RuntimeError, match="Radio helper cleanup failed"):
        mode.start()
    check_released(mode, kind)
    assert "close" in calls and mode.deep.client is None and mode.fleet is None


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_normal_stop_saves_records_and_closes_helper_after_worker_cleanup_error(tmp_path, kind):
    calls = []

    class Client:
        def close(self):
            calls.append("close")

    class BrokenDeep:
        client = Client()

        def status(self):
            return None

        def stop(self):
            calls.append("stop")
            raise OSError("worker cleanup failed")

    mode = make(kind, tmp_path)
    mode.start()
    mode.deep = BrokenDeep()
    mode.stop()
    check_released(mode, kind)
    assert calls == ["stop", "close"] and mode.deep.client is None
    assert recorded(mode, kind) == [NETWORK["bssid"]]


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_retired_band_assignment_does_not_require_helper_at_mode_start(tmp_path, kind):
    adapter = dict(ADAPTERS[0], bands=["2.4", "5"], freqs=[2412, 5180], radio_id="wifi:" + "1" * 32)
    mode = make(kind, tmp_path)
    mode.adapters = [adapter]
    mode.cfg["radio_assignments"] = {adapter["radio_id"]: {"mode": "5", "label": "USB"}}
    mode.deep_class = lambda cfg: deepscan.DeepScan(cfg, connect=lambda: (None, "no_group", ""))
    mode.start()
    try:
        selected = mode.fleet.adapters[0]
        assert "scan_freqs" not in selected and "scan_helper_error" not in selected
        assert radio_choices.choice(mode.cfg, adapter) == "auto"
    finally:
        mode.stop()
    check_released(mode, kind)
