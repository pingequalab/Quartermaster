"""Remembered Wi-Fi names are display hints, not new detection evidence."""

import pytest

from quartermaster.alerts import recon
from quartermaster.modes import recon_engine
from tests.fakes import NoBle, QuietFleet, Silent
from tests.test_core import FIX, NOW
from tests.test_engine import FakeGPS
from tests.test_recon import wifi


ADDRESS = "02:00:00:00:00:01"


class History:
    def __init__(self, entries=None):
        self.entries = dict(entries or {})
        self.observed = []
        self.started = self.closed = 0

    def start(self):
        self.started += 1

    def observe(self, bssid, name, now):
        self.observed.append((bssid, name, now))
        self.entries[bssid] = name

    def lookup(self, bssid, now):
        return self.entries.get(bssid, "")

    def close(self, *, timeout):
        self.closed += 1


def make(tmp_path, history=None):
    return recon_engine.Recon({"recon_sound": False}, FakeGPS(FIX), root=tmp_path,
                              adapters=[], ble=NoBle(), fleet=QuietFleet, sound=Silent(), deep=None,
                              clock=lambda: NOW, wifi_names=history)


@pytest.mark.parametrize("extra", [{}, {"frame": bytes(24)}])
def test_blank_readings_keep_the_current_session_name_and_one_device(tmp_path, extra):
    history = History()
    mode = make(tmp_path, history)
    mode.observe("wifi", wifi(ADDRESS, "Example Network"))
    mode.observe("wifi", dict(wifi(ADDRESS), **extra))
    device = mode.device("wifi", ADDRESS)
    assert device["name"] == "Example Network"
    assert device["previous_name"] == ""
    assert device["count"] == 2 and mode.totals["wifi"] == 1
    assert history.observed == [(ADDRESS, "Example Network", NOW)]
    assert history.started == 0                      # direct observations create no worker or file


def test_retained_display_name_does_not_reclassify_a_blank_reading(tmp_path, monkeypatch):
    mode = make(tmp_path, History())
    records = []
    monkeypatch.setattr(mode, "_write", records.append)
    mode.observe("wifi", wifi(ADDRESS, "Flock-example"))
    assert mode.device("wifi", ADDRESS)["category"] == "flock"
    mode.observe("wifi", wifi(ADDRESS))
    hidden = mode.device("wifi", ADDRESS)
    assert hidden["name"] == "Flock-example"
    assert hidden["category"] is None and hidden["confidence"] == recon.NONE
    assert ("wifi", ADDRESS, "") in mode._cache
    mode.observe("wifi", wifi(ADDRESS, "Example renamed"))
    renamed = mode.device("wifi", ADDRESS)
    assert renamed["name"] == "Example renamed" and renamed["category"] is None
    assert len(records) == 1 and records[0]["name"] == "Flock-example"


def test_previous_name_neither_supplies_classification_nor_counts_as_an_observed_name(tmp_path):
    history = History({ADDRESS: "Flock-example"})
    mode = make(tmp_path, history)
    mode.observe("wifi", wifi(ADDRESS))
    device = mode.device("wifi", ADDRESS)
    assert device["name"] == "" and device["previous_name"] == "Flock-example"
    assert device["category"] is None and device["confidence"] == recon.NONE
    assert not mode.alerts and mode.counters["logged"] == 0
    assert history.observed == []
    assert mode.totals["wifi"] == 1
    mode.observe("wifi", wifi(ADDRESS, "Current name"))
    device = mode.device("wifi", ADDRESS)
    assert device["name"] == "Current name" and device["previous_name"] == ""
    assert history.observed == [(ADDRESS, "Current name", NOW)]
    mode.observe("wifi", wifi(ADDRESS))
    assert mode.device("wifi", ADDRESS)["name"] == "Current name"


def test_historical_hint_is_excluded_from_vendor_alert_and_log_record(tmp_path, monkeypatch):
    address = "00:25:DF:11:22:33"
    mode = make(tmp_path, History({address: "Previous location name"}))
    records = []
    monkeypatch.setattr(mode, "_write", records.append)
    mode.observe("wifi", wifi(address))
    device = mode.device("wifi", address)
    assert device["previous_name"] == "Previous location name"
    assert device["category"] == "axon"                 # address evidence only
    assert mode.alerts[0]["name"] == "" and records[0]["name"] == ""
    assert "previous_name" not in mode.alerts[0] and "previous_name" not in records[0]


def test_bluetooth_never_uses_the_wifi_name_history(tmp_path):
    history = History({ADDRESS: "Unrelated network"})
    mode = make(tmp_path, history)
    mode.observe("ble", {"address": ADDRESS, "address_type": 1, "rssi": -60, "name": ""})
    device = mode.device("ble", ADDRESS)
    assert device["name"] == "" and "previous_name" not in device
    assert not history.observed


def test_shared_history_survives_stop_and_is_used_on_the_next_session(tmp_path):
    history = History()
    mode = make(tmp_path, history)
    try:
        mode.start()
        mode.observe("wifi", wifi(ADDRESS, "Earlier session"))
        mode.stop()
        mode.start()
        mode.observe("wifi", wifi(ADDRESS))
        device = mode.device("wifi", ADDRESS)
        assert device["name"] == "" and device["previous_name"] == "Earlier session"
        assert history.started == 2 and history.closed == 0
    finally:
        mode.stop()
    assert history.closed == 0


def test_owned_history_closes_only_after_admitted_observations_finish(tmp_path, monkeypatch):
    history = History()
    monkeypatch.setattr(recon_engine, "NameHistory", lambda *args, **kwargs: history)
    monkeypatch.setattr(recon_engine, "STOP_TIMEOUT", 0.0)
    mode = make(tmp_path)
    mode.start()
    try:
        with mode._observing() as admitted:
            assert admitted
            mode.stop()
            assert history.closed == 0 and mode.state == "stopping"
            mode._observe_device("wifi", wifi(ADDRESS, "Last accepted name"))
        # The BLE finalizer can finish after the observer; stop never closes history early.
        mode._ble_finished.wait(2)
        mode._finish_stop()
        with mode._observations:
            assert mode._observations.wait_for(lambda: mode.state == "idle", timeout=2)
        assert history.entries[ADDRESS] == "Last accepted name"
        assert history.closed == 1 and mode.state == "idle"
    finally:
        mode.stop()


def test_owned_history_closes_if_start_fails_before_scanners_start(tmp_path, monkeypatch):
    history = History()
    monkeypatch.setattr(recon_engine, "NameHistory", lambda *args, **kwargs: history)
    (tmp_path / "recon").write_text("file blocks directory")
    mode = make(tmp_path)
    with pytest.raises(OSError):
        mode.start()
    assert history.started == 1 and history.closed == 1
    assert mode.state == "idle"
