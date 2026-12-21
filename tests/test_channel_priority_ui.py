"""Optional channel scheduling is explicit, idle-only and observable without private data."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import config, diagnostics, performance
from quartermaster.ui import screens
from quartermaster.ui.channel_priority import full_age, hardware_detail, phase_words, state_words


def test_priority_failure_detail_reports_bounded_stage_and_safe_auto_fallback():
    status = {"failure_phase": "scan", "failure_category": "buffers"}
    assert hardware_detail(status) == "Failure: scan / buffers"
    status["reason"] = "Popular channels unavailable; ordinary scans restored"
    assert hardware_detail(status) == "Auto restored: scan / buffers"
    assert hardware_detail({"reason": "Preparing popular channels; ordinary scans continue"}) == \
        "Preparing; ordinary scans continue"
    assert hardware_detail({"failure_phase": "private", "failure_category": "private"}) == \
        "0 learned; full Waiting"
from quartermaster.ui.screens.performance import Diagnostics, drive_rows
from quartermaster.ui.screens.settings import Settings
from tests.fakes import Hardware
from tests.test_radio_assignments import USB
from tests.test_ui import make_app


@pytest.mark.parametrize("value", ["popular", "coordinated", "shared"])
def test_channel_priority_default_and_saved_value(tmp_path, value):
    path = tmp_path / "config.json"
    cfg = config.load(path)
    assert cfg["wifi_channel_priority"] == "auto"
    cfg["wifi_channel_priority"] = value
    config.save(cfg, path)
    assert config.load(path)["wifi_channel_priority"] == ("auto" if value == "shared" else value)


@pytest.mark.parametrize("value", ["fast", "5+6", True, ["popular"], None])
def test_channel_priority_invalid_saved_value_uses_auto(tmp_path, value):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"wifi_channel_priority": value}), encoding="utf-8")
    assert config.load(path)["wifi_channel_priority"] == "auto"


@pytest.mark.parametrize("activity", ["wardrive", "recon", "saving", "recon-stopping", "gps-wait"])
@pytest.mark.parametrize("value", ["popular", "coordinated", "shared"])
def test_channel_priority_cannot_change_until_activity_is_idle(tmp_path, activity, value):
    app = make_app(tmp_path)
    if activity in ("wardrive", "saving"):
        app.drive = SimpleNamespace(state="running" if activity == "wardrive" else "stopping")
    elif activity in ("recon", "recon-stopping"):
        app.recon.state = "running" if activity == "recon" else "stopping"
    else:
        app._drive_waits = True
    try:
        assert Settings().locked(app, "wifi_channel_priority")
        app.change("wifi_channel_priority", value)
        assert app.cfg["wifi_channel_priority"] == "auto"
    finally:
        app.drive = None
        app.recon.state = "idle"
        app._drive_waits = False
        app.shutdown()


@pytest.mark.parametrize("value", ["popular", "coordinated", "shared"])
def test_channel_priority_idle_change_only_updates_requested_setting(tmp_path, value):
    app = make_app(tmp_path, deep_scan=False, ble=True)
    before = dict(app.cfg)
    try:
        app.change("wifi_channel_priority", value)
        expected = "auto" if value == "shared" else value
        assert app.cfg == dict(before, wifi_channel_priority=expected)
        assert app.recon.cfg["wifi_channel_priority"] == expected
        assert config.load(tmp_path / "config.json")["wifi_channel_priority"] == expected
        app.change("wifi_channel_priority", "auto")
        assert app.cfg == before
    finally:
        app.shutdown()


@pytest.mark.parametrize("value", ["popular", "coordinated", "shared"])
def test_channel_priority_failed_save_does_not_change_recon(tmp_path, monkeypatch, value):
    app = make_app(tmp_path)
    try:
        monkeypatch.setattr(app, "save", lambda: False)
        app.change("wifi_channel_priority", value)
        assert app.cfg["wifi_channel_priority"] == app.recon.cfg["wifi_channel_priority"] == "auto"
    finally:
        app.shutdown()


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
@pytest.mark.parametrize("phase", ["full", "priority"])
def test_hardware_shows_actual_priority_interface_without_narrowing_band_badges(tmp_path, monkeypatch, kind, phase):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="popular")
    status = {"state": "active", "interface": USB["interface"], "phase": phase,
              "history_channels": 7, "full_age_seconds": 8.3}
    rows = [dict(interface=USB["interface"], sweeps=3, active_policy="popular-" + phase,
                 active_bands=["2.4", "5", "6"])]
    if kind == "wardrive":
        app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": rows},
                                    _channel_priority_status=lambda: status)
    else:
        app.recon.state = "running"
        monkeypatch.setattr(app.recon, "radio_status", lambda: rows)
        monkeypatch.setattr(app.recon, "_channel_priority_status", lambda: status)
    try:
        cards = screens.Hardware().cards(app)
        radio = next(card for card in cards if card.get("radio") == USB)
        assert radio["bands"] == ["2.4", "5", "6"]
        card = next(card for card in cards if card["title"].startswith("Channel priority"))
        assert card["title"] == "Channel priority · " + USB["interface"]
        assert card["right"] == ("Full sweep" if phase == "full" else "Priority sweep")
        assert card["detail"] == "7 learned; full 8 s"
        assert "radio" not in card
    finally:
        app.drive = None
        app.recon.state = "idle"
        app.shutdown()


def test_hardware_auto_and_popular_show_intent_without_claiming_live_work(tmp_path):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]))
    try:
        assert any(card["title"] == "Channel priority" for card in screens.Hardware().cards(app))
        app.cfg["wifi_channel_priority"] = "popular"
        card = next(card for card in screens.Hardware().cards(app) if card["title"].startswith("Channel priority"))
        assert card["detail"] == "Starts with the next wardrive or Recon."
        assert not card["right"]
    finally:
        app.shutdown()


def test_priority_reports_share_sanitized_counts_without_duplicate_live_section(tmp_path):
    state = {"state": "active", "phase": "priority", "priority_passes": 1, "full_sweeps": 3,
             "priority_sweeps": 5, "history_channels": 7, "full_age_seconds": 4.5,
             "interface": "private-radio", "reason": "private-error", "frequencies": [5180]}
    report = {"seconds": 60, "channel_priority": performance.channel_priority_snapshot(state)}
    source = SimpleNamespace(state="running", performance=performance.DrivePerformance(),
                             performance_status=lambda: report, _channel_priority_status=lambda: state)
    found = diagnostics.collect({"wifi_channel_priority": "popular"}, [], source)
    assert "private" not in json.dumps(found)
    assert "frequencies" not in json.dumps(found)
    saved_rows = drive_rows(report)
    assert ("Full sweeps", "3") in saved_rows
    assert ("Priority sweeps", "5") in saved_rows
    assert ("Last full sweep", "4 s") in saved_rows
    app = make_app(tmp_path)
    app.drive = source
    try:
        rows = Diagnostics().rows(app)
        assert sum(row[1] == "Channel priority" for row in rows) == 1
        assert ("Full sweeps", "3") in rows
    finally:
        app.drive = None
        app.shutdown()


@pytest.mark.parametrize("value", [True, -1, float("nan"), float("inf"), 10 ** 400, "private"])
def test_priority_ui_does_not_render_invalid_age(value):
    assert full_age({"full_age_seconds": value}) == "Waiting"
    assert hardware_detail({"history_channels": "private", "full_age_seconds": value}) == "0 learned; full Waiting"


def test_priority_words_distinguish_missing_history_and_unavailable_without_raw_errors():
    assert state_words("no-history") == "No usable history"
    assert state_words("pending") == "Waiting"
    assert state_words("failed") == "Unavailable"
    assert state_words(["private"]) == "Unavailable"
    assert phase_words({"state": "active", "phase": ["private"]}) == "Scanning"


@pytest.mark.parametrize("reason,expected", [
    ("Waiting for two eligible USB adapters", "Needs two eligible USB adapters"),
    ("Waiting for completed full USB scans", "Waiting for completed full USB scans"),
    ("private driver output", "Waiting"),
])
def test_coordinated_waiting_never_claims_live_coverage_or_exposes_raw_reason(reason, expected):
    status = {"policy": "coordinated", "state": "pending", "reason": reason,
              "interface": "wlan1", "anchor_interface": "wlan2"}
    assert phase_words(status) == expected
    assert hardware_detail(status) == expected


def test_coordinated_empty_history_does_not_invent_a_missing_adapter():
    status = {"policy": "coordinated", "state": "no-history", "reason": "Waiting for two eligible USB adapters"}
    assert phase_words(status) == hardware_detail(status) == "No usable history"


@pytest.mark.parametrize("anchor,popular", [
    ("wlan2", "wlan2"), ("private\nname", "wlan1"), (None, "wlan1"),
    ("wlan2", ["wlan1"]), ("wlan2", "a" * 16), ("", "wlan1"),
])
def test_coordinated_ui_rejects_invalid_or_shared_roles(anchor, popular):
    assert hardware_detail({"policy": "coordinated", "state": "active", "anchor_interface": anchor,
                            "interface": popular}) == "Unavailable"


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_coordinated_hardware_names_roles_only_after_activation(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="coordinated")
    status = {"policy": "coordinated", "state": "active", "phase": "priority",
              "interface": "wlan1", "anchor_interface": "wlan2"}
    if kind == "wardrive":
        app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": []},
                                    _channel_priority_status=lambda: status)
    else:
        app.recon.state = "running"
        monkeypatch.setattr(app.recon, "_channel_priority_status", lambda: status)
    try:
        card = next(c for c in screens.Hardware().cards(app) if c["title"].startswith("Channel priority"))
        assert card["detail"] == "Full: wlan2; popular: wlan1"
        assert card["right"] == "Priority sweep"
        status.update(state="pending", reason="Waiting for completed full USB scans")
        card = next(c for c in screens.Hardware().cards(app) if c["title"].startswith("Channel priority"))
        assert card["detail"] == "Waiting for completed full USB scans"
        assert card["right"] == ""
    finally:
        app.drive = None
        app.recon.state = "idle"
        app.shutdown()


def test_coordinated_anchor_failure_can_report_confirmed_ordinary_restoration():
    status = {"policy": "coordinated", "state": "failed", "failure_phase": "preflight",
              "failure_category": "identity", "ordinary_restored": True,
              "reason": "Full-band USB coverage is unavailable; ordinary scans restored"}
    assert hardware_detail(status) == "Auto restored: preflight / identity"
    status.update(state="pending", ordinary_restored=False)
    assert hardware_detail(status) == "Failure: preflight / identity"


def test_coordinated_performance_shows_policy_and_age_without_identifiers():
    status = {"state": "active", "policy": "coordinated", "phase": "priority",
              "anchor_age_seconds": 8.7, "anchor_interface": "private-anchor", "interface": "private-priority"}
    report = {"seconds": 60, "channel_priority": performance.channel_priority_snapshot(status)}
    rows = drive_rows(report)
    assert ("Mode", "Full + popular (2 USB)") in rows
    assert ("Full USB scan age", "8 s") in rows
    assert "private" not in str(rows)
