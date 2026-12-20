"""Synthetic names only; these checks never open a radio or existing log."""

import json
import os
import stat
import threading

import pytest

from quartermaster.logbook.wifi_names import MAX_ENTRIES, MAX_FILE_BYTES, NameHistory
from quartermaster.logbook.tracker import WIFI, Tracker
from quartermaster.modes import engine
from tests.fakes import QuietFleet
from tests.test_engine import ADAPTERS, FIX, NOW, FakeGPS, rows_of, summary_of

AP = "02:11:22:33:44:55"
OTHER = "02:11:22:33:44:56"


def begin(root, **kwargs):
    history = NameHistory(root, **kwargs)
    history.start()
    assert history.loaded.wait(2)
    return history


def stored(path, rows, version=1):
    path.write_text(json.dumps({"version": version, "networks": rows}), encoding="utf-8")


def test_cross_session_name_is_exact_normalized_and_blank_cannot_erase_it(tmp_path):
    first = begin(tmp_path, clock=lambda: 1000)
    first.observe(AP.upper(), "Example Network")
    first.observe(AP, "")
    assert first.close()
    second = begin(tmp_path, clock=lambda: 1050)
    try:
        assert second.lookup(AP) == "Example Network"
        assert second.lookup(OTHER) == ""
        second.observe(AP, "Renamed Network")
        assert second.lookup(AP) == "Renamed Network"
    finally:
        assert second.close()
    assert json.loads(second.path.read_text()) == {"version": 1, "networks": [[AP, "Renamed Network", 1050]]}
    if os.name == "posix":
        assert stat.S_IMODE(second.path.stat().st_mode) == 0o600


def test_observations_do_no_io_and_cache_is_bounded(tmp_path, monkeypatch):
    history = NameHistory(tmp_path, clock=lambda: 1000, limit=2)
    monkeypatch.setattr(history, "_load", lambda: pytest.fail("loaded synchronously"))
    monkeypatch.setattr(history, "_save", lambda _: pytest.fail("saved synchronously"))
    history.observe(AP, "First")
    history.observe(OTHER, "Second")
    history.observe("02:11:22:33:44:57", "Third")
    assert history.lookup(AP) == ""
    assert history.lookup(OTHER) == "Second"
    assert len(history._entries) == 2
    assert not history.path.exists() and history._thread is None


@pytest.mark.parametrize("address,name,when", [
    ("garbage", "Example", 1000), ("ff:ff:ff:ff:ff:ff", "Example", 1000),
    ("01:11:22:33:44:55", "Example", 1000), ("00:00:00:00:00:00", "Example", 1000),
    (AP, "", 1000), (AP, "\0\0", 1000), (AP, "x" * 129, 1000),
    (AP, "例" * 100, 1000), (AP, None, 1000), (AP, "Example", float("nan")),
    (AP, "Example", float("inf")), (AP, "Example", True), (AP, "Example", -1),
    (AP, "Example", 10 ** 400),
])
def test_malformed_air_values_do_not_enter_history(tmp_path, address, name, when):
    history = NameHistory(tmp_path)
    history.observe(address, name, when)
    assert not history._entries


def test_expired_future_and_older_delayed_hints(tmp_path):
    history = NameHistory(tmp_path, max_age=100)
    history.observe(AP, "Current", 1000)
    assert history.lookup(AP, 999) == ""
    assert history.lookup(AP, 1000) == "Current"
    history.observe(AP, "Delayed old", 950)
    assert history.lookup(AP, 1100) == "Current"
    assert history.lookup(AP, 1101) == ""
    history.observe(AP, "Clock moved", 2000)
    assert history.lookup(AP, 1900) == ""


@pytest.mark.parametrize("contents", ["{", "null", "[]", '{"version":7,"networks":[]}',
                                      '{"version":1,"networks":{}}'])
def test_corrupt_or_unknown_file_is_nonfatal(tmp_path, contents):
    (tmp_path / "wifi-names.json").write_text(contents)
    history = begin(tmp_path, clock=lambda: 1000)
    try:
        assert history.lookup(AP) == ""
        history.observe(AP, "New")
    finally:
        assert history.close()
    assert json.loads(history.path.read_text())["networks"] == [[AP, "New", 1000]]


def test_load_validates_age_size_and_duplicate_names(tmp_path):
    path = tmp_path / "wifi-names.json"
    stored(path, [[AP, "Older", 900], [AP, "Newer", 950], [OTHER, "Expired", 800],
                  ["02:11:22:33:44:57", "Future", 1001], ["bad", "Bad", 999], None])
    history = begin(tmp_path, clock=lambda: 1000, max_age=100)
    assert history.lookup(AP) == "Newer" and history.lookup(OTHER) == ""
    assert len(history._entries) == 1
    assert history.close()
    with path.open("wb") as stream:
        stream.truncate(MAX_FILE_BYTES + 1)
    history = begin(tmp_path, clock=lambda: 1000)
    assert not history._entries
    assert history.close()
    stored(path, [[AP, "Too many rows", 999]] * (MAX_ENTRIES + 1))
    history = begin(tmp_path, clock=lambda: 1000)
    assert not history._entries
    assert history.close()


@pytest.mark.parametrize("when,expected", [(1000, "Observed now"), (980, "Old on disk")])
def test_loading_keeps_newest_actual_observation(tmp_path, monkeypatch, when, expected):
    stored(tmp_path / "wifi-names.json", [[AP, "Old on disk", 990], [OTHER, "Other", 995]])
    history = NameHistory(tmp_path, clock=lambda: 1000)
    entered, release = threading.Event(), threading.Event()
    read = history._load

    def held_read():
        found = read()
        entered.set()
        assert release.wait(2)
        return found

    monkeypatch.setattr(history, "_load", held_read)
    history.start()
    try:
        assert entered.wait(2)
        history.observe(AP, "Observed now", when)
        release.set()
        assert history.loaded.wait(2)
        assert history.lookup(AP) == expected
        assert history.lookup(OTHER) == "Other"
    finally:
        release.set()
        assert history.close()


def test_disk_failure_preserves_previous_file_and_observations(tmp_path, monkeypatch):
    history = begin(tmp_path, clock=lambda: 1000)
    history.observe(AP, "First")
    assert history.close()
    original = history.path.read_bytes()
    history.start()
    assert history.loaded.wait(2)
    history.observe(AP, "Second")

    def fail(*_):
        raise OSError("read-only storage")

    monkeypatch.setattr(os, "replace", fail)
    assert history.close()
    assert history.path.read_bytes() == original
    assert history.lookup(AP) == "Second"
    assert history.error and not list(tmp_path.glob(".wifi-names-*.tmp"))


def test_restart_while_final_save_is_pending_keeps_new_observations(tmp_path, monkeypatch):
    history = begin(tmp_path, clock=lambda: 1000)
    entered, release = threading.Event(), threading.Event()
    saved = history._save

    def held_save(entries):
        entered.set()
        assert release.wait(2)
        return saved(entries)

    monkeypatch.setattr(history, "_save", held_save)
    history.observe(AP, "First")
    history.close(timeout=0)
    assert entered.wait(2)
    assert history.start()
    history.observe(AP, "Second")
    release.set()
    assert history.close()
    reread = begin(tmp_path, clock=lambda: 1000)
    try:
        assert reread.lookup(AP) == "Second"
    finally:
        assert reread.close()


@pytest.mark.parametrize("stage", ("construct", "start"))
def test_worker_start_failure_is_optional_and_names_still_work_in_memory(tmp_path, monkeypatch, stage):
    history = NameHistory(tmp_path, clock=lambda: 1000)

    def fail(*args, **kwargs):
        raise RuntimeError("cannot start thread")

    if stage == "construct":
        monkeypatch.setattr(threading, "Thread", fail)
    else:
        monkeypatch.setattr(threading.Thread, "start", fail)
    assert history.start() is False
    history.observe(AP, "Example")
    assert history.lookup(AP) == "Example" and history.close()


def test_tracker_keeps_actual_and_historical_names_separate():
    tracker = Tracker()
    device, new, _ = tracker.observe(WIFI, AP, -40, 1000, previous_name="Old")
    assert new and device.name == "" and device.previous_name == "Old"
    device, new, _ = tracker.observe(WIFI, AP, -40, 1001, name="Actual")
    assert not new and device.name == "Actual" and device.previous_name == ""
    device, new, _ = tracker.observe(WIFI, AP, -40, 1002, previous_name="Stale")
    assert not new and device.name == "Actual" and device.previous_name == ""
    assert tracker.summary()["wifi"] == 1


def network(name=""):
    return {"bssid": AP, "ssid": name, "rssi": -40, "security": "WPA2", "capabilities": "",
            "channel": 36, "frequency": 5180, "band": "5"}


def test_wardrive_hint_never_becomes_logged_or_exported_ssid(tmp_path):
    history = NameHistory(tmp_path, clock=lambda: NOW)
    history.observe(AP, "Previous drive")
    drive = engine.Wardrive({"ble": False, "log_rows": "track"}, FakeGPS(FIX), root=tmp_path,
                            adapters=ADAPTERS, fleet=QuietFleet, clock=lambda: NOW, wifi_names=history)
    drive.start()
    try:
        drive._wifi_sink([network()], ADAPTERS[0])
        device = drive.tracker.devices[(WIFI, AP)]
        assert device.previous_name == "Previous drive" and device.name == ""
        assert engine._record(device)["name"] == ""
        drive.stop()
        assert rows_of(drive.log_path)[0][1] == ""
        assert summary_of(drive.log_path)[0]["Name"] == ""
    finally:
        drive.stop()
        history.close()


def test_ignored_and_filtered_names_do_not_populate_wardrive_history(tmp_path):
    history = NameHistory(tmp_path, clock=lambda: NOW)
    drive = engine.Wardrive({"ignore": ["Private"], "log_hidden": False}, FakeGPS(FIX), root=tmp_path,
                            adapters=ADAPTERS, clock=lambda: NOW, wifi_names=history)
    assert drive._wifi_seen(network("Private"), NOW, None, -100)[0] == "filtered"
    assert drive._wifi_seen(network("Weak"), NOW, None, -30)[0] == "filtered"
    assert drive._wifi_seen(network(), NOW, None, -100)[0] == "filtered"
    assert history.lookup(AP) == ""
