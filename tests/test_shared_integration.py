"""Optional shared work belongs to one activity and its existing radio guards."""

from copy import deepcopy
from types import SimpleNamespace
import threading

import pytest

from quartermaster.modes import engine, recon_engine


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
def test_shared_policy_receives_activity_and_reuses_one_instance(owner, tmp_path, monkeypatch):
    created = []

    class Shared:
        def __init__(self, cfg, logs, **options):
            self.calls = []
            self.options = options
            created.append(self)

        def attach(self, rows):
            self.calls.append(rows)
            return rows

    monkeypatch.setattr(engine.shared_scan, "Shared", Shared)
    cfg = dict(wifi_channel_priority="shared", deep_scan=False, radio_assignments={},
               wifi_bands="all", scout_scan_band="5", gps_source="auto", ble_source="auto")
    before = deepcopy(cfg)
    states = {}
    mode = SimpleNamespace(cfg=cfg, lora_only=False, _popular_channels=None, nodes=object(),
                           root=tmp_path, logs=tmp_path / "logs", owns_log=lambda _: False,
                           _scan_policy_lock=threading.Lock(), _stop=threading.Event(),
                           _usb_connection_status=lambda: states)
    adapters = [dict(interface="wlan0", external=False), dict(interface="wlan1", external=True)]
    assert owner._priority_roles(mode, adapters) is adapters
    assert owner._priority_roles(mode, adapters) is adapters
    assert len(created) == 1 and created[0].calls == [adapters, adapters]
    assert created[0].options["nodes"] is mode.nodes and created[0].options["owner"] is mode
    assert cfg == before
    if owner is engine.Wardrive:
        held = created[0].options["held"]
        for state in (None, "waiting", "error", "held", "already-blocked", "restored"):
            states["wlan1"] = state
            assert held("wlan1") is (state in ("held", "already-blocked"))
        assert created[0].options["active"] is mode.owns_log
    else:
        assert "held" not in created[0].options
    # A late worker from this recording must remain stopped even when the
    # owning object has installed a fresh event for its next activity.
    stopping = created[0].options["stopping"]
    assert stopping() is False
    mode._stop.set()
    assert stopping() is True
    mode._stop = threading.Event()
    assert stopping() is True


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
def test_auto_never_constructs_shared_or_reads_nodes(owner, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Ordinary Auto must not enter the shared planner")

    monkeypatch.setattr(engine.shared_scan, "Shared", forbidden)
    mode = SimpleNamespace(cfg={"wifi_channel_priority": "auto"}, lora_only=False)
    adapters = [dict(interface="wlan1", external=True)]
    assert owner._priority_roles(mode, adapters) is adapters


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
def test_shared_cannot_be_created_after_stop(owner, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Stopped activities cannot create channel ownership")

    monkeypatch.setattr(engine.shared_scan, "Shared", forbidden)
    stop = threading.Event()
    stop.set()
    mode = SimpleNamespace(cfg={"wifi_channel_priority": "shared"}, lora_only=False,
                           _stop=stop, _scan_policy_lock=threading.Lock(), _popular_channels=None)
    assert owner._priority_roles(mode, []) == []


def test_recon_reserves_shared_participants_and_never_reserves_after_stop(monkeypatch):
    calls = []

    class Shared:
        def reserve(self, rows):
            calls.append(rows)

    monkeypatch.setattr(recon_engine.shared_scan, "Shared", Shared)
    mode = SimpleNamespace(_stop=threading.Event(), _scan_policy_lock=threading.Lock(),
                           _selected_scans=None, _popular_channels=Shared())
    rows = [dict(interface="wlan0", external=False), dict(interface="wlan1", external=True, shared_scan=True)]
    recon_engine.Recon._reserve_selected(mode, rows)
    assert calls == [rows]
    mode._stop.set()
    recon_engine.Recon._reserve_selected(mode, rows)
    assert calls == [rows]


def test_lora_only_keeps_shared_policy_out_of_radio_start(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("LoRa-only recordings must not allocate Wi-Fi")

    monkeypatch.setattr(engine.shared_scan, "Shared", forbidden)
    mode = SimpleNamespace(cfg={"wifi_channel_priority": "shared"}, lora_only=True)
    rows = []
    assert engine.Wardrive._priority_roles(mode, rows) is rows


def test_old_discovery_cannot_reassign_a_restarted_wardrive(monkeypatch):
    original = [dict(interface="wlan1", radio_id="original")]
    mode = SimpleNamespace(_stop=threading.Event(), _hotplug=True, _popular_channels=object(),
                           adapters=original,
                           fleet=SimpleNamespace(refresh=lambda _: pytest.fail("Old fleet refresh")))

    def discover():
        # Models a bounded Stop followed by a new activity while discovery was
        # blocked. The current stop flag is clear again, but ownership changed.
        mode.fleet = SimpleNamespace(refresh=lambda _: pytest.fail("Late new fleet refresh"))
        mode._popular_channels = object()
        return [dict(interface="wlan1", radio_id="replacement")]

    monkeypatch.setattr(engine.hardware, "wifi_adapters", discover)
    engine.Wardrive._follow_adapters(mode)
    assert mode.adapters is original


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
def test_shared_saved_choice_does_not_construct_a_second_selected_owner(owner, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("The shared participant already owns its selected-band scan")

    monkeypatch.setattr(engine.selected_scan, "Selections", forbidden)
    observations = []
    mode = SimpleNamespace(_stop=threading.Event(), _scan_policy_lock=threading.Lock(),
                           _selected_scans=None,
                           _popular_channels=SimpleNamespace(observe=observations.append))
    rows = [dict(interface="wlan1", scan_selection=["5", "6"], shared_scan=True,
                 scan_plan=SimpleNamespace(shared_scan_owner=True))]
    assert owner._selected_roles(mode, rows) is rows
    assert observations == [rows] and mode._selected_scans is None
