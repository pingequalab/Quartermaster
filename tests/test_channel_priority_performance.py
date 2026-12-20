"""Optional scheduling evidence remains bounded, private and backwards compatible."""

import json

import pytest

from quartermaster.system import performance


def test_priority_report_retains_aggregate_evidence_without_private_fields(tmp_path):
    raw = {"state": "stopped", "phase": "full", "full_sweeps": 10, "priority_sweeps": 18, "priority_passes": 0,
           "history_channels": 35, "full_age_seconds": 3.27, "history_truncated": True,
           "interface": "private-radio", "reason": "private-error", "radio_id": "private-identity",
           "scores": {5180: 12}, "bssid": "00:11:22:33:44:55", "latitude": 39.12345}
    kept = performance.channel_priority_snapshot(raw)
    assert kept == {"state": "stopped", "phase": "full", "full_sweeps": 10, "priority_sweeps": 18, "priority_passes": 0,
                    "history_channels": 35, "full_age_seconds": 3.3, "history_truncated": True}
    log = tmp_path / "quartermaster_20261219-000000.wigle.csv"
    performance.write(performance.path_for(log), {"schema": 1, "channel_priority": kept})
    loaded = performance.read(log)
    assert loaded["channel_priority"] == kept
    text = json.dumps(loaded)
    for secret in ("private", "5180", "00:11:22", "39.12345"):
        assert secret not in text


@pytest.mark.parametrize("invalid", [None, [], "active", {}, {"state": []}, {"state": "private"}, {"state": "off"}])
def test_auto_old_and_malformed_status_do_not_invent_priority(invalid):
    assert performance.channel_priority_snapshot(invalid) is None


@pytest.mark.parametrize("invalid", [True, -1, "1", [], {}, float("nan"), float("inf"), 10 ** 400])
def test_invalid_optional_numbers_do_not_break_the_saved_report(invalid):
    status = dict(state="active", full_sweeps=invalid, priority_sweeps=invalid, priority_passes=invalid,
                  history_channels=invalid, full_age_seconds=invalid, history_truncated=invalid)
    assert performance.channel_priority_snapshot(status) == {"state": "active", **(
        {"history_truncated": True} if invalid is True else {})}


def test_old_report_and_bad_optional_policy_keep_core_results(tmp_path):
    log = tmp_path / "quartermaster_20261219-000000.wigle.csv"
    for optional in ({}, {"channel_priority": {"state": []}}, {"channel_priority": "private"}):
        performance.write(performance.path_for(log), dict(schema=1, rows=12, complete=True, **optional))
        assert performance.read(log) == {"schema": 1, "rows": 12, "complete": True}


def test_priority_failure_survives_save_without_raw_exception_or_identity(tmp_path):
    status = {"state": "failed", "failure_phase": "scan", "failure_category": "buffers",
              "reason": "private-error", "interface": "private-radio", "radio_id": "private-id"}
    kept = performance.channel_priority_snapshot(status)
    assert kept == {"state": "failed", "failure_phase": "scan", "failure_category": "buffers"}
    log = tmp_path / "recording.wigle.csv"
    performance.write(performance.path_for(log), {"schema": 1, "channel_priority": kept})
    assert performance.read(log)["channel_priority"] == kept
    assert "private" not in performance.path_for(log).read_text()


@pytest.mark.parametrize("phase,category", [("scan", "private-error"), ("private-phase", "timeout"),
                                           ([], "timeout"), ("scan", {}), (None, "timeout")])
def test_priority_failure_rejects_unrecognized_or_malformed_values(phase, category):
    assert performance.channel_priority_snapshot({"state": "failed", "failure_phase": phase,
                                                 "failure_category": category}) == {"state": "failed"}
