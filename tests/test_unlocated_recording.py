"""Local-only recordings never change geolocated upload observations."""
import csv
import errno
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from quartermaster.logbook import unlocated, wigle
from quartermaster.modes import engine
from quartermaster.online import uploads
from quartermaster.system import config
from quartermaster.ui.screens.logs import upload_entry
from tests.fakes import QuietFleet

NOW = 1767225600
FIX = {"valid": True, "latitude": 10.0, "longitude": 20.0, "age_seconds": 0.0}
ADAPTER = {"interface": "wlan1", "external": True, "bands": ["2.4", "5", "6"], "phy": "phy1"}


def net(index=1, rssi=-60):
    return {"bssid": "02:00:00:00:%02X:%02X" % divmod(index, 256), "ssid": "Test network %d" % index,
            "rssi": rssi, "security": "WPA2", "capabilities": "[WPA2-PSK-CCMP][ESS]",
            "channel": 36, "frequency": 5180, "band": "5"}


def read(path):
    return list(csv.DictReader(io.StringIO(Path(path).read_text(encoding="utf-8"))))


@pytest.fixture
def drives(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(engine.Wardrive, "_housekeeping", lambda self: None)
    def make(mode="summary", **options):
        now, fix = [NOW], [{}]
        gps = SimpleNamespace(snapshot=lambda: dict(fix[0]))
        cfg = dict(ble=False, adsb=False, log_rows="track", log_without_fix=mode, **options)
        drive = engine.Wardrive(cfg, gps, root=tmp_path / str(len(opened)), adapters=[ADAPTER],
                               fleet=QuietFleet, clock=lambda: now[0])
        opened.append(drive)
        drive.start()
        return drive, now, fix
    yield make
    for drive in opened:
        drive.stop()


def test_default_off_preserves_wait_counts_and_empty_directory(drives):
    assert config.DEFAULTS["log_without_fix"] == "off"
    drive, _, _ = drives("off")
    drive._wifi_sink([net()], ADAPTER)
    assert drive.waiting and drive.status()["wifi"] == 0
    drive.stop()
    assert not drive.log_paths and not list(drive.logs.iterdir())


@pytest.mark.parametrize("mode", ["summary", "rows"])
def test_indoor_drive_saves_devices_and_signal_with_empty_coordinates(drives, mode):
    drive, now, _ = drives(mode)
    drive._wifi_sink([net()], ADAPTER)
    now[0] += 10
    drive._wifi_sink([net(rssi=-40), net(2)], ADAPTER)
    drive._ble_sink([{"address": "02:00:00:00:01:01", "rssi": -70, "name": "Test BLE", "address_type": 0}], {})
    assert not drive.waiting and drive.status()["wifi"] == 2 and drive.status()["ble"] == 1
    assert drive.log_path is None and drive.rows == 0
    assert drive.checkpoint()
    drive.stop()
    summary = Path(drive.status()["local_log"])
    found = read(summary)
    assert len(found) == 3 and found[0]["StrongestRSSI"] == "-40" and found[0]["WeakestRSSI"] == "-60"
    assert all(row["StrongestLatitude"] == row["StrongestLongitude"] == row["WeakestLatitude"] == "" for row in found)
    assert all(row["LogRows"] == "0" for row in found)
    assert unlocated.local_logs(drive.logs) == [summary]
    assert uploads.log_paths(drive.logs) == []
    assert bool(drive.local_paths) == (mode == "rows")
    if mode == "rows":
        assert list(read(drive.local_paths[0])[0]) == list(unlocated.COLUMNS)
        assert drive.local_rows == 4


@pytest.mark.parametrize("mode", ["summary", "rows"])
@pytest.mark.parametrize("log_mode", ["track", "extremes"])
def test_fix_arrival_and_loss_never_move_unlocated_sightings_into_wigle(drives, mode, log_mode):
    drive, now, fix = drives(mode)
    drive.extremes = drive.tracker.extremes = log_mode == "extremes"
    drive._wifi_sink([net(rssi=-20), net(2)], ADAPTER)
    now[0] += 10
    fix[0] = FIX
    drive._wifi_sink([net(rssi=-60)], ADAPTER)
    now[0] += 10
    fix[0] = {}
    drive._wifi_sink([net(rssi=-10)], ADAPTER)
    drive.stop()
    rows = list(csv.DictReader(drive.log_path.read_text().splitlines()[1:]))
    assert len(rows) == 1 and rows[0]["RSSI"] == "-60"
    assert rows[0]["FirstSeen"] == "2026-01-01 00:00:10"
    assert rows[0]["CurrentLatitude"] == "10.0000000"
    found = read(unlocated.summary_path(drive.log_path))
    assert found[0]["StrongestRSSI"] == "-60" and found[0]["LogRows"] == "1"
    assert found[1]["StrongestLatitude"] == "" and found[1]["LogRows"] == "0"
    assert unlocated.local_logs(drive.logs) == []
    assert uploads.log_paths(drive.logs) == [drive.log_path]


def test_no_position_relog_has_independent_time_and_signal_controls(drives):
    drive, now, fix = drives("rows")
    drive._wifi_sink([net()], ADAPTER)
    for second, level in [(1, -59), (10, -57), (20, -56), (21, -61), (22, -64), (51, -64), (52, -64)]:
        now[0] = NOW + second
        drive._wifi_sink([net(rssi=level)], ADAPTER)
    assert drive.local_rows == 4
    fix[0] = FIX
    now[0] += 1
    drive._wifi_sink([net(rssi=-64)], ADAPTER)
    assert drive.tracker.found()[0].rows == 1 and drive.rows == 1
    drive.stop()
    assert len(read(drive.local_paths[0])) == 4


def test_filters_ignored_hidden_and_signal_apply_before_local_files(drives):
    drive, _, _ = drives("rows", min_rssi=-70, log_hidden=False, ignore=[net()["bssid"]])
    drive._wifi_sink([net(), net(2, -90), dict(net(3), ssid="")], ADAPTER)
    drive.stop()
    assert drive.status()["local_log"] == "" and not list(drive.logs.iterdir())


def test_unset_clock_leaves_time_empty_but_does_not_invent_coordinates(drives):
    drive, now, _ = drives("rows")
    now[0] = 10
    drive._wifi_sink([net()], ADAPTER)
    drive.stop()
    assert read(drive.local_paths[0])[0]["FirstSeen"] == ""
    assert read(drive.status()["local_log"])[0]["FirstSeen"] == ""


def test_discard_removes_every_local_part_and_summary(drives, monkeypatch):
    drive, _, _ = drives("rows")
    monkeypatch.setattr(engine, "ROTATE_BYTES", 1)
    drive._wifi_sink([net(), net(2)], ADAPTER)
    assert len(drive.local_paths) == 2
    assert drive.checkpoint()
    drive.stop(save=False)
    assert drive.discarded and not list(drive.logs.iterdir())
    assert drive.status()["local_log"] == "" and drive.local_rows == 0


def test_summary_keeps_devices_evicted_from_bounded_tracker(drives, monkeypatch):
    drive, now, _ = drives("summary")
    monkeypatch.setattr(engine, "MAX_TRACKED", 5)
    drive._wifi_sink([net(i) for i in range(1, 31)], ADAPTER)
    now[0] += 200
    drive._tidy()
    assert len(drive.tracker.devices) <= 5
    drive.stop()
    assert len(read(drive.status()["local_log"])) == 30


def test_completed_rows_survive_interrupted_tail_and_are_never_repaired_to_wigle(drives):
    drive, _, _ = drives("rows")
    drive._wifi_sink([net()], ADAPTER)
    drive.checkpoint()
    path = drive.local_paths[0]
    drive._local_writer._let_go()
    drive._local_writer = None
    with path.open("ab") as out:
        out.write(b"02:00:00:00:00:02,incomplete")
    unlocated.repair(drive.logs)
    assert len(read(path)) == 1 and path.read_bytes().endswith(b"\n")
    assert uploads.log_paths(drive.logs) == []


def test_reserved_local_name_prevents_reusing_an_earlier_recording(drives):
    drive, _, _ = drives()
    old = drive.logs / wigle.log_filename(NOW)
    unlocated.summary_path(old).write_text("old local record\n")
    drive._taken.update(unlocated.reserved_names(drive.logs))
    drive._wifi_sink([net()], ADAPTER)
    drive.stop()
    assert drive._local_log != old and unlocated.summary_path(old).read_text() == "old local record\n"


@pytest.mark.parametrize("service", uploads.SERVICES)
@pytest.mark.parametrize("name", ["quartermaster_20260101-000000.nofix.csv", "quartermaster_20260101-000000.summary.csv",
                                  "quartermaster_20260101-000000.nofix-2.csv", "renamed.nofix.csv", "renamed.summary.csv"])
def test_every_direct_upload_rejects_local_artifacts_before_network(service, name, monkeypatch):
    monkeypatch.setattr(uploads, "_guarded", lambda *a: pytest.fail("network transport must not run"))
    assert uploads.sites(name) == ()
    assert uploads.upload(service, Path(name), {}).state == uploads.REJECTED


def test_local_ui_upload_action_never_calls_uploader(tmp_path):
    messages = []
    app = SimpleNamespace(toast=lambda *args: messages.append(args),
                          upload_now=lambda *args: pytest.fail("local upload"))
    upload_entry(app, {"path": tmp_path / "quartermaster_20260101-000000.nofix.csv", "local": True})
    assert "never uploaded" in str(messages[0][0])


def test_local_disk_failure_does_not_stop_normal_gps_logging(drives, monkeypatch):
    drive, now, fix = drives("rows")
    def full(*a, **kw):
        raise OSError(errno.ENOSPC, "No space")
    monkeypatch.setattr(unlocated.Writer, "write_row", full)
    drive._wifi_sink([net()], ADAPTER)
    assert drive.write_fault == "full" and "local recording" in drive.failed
    fix[0] = FIX
    now[0] += 1
    drive._wifi_sink([net()], ADAPTER)
    drive.stop()
    assert drive.rows == 1 and drive.log_path.exists()


def test_failed_repair_does_not_block_default_recording(drives, monkeypatch):
    drive, _, _ = drives("off")
    drive.stop()
    path = drive.logs / "quartermaster_20250101-000000.nofix.csv"
    path.write_text("unreadable local recording")
    monkeypatch.setattr(wigle, "trim", lambda *a: False)
    drive.start()
    assert drive.state == "running" and path.read_text() == "unreadable local recording"


def test_no_summary_write_cannot_expose_active_rows_to_deletion(drives, monkeypatch):
    from quartermaster.ui.app import App
    from quartermaster.ui.screens.logs import entry_active
    drive, _, fix = drives("rows")
    monkeypatch.setattr(drive, "_write_summary", lambda **kwargs: False)
    drive._wifi_sink([net()], ADAPTER)
    local = unlocated.local_logs(drive.logs)[0]
    assert local == drive.local_paths[0] and drive.owns_log(local)
    messages = []
    app = SimpleNamespace(is_active_log=drive.owns_log, toast=lambda *args: messages.append(args))
    entry = {"path": local, "local": True}
    assert entry_active(app, entry)
    App.delete_log(app, entry)
    assert local.exists() and "Stop the wardrive" in str(messages[-1][0])
    fix[0] = FIX
    drive._wifi_sink([net(2)], ADAPTER)
    assert drive.owns_log(local) and drive.owns_log(drive.log_path)
    App.delete_log(app, entry)
    assert local.exists() and len(messages) == 2


def test_local_warning_uses_gps_clock_and_accuracy_policy(drives):
    from quartermaster.ui.screens.wardrive import Wardrive as LiveScreen
    drive, now, fix = drives("rows", gps_max_hdop=2)
    now[0] = 10
    fix[0] = dict(FIX, utc="2026-01-01T00:00:00Z", hdop=1)
    drive._wifi_sink([net()], ADAPTER)
    app = SimpleNamespace(hw=SimpleNamespace(stalled=[]), square=False)
    state = drive.status()
    assert state["gps_usable"] and LiveScreen.warning(app, state) is None
    fix[0] = dict(fix[0], hdop=5)
    drive._wifi_sink([net(2)], ADAPTER)
    state = drive.status()
    assert not state["gps_usable"] and "local records only" in str(LiveScreen.warning(app, state)[0])
    assert drive.rows == 1 and drive.local_rows == 1


def test_local_flush_failure_cannot_report_a_successful_checkpoint(drives, monkeypatch):
    drive, _, _ = drives("rows")
    drive._wifi_sink([net()], ADAPTER)
    def failed_sync(*args, **kwargs):
        raise OSError(errno.EIO, "write failed")
    monkeypatch.setattr(drive._local_writer, "sync", failed_sync)
    assert drive.checkpoint() is False
    assert drive._local_write_failed and drive.write_fault == "failed"


def test_missing_log_folder_is_an_empty_local_recording_list(tmp_path):
    missing = tmp_path / "not-created" / "logs"
    assert unlocated.local_logs(missing) == []
    assert not missing.exists()


def test_phone_key_setup_works_before_the_first_recording(tmp_path):
    from quartermaster.online import accounts
    from quartermaster.online.setup_server import SetupServer
    from tests.test_setup import unlocked
    logs, keys = tmp_path / "logs", tmp_path / "accounts.json"
    server = SetupServer(logs, accounts_path=keys, port=0, host="127.0.0.1")
    server.start()
    try:
        browser = unlocked(server)
        status, page, _ = browser.request("GET", "/")
        assert status == 200 and "No wardrives saved yet" in page and "WiGLE" in page
        token = page.split('name="csrf" value="')[1].split('"')[0]
        synthetic = "wdk_" + "1" * 32
        assert browser.request("POST", "/save", {"csrf": token, "wardrift_key": synthetic})[0] == 303
        assert accounts.load(keys)["wardrift_key"] == synthetic
        assert browser.request("GET", "/?keys")[0] == 200
        assert not logs.exists()
    finally:
        server.stop()
