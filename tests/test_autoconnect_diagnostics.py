import json
from types import SimpleNamespace

from quartermaster.system import diagnostics, performance
from quartermaster.ui.screens.performance import Diagnostics
from tests.test_ui import make_app


def drive(states):
    return SimpleNamespace(performance=performance.DrivePerformance(), state="saved",
                           _usb_connection_status=lambda: states)


def test_export_keeps_only_known_connection_state_counts():
    states = {"private-interface": "held", "private-path": "restore-pending", "private-serial": "restored",
              "other": "raw private error", "invalid": ["held"], "second-held": "held"}
    found = diagnostics.collect({}, [], drive(states))
    assert found["usb_autoconnect"]["held"] == 2
    assert found["usb_autoconnect"]["restore-pending"] == 1
    assert found["usb_autoconnect"]["restored"] == 1
    assert sum(found["usb_autoconnect"].values()) == 4
    assert "private" not in json.dumps(found)


def test_diagnostics_distinguishes_pending_restore_from_restored(tmp_path):
    app = make_app(tmp_path)
    app.drive = drive({"one": "held", "two": "already-blocked", "three": "connected", "four": "pending",
                       "five": "error", "six": "restore-pending", "seven": "restored", "eight": "user-override"})
    rows = Diagnostics().rows(app)
    assert ("Paused", "2") in rows
    assert ("Connected", "1") in rows
    assert ("Waiting", "1") in rows
    assert ("Unavailable", "1") in rows
    assert ("Recovery", "1") in rows
    assert ("Restored", "1") in rows
    assert ("Automatic", "1") in rows


def test_no_connection_status_is_invented_for_older_or_inactive_drives():
    old = SimpleNamespace(performance=performance.DrivePerformance(), state="saved")
    assert "usb_autoconnect" not in diagnostics.collect({}, [], old)
    assert "usb_autoconnect" not in diagnostics.collect({}, [], drive({}))


def test_scan_allocation_export_keeps_only_allowlisted_state():
    source = drive({})
    source._scan_ownership_status = lambda: {"state": "5+6", "interface": "private-interface",
                                            "identity": "private-device", "error": "private-error"}
    found = diagnostics.collect({}, [], source)
    assert found["wifi_allocation"] == {"state": "5+6"}
    assert "private" not in json.dumps(found)
    source._scan_ownership_status = lambda: {"state": "private-error"}
    assert "wifi_allocation" not in diagnostics.collect({}, [], source)


def test_scan_allocation_distinguishes_active_highband_from_pending_restore(tmp_path):
    app = make_app(tmp_path)
    app.drive = drive({})
    app.drive._scan_ownership_status = lambda: {"state": "5+6"}
    assert ("Radio assignments", "5 + 6 GHz") in Diagnostics().rows(app)
    app.drive._scan_ownership_status = lambda: {"state": "restore-pending"}
    assert ("Radio assignments", "Recovery") in Diagnostics().rows(app)
