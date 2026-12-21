"""Visit choices migrate independently from hardware constraints and saved evidence."""

import json

import pytest

from quartermaster.system import config, performance
from quartermaster.ui.channel_priority import hardware_detail, mode_help, phase_words
from quartermaster.ui.screens.performance import priority_rows
from tests.test_shared_channels_ui import shared


@pytest.mark.parametrize("old,expected", [("auto", "auto"), ("popular", "popular"),
                                        ("coordinated", "coordinated"), ("shared", "auto")])
def test_priority_migration_preserves_all_other_valid_settings_and_does_not_write(tmp_path, old, expected):
    path = tmp_path / "config.json"
    cfg = config.load(path)
    cfg.update(wifi_channel_priority=old, deep_scan="debug", direct_scan=True, radio_tuning=True,
               wifi_bands="5+6", wifi_adapters="external", ble=False, scout_scan_band="5")
    cfg["radio_assignments"] = {"wifi:" + "1" * 32: {"mode": "5+6", "label": "Test USB", "band_schema": 1},
                                "wifi:" + "2" * 32: {"mode": "off", "label": "Disabled"},
                                "bt:" + "3" * 32: {"mode": "selected", "label": "Test Bluetooth"}}
    config.save(cfg, path)
    before = path.read_bytes()
    baseline = config.load(path)
    canonical = dict(cfg, wifi_channel_priority=expected)
    config.save(canonical, tmp_path / "canonical.json")
    assert baseline == config.load(tmp_path / "canonical.json")
    assert baseline["radio_assignments"] == cfg["radio_assignments"]
    assert baseline["deep_scan"] == "debug" and baseline["ble"] is False
    assert baseline["wifi_bands"] == "5+6" and baseline["wifi_adapters"] == "external"
    assert baseline["wifi_channel_priority"] == expected
    assert path.read_bytes() == before
    config.save(baseline, path)
    assert config.load(path) == baseline
    assert json.loads(path.with_name("config.json.bak").read_text())["wifi_channel_priority"] == old


def test_migration_does_not_revive_unversioned_band_limits(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"wifi_channel_priority": "shared", "radio_assignments": {
        "wifi:" + "1" * 32: {"mode": "5+6", "label": "Old limit"}}}))
    loaded = config.load(path)
    assert loaded["wifi_channel_priority"] == "auto" and loaded["radio_assignments"] == {}


@pytest.mark.parametrize("mode,label", [("auto", "Auto"), ("popular", "Popular + full sweeps"),
                                      ("coordinated", "Full + popular (2 USB)")])
def test_new_reports_distinguish_visit_mode_from_shared_assignment(mode, label):
    raw = shared(visit_mode=mode, priority_usb_participant_count=1, full_usb_participant_count=1)
    clean = performance.channel_priority_snapshot(raw)
    assert clean["visit_mode"] == mode
    assert ("Mode", label) in priority_rows(clean)
    assert ("USB revisits", "1") in priority_rows(clean)
    assert ("USB full shares", "1") in priority_rows(clean)
    assert ("Status", "Channels shared") in priority_rows(clean)
    assert "share" in mode_help(mode).lower()


@pytest.mark.parametrize("bad", [None, True, [], {}, "private", "shared"])
def test_unknown_visit_mode_cannot_rewrite_historical_report(bad):
    clean = performance.channel_priority_snapshot(shared(visit_mode=bad))
    assert "visit_mode" not in clean
    assert ("Mode", "Share channels") in priority_rows(clean)


@pytest.mark.parametrize("priority,full", [(True, 1), (-1, 1), (33, 0), (20, 20), (1, "private"),
                                         (None, 0), ([], 1), (1, float("inf"))])
def test_cadence_counts_are_bounded_and_do_not_invent_roles(priority, full):
    clean = performance.channel_priority_snapshot(shared(priority_usb_participant_count=priority,
                                                        full_usb_participant_count=full))
    assert "priority_usb_participant_count" not in clean and "full_usb_participant_count" not in clean


@pytest.mark.parametrize("state,phase", [("pending", "expanding"), ("failed", "ordinary"), ("stopped", "shared")])
def test_nonactive_reports_cannot_claim_usb_cadence_roles(state, phase):
    clean = performance.channel_priority_snapshot(shared(state=state, phase=phase,
                        priority_usb_participant_count=1, full_usb_participant_count=1))
    assert "priority_usb_participant_count" not in clean and "full_usb_participant_count" not in clean


def test_legacy_coordinated_reports_keep_original_partner_evidence():
    raw = dict(state="active", policy="coordinated", phase="priority", anchor_age_seconds=3.2)
    rows = priority_rows(raw)
    assert ("Mode", "Full + popular (2 USB)") in rows
    assert ("Full USB scan age", "3 s") in rows
    assert not any(label == "USB full shares" for label, *_ in rows)


def test_incompatible_owner_is_explicit_without_claiming_scans_are_disabled():
    raw = shared(state="incompatible", phase="")
    assert phase_words(raw) == "Independent scanning"
    assert hardware_detail(raw) == "Monitor, Direct scans or Radio tuning is enabled"
    assert ("Status", "Independent scanning") in priority_rows(raw)
