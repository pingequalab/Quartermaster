"""Explicit band diagnostics report readiness without exporting identities or failures."""

import json
from types import SimpleNamespace

from quartermaster.system import diagnostics
from quartermaster.ui.screens.performance import Diagnostics
from tests.test_autoconnect_diagnostics import drive
from tests.test_ui import make_app


def selected(state):
    return {"state": state, "interface": "private-interface", "requested": ["5", "6"],
            "bands": ["5", "6"], "error": "private-error", "radio_id": "private-identity"}


def test_selected_export_counts_known_states_only_and_is_bounded():
    source = drive({})
    source._selected_scan_status = lambda: [selected("active"), selected("pending"), selected("failed"),
                                          selected("stopped"), selected(["active"]), selected("private-error"),
                                          "private-invalid"] + [selected("active")] * 100
    found = diagnostics.collect({}, [], source)
    assert found["wifi_selections"] == {"active": 26, "pending": 1, "failed": 1, "stopped": 1}
    assert "private" not in json.dumps(found)
    assert "requested" not in json.dumps(found["wifi_selections"])


def test_running_recon_wins_over_previous_saved_wardrive():
    source = drive({})
    source._selected_scan_status = lambda: [selected("stopped")]
    recon = SimpleNamespace(state="running", _selected_scan_status=lambda: [selected("active")])
    found = diagnostics.collect({}, [], source, recon=recon)
    assert found["wifi_selections"] == {"active": 1, "pending": 0, "failed": 0, "stopped": 0}
    recon._selected_scan_status = lambda: []
    assert "wifi_selections" not in diagnostics.collect({}, [], source, recon=recon)


def test_automatic_and_explicit_readiness_are_separate_in_the_ui(tmp_path):
    app = make_app(tmp_path)
    app.drive = drive({})
    app.drive._scan_ownership_status = lambda: {"state": "all-bands"}
    app.drive._selected_scan_status = lambda: [selected("active"), selected("pending"), selected("failed")]
    rows = Diagnostics().rows(app)
    assert ("Automatic allocation", "All") in rows
    assert ("Radio assignments", "All") not in rows
    assert any(row[1] == "Selected Wi-Fi adapters" for row in rows)
    assert ("Ready", "1") in rows and ("Waiting", "1") in rows
    assert ("Unavailable", "1") in rows and ("Stopped", "0") in rows


def test_old_or_empty_sources_do_not_invent_a_band_assignment():
    source = drive({})
    assert "wifi_selections" not in diagnostics.collect({}, [], source)
    for empty in ([], None, "private-error", {}):
        source._selected_scan_status = lambda: empty
        assert "wifi_selections" not in diagnostics.collect({}, [], source)


def test_failure_export_keeps_only_bounded_enum_totals():
    source = drive({})
    safe = dict(selected("failed"), failure_phase="scan", failure_category="timeout")
    bad = dict(selected("failed"), failure_phase="scan", failure_category="private-error")
    malformed = dict(selected("failed"), failure_phase=[], failure_category="buffers")
    source._selected_scan_status = lambda: [safe, bad, malformed] + [safe] * 100
    found = diagnostics.collect({}, [], source)
    assert found["wifi_selection_failures"] == [{"phase": "scan", "category": "timeout", "count": 30}]
    assert "private" not in json.dumps(found)
    assert "interface" not in json.dumps(found["wifi_selection_failures"])
