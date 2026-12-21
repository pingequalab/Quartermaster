"""Shared scanning is optional, read-only in the UI and honest about handovers."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import config, diagnostics, performance
from quartermaster.ui import screens
from quartermaster.ui.channel_priority import hardware_detail, phase_words, shared_ready
from quartermaster.ui.screens.performance import priority_rows
from tests.fakes import Hardware
from tests.test_radio_assignments import USB
from tests.test_ui import make_app


def shared(**changes):
    return dict(dict(policy="shared", state="active", phase="shared", generation=3,
                     participant_count=3, fixed_participant_count=1, uncovered_channels=0,
                     independent_participant_count=0), **changes)


def test_channel_visits_have_three_choices_over_common_allocation():
    entry = next(row for _, entries in config.SECTIONS for row in entries if row[0] == "wifi_channel_priority")
    assert entry[2] == [("auto", "Auto"), ("popular", "Popular + full sweeps"),
                        ("coordinated", "Full + popular (2 USB)")]


@pytest.mark.parametrize("phase,label", [
    ("preparing", "Preparing shared scans"), ("expanding", "Expanding coverage"),
    ("settling", "Applying channel shares"), ("restoring", "Restoring radio ownership"),
])
def test_pending_shared_phases_do_not_claim_committed_work(phase, label):
    status = shared(state="pending", phase=phase, ordinary_restored=True,
                    assignments=[{"interface": "wlan1", "channels": 8, "bands": ("5",)}])
    before = json.dumps(status)
    assert phase_words(status) == hardware_detail(status) == label
    assert not shared_ready(status)
    assert json.dumps(status) == before


@pytest.mark.parametrize("change", [
    {"state": "pending"}, {"state": "failed"}, {"phase": "settling"},
    {"uncovered_channels": 1}, {"uncovered_channels": False}, {"uncovered_channels": "0"},
    {"participant_count": 0, "fixed_participant_count": 0}, {"participant_count": 33}, {"participant_count": True},
    {"fixed_participant_count": 33}, {"fixed_participant_count": True},
    {"generation": 0}, {"generation": True}, {"generation": 2 ** 31},
    {"independent_participant_count": True}, {"independent_participant_count": 65},
])
def test_shared_success_requires_final_and_valid_confirmation(change):
    status = shared(**change)
    assert not shared_ready(status)
    assert phase_words(status) != "Channels shared"
    assert "Shared radios:" not in hardware_detail(status)


def test_shared_success_reports_plan_not_reception_or_speed():
    status = shared()
    assert shared_ready(status)
    assert phase_words(status) == "Channels shared"
    assert hardware_detail(status) == "Shared radios: 3"
    rows = priority_rows(status)
    assert ("Mode", "Share channels") in rows
    assert ("Shared radios", "3") in rows
    assert ("Internal radios", "1") in rows
    assert ("Independent radios", "0") in rows
    assert ("Unassigned channels", "0") in rows
    assert ("Plan generation", "3") in rows
    assert not any(row[0] in ("Learned channels", "Full sweeps", "Priority sweeps") for row in rows)


def test_failed_shared_cleanup_is_not_reported_as_restored_early():
    status = shared(state="failed", phase="restoring", ordinary_restored=True,
                    failure_phase="scan", failure_category="buffers")
    assert hardware_detail(status) == "Restoring radio ownership"
    assert "ordinary_restored" not in performance.channel_priority_snapshot(status)
    assert "Independent scans restored" not in str(priority_rows(status))
    status["phase"] = "ordinary"
    assert hardware_detail(status) == "Independent scans restored: scan / buffers"
    assert ("Status", "Independent scans restored") in priority_rows(status)


@pytest.mark.parametrize("state,label", [("stopped", "Stopped"), ("off", "Auto"),
                                        ("incompatible", "Independent scanning")])
def test_inactive_shared_status_does_not_reuse_last_committed_phase(state, label):
    status = shared(state=state)
    assert phase_words(status) == label
    assert hardware_detail(status) == ("Monitor, Direct scans or Radio tuning is enabled"
                                       if state == "incompatible" else label)


@pytest.mark.parametrize("value", [-1, True, 10 ** 1000, float("nan"), "private", []])
def test_shared_report_drops_invalid_counters_and_raw_private_fields(value):
    status = shared(participant_count=value, fixed_participant_count=value, usb_participant_count=value,
                    node_participant_count=value, uncovered_channels=value, generation=value,
                    independent_participant_count=value,
                    assignments=[{"interface": "private-radio", "node_id": "private-node", "channels": [5180]}],
                    reason="private error", interface="private-radio", frequencies=[5180])
    clean = performance.channel_priority_snapshot(status)
    assert clean == {"policy": "shared", "state": "active", "phase": "shared"}
    assert "private" not in json.dumps(clean)
    assert "Channels shared" not in str(priority_rows(status))


def test_shared_diagnostics_keep_only_bounded_aggregates():
    status = shared(usb_participant_count=2, node_participant_count=1,
                    assignments=[{"interface": "private-wlan", "node_id": "private-node", "channels": 20}],
                    reason="private", frequencies=[5180, 5200])
    clean = performance.channel_priority_snapshot(status)
    assert clean["usb_participant_count"] == 2 and clean["node_participant_count"] == 1
    assert "assignments" not in clean
    report = {"seconds": 60, "channel_priority": clean}
    source = SimpleNamespace(state="running", performance=performance.DrivePerformance(),
                             performance_status=lambda: report, _channel_priority_status=lambda: status)
    found = diagnostics.collect({"wifi_channel_priority": "shared"}, [], source)
    assert "private" not in json.dumps(found)
    assert "5180" not in json.dumps(found)
    assert found["channel_priority"]["generation"] == 3


@pytest.mark.parametrize("field", ["participant_count", "fixed_participant_count", "generation", "uncovered_channels",
                                 "independent_participant_count"])
def test_sanitization_cannot_turn_an_invalid_plan_into_a_confirmed_plan(field):
    status = shared(**{field: True})
    clean = performance.channel_priority_snapshot(status)
    assert field not in clean
    assert not shared_ready(clean)
    assert ("Status", "Channels shared") not in priority_rows(status)


def test_independent_radios_prevent_unqualified_shared_claim():
    status = shared(independent_participant_count=2)
    assert shared_ready(status)
    assert hardware_detail(status) == phase_words(status) == "Some radios scan independently"
    assert ("Independent radios", "2") in priority_rows(status)
    assert "Channels shared" not in str(priority_rows(status))


@pytest.mark.parametrize("known", [False, None, "true", 1])
def test_unknown_independent_inventory_is_not_a_real_count_or_confirmed_claim(known):
    status = shared(independent_count_known=known, independent_participant_count=32)
    assert not shared_ready(status)
    assert phase_words(status) == hardware_detail(status) == "Independent radio status unknown"
    clean = performance.channel_priority_snapshot(status)
    assert clean["independent_count_known"] is False
    assert "independent_participant_count" not in clean
    assert ("Independent radios", "Not reported") in priority_rows(status)


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_shared_hardware_waits_for_final_receipts_then_reports_committed_plan(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="shared")
    status = shared(state="pending", phase="settling")
    if kind == "wardrive":
        app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": []},
                                    _channel_priority_status=lambda: status)
    else:
        app.recon.state = "running"
        monkeypatch.setattr(app.recon, "_channel_priority_status", lambda: status)
    try:
        card = next(c for c in screens.Hardware().cards(app) if c["title"] == "Channel priority")
        assert card["right"] == ""
        assert card["detail"] == "Applying channel shares"
        status.update(state="active", phase="shared")
        card = next(c for c in screens.Hardware().cards(app) if c["title"] == "Channel priority")
        assert card["right"] == "Channels shared"
        assert card["detail"] == "Shared radios: 3"
        assert "radio" not in card
    finally:
        app.drive = None
        app.recon.state = "idle"
        app.shutdown()


def test_legacy_shared_and_auto_show_idle_coordination_intent(tmp_path):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]))
    try:
        assert any(c["title"] == "Channel priority" for c in screens.Hardware().cards(app))
        app.cfg["wifi_channel_priority"] = "shared"
        card = next(c for c in screens.Hardware().cards(app) if c["title"] == "Channel priority")
        assert card["right"] == ""
        assert card["detail"] == "Starts with the next wardrive or Recon."
    finally:
        app.shutdown()


@pytest.mark.parametrize("policy,bands,detail", [
    ("selected-bands", ("5", "6"), None),
    ("shared-idle", (), "No channels assigned"),
    ("shared-pending", (), "Applying channel shares"),
    ("shared-waiting", (), "Applying channel shares"),
])
def test_shared_radio_badges_describe_pinned_work_not_adapter_capabilities(tmp_path, policy, bands, detail):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="shared")
    status = shared()
    live = dict(interface=USB["interface"], sweeps=3, active_policy=policy, active_bands=bands)
    app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": [live]},
                                _channel_priority_status=lambda: status)
    try:
        card = next(c for c in screens.Hardware().cards(app) if c.get("radio") == USB)
        assert card["bands"] == bands
        assert card.get("detail") == detail
        if detail:
            assert card["right"] == ""
    finally:
        app.drive = None
        app.shutdown()


@pytest.mark.parametrize("phase,label", [("preparing", "Preparing shared scans"),
                                        ("recovering", "Reassigning channels"),
                                        ("restoring", "Restoring radio ownership")])
@pytest.mark.parametrize("policy", ["shared-pending", "shared-waiting"])
def test_waiting_radio_uses_the_current_shared_handover_phase(tmp_path, phase, label, policy):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="shared")
    status = shared(state="pending", phase=phase)
    live = dict(interface=USB["interface"], sweeps=3, active_policy=policy, active_bands=())
    app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": [live]},
                                _channel_priority_status=lambda: status)
    try:
        card = next(c for c in screens.Hardware().cards(app) if c.get("radio") == USB)
        assert card["detail"] == label and not card["bands"] and not card["right"]
    finally:
        app.drive = None
        app.shutdown()
