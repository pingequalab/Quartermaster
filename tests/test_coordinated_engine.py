"""Visit choices share one coordinator and cannot acquire parallel scan owners."""

from copy import deepcopy
from types import SimpleNamespace
import threading

import pytest

from quartermaster.modes import engine, recon_engine


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
@pytest.mark.parametrize("policy", ["auto", "popular", "coordinated", "shared"])
def test_engine_uses_shared_ownership_for_every_visit_mode(owner, policy, tmp_path, monkeypatch):
    created = []
    adapters = [dict(interface="wlan0", external=False), dict(interface="wlan1", external=True)]

    def factory(label):
        class Policy:
            def __init__(self, cfg, logs, **options):
                self.calls = []
                created.append((label, cfg.copy(), logs, options, self))

            def attach(self, rows):
                self.calls.append(rows)
                return rows
        return Policy

    def forbidden(*args, **kwargs):
        pytest.fail("Visit scheduling must not create an independent Popular owner")

    monkeypatch.setattr(engine.selected_scan, "Popular", forbidden)
    monkeypatch.setattr(engine.shared_scan, "Shared", factory("shared"))
    cfg = dict(wifi_channel_priority=policy, deep_scan=False, scout_scan_band="5", gps_source="auto",
               radio_assignments={}, wifi_bands="all")
    before = deepcopy(cfg)
    mode = SimpleNamespace(cfg=cfg, lora_only=False, _popular_channels=None, root=tmp_path,
                           logs=tmp_path / "logs", owns_log=lambda _: False,
                           _scan_policy_lock=threading.Lock(), _stop=threading.Event(), nodes=None,
                           _usb_connection_status=lambda: {})
    assert owner._priority_roles(mode, adapters) is adapters
    assert owner._priority_roles(mode, adapters) is adapters
    assert cfg == before
    assert len(created) == 1 and created[0][0] == "shared"
    assert created[0][1]["wifi_channel_priority"] == policy
    assert created[0][2] == tmp_path / "logs"
    assert created[0][4].calls == [adapters, adapters]
    if owner is engine.Wardrive:
        assert created[0][3]["active"] is mode.owns_log


def test_lora_only_never_starts_wifi_coordination(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("LoRa-only mode must not allocate USB Wi-Fi")

    monkeypatch.setattr(engine.shared_scan, "Shared", forbidden)
    mode = SimpleNamespace(cfg={"wifi_channel_priority": "coordinated"}, lora_only=True,
                           _popular_channels=None, logs=tmp_path, owns_log=lambda _: False)
    adapters = []
    assert engine.Wardrive._priority_roles(mode, adapters) is adapters
    assert mode._popular_channels is None


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
def test_stopped_engine_cannot_create_policy_or_reservation(owner, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No policy or reservation can be created after Stop")

    monkeypatch.setattr(engine.shared_scan, "Shared", forbidden)
    monkeypatch.setattr(engine.selected_scan, "Selections", forbidden)
    mode = SimpleNamespace(cfg={"wifi_channel_priority": "coordinated"}, lora_only=False,
                           _stop=threading.Event(), _scan_policy_lock=threading.Lock(),
                           _selected_scans=None, _popular_channels=None, root=tmp_path, logs=tmp_path)
    mode._stop.set()
    rows = [dict(interface="wlan1", scan_selection=["5", "6"])]
    assert owner._priority_roles(mode, rows) == []
    assert owner._selected_roles(mode, rows) == []


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
def test_stop_closes_selection_created_by_already_admitted_housekeeping(owner, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    instances, errors = [], []

    class Selection:
        def __init__(self, **options):
            self.closed = False
            instances.append(self)
            entered.set()
            assert finish.wait(2)

        def attach(self, adapters):
            return adapters

        def close(self):
            self.closed = True

    monkeypatch.setattr(engine.selected_scan, "Selections", Selection)
    mode = SimpleNamespace(_stop=threading.Event(), _scan_policy_lock=threading.Lock(),
                           _selected_scans=None, _closed_selected_scans=None, _popular_channels=None,
                           _usb_connection_status=lambda: {})
    rows = [dict(interface="wlan1", scan_selection=["5", "6"])]

    def invoke(call):
        try:
            call()
        except Exception as exc:
            errors.append(exc)

    apply = threading.Thread(target=invoke, args=(lambda: owner._selected_roles(mode, rows),))
    cleanup = threading.Thread(target=invoke, args=(lambda: owner._close_scan_policies(mode),))
    apply.start()
    try:
        assert entered.wait(2)
        mode._stop.set()
        cleanup.start()
    finally:
        finish.set()
        apply.join(2)
        if cleanup.ident is not None:
            cleanup.join(2)
    assert not apply.is_alive() and not cleanup.is_alive() and not errors
    assert len(instances) == 1 and instances[0].closed
    assert mode._selected_scans is None and mode._closed_selected_scans is instances[0]
    assert owner._selected_roles(mode, rows) == [] and len(instances) == 1


def test_wardrive_discovery_returning_after_stop_cannot_reapply_radios(monkeypatch):
    mode = SimpleNamespace(_stop=threading.Event(), _hotplug=True, _popular_channels=None,
                           fleet=SimpleNamespace(refresh=lambda _: pytest.fail("Late fleet refresh")))

    def discovery():
        mode._stop.set()
        return [dict(interface="wlan1")]

    monkeypatch.setattr(engine.hardware, "wifi_adapters", discovery)
    engine.Wardrive._follow_adapters(mode)
    assert mode._stop.is_set()
