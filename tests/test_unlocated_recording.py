"""Local-only recordings never change geolocated upload observations."""
import csv
import errno
import io
from pathlib import Path
import threading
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
        drive.node_clock = lambda: now[0] - NOW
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


def delayed_ble(index, lag):
    return {"address": "02:00:00:01:%02X:%02X" % divmod(index, 256), "rssi": -60,
            "name": "Local BLE %d" % index, "address_type": 0, "lag": lag}


@pytest.mark.parametrize("mode", ["summary", "rows"])
@pytest.mark.parametrize("log_mode", ["track", "extremes"])
def test_delayed_nodes_before_first_fix_remain_local_after_fix_arrives(drives, mode, log_mode):
    drive, now, fix = drives(mode)
    drive.extremes = drive.tracker.extremes = log_mode == "extremes"
    drive._position()  # No usable fix when the recording starts.
    now[0] += 10
    fix[0] = FIX
    drive._position()
    now[0] += 5
    drive._wifi_sink([dict(net(), lag=10), dict(net(2), lag=0)], ADAPTER)
    drive._node_ble([delayed_ble(1, 10), delayed_ble(2, 0)])
    assert drive.status()["wifi"] == drive.status()["ble"] == 2
    drive.stop()

    positioned = list(csv.DictReader(drive.log_path.read_text().splitlines()[1:]))
    assert {row["MAC"] for row in positioned} == {net(2)["bssid"].lower(), delayed_ble(2, 0)["address"].lower()}
    assert {row["FirstSeen"] for row in positioned} == {"2026-01-01 00:00:15"}
    summary = {row["MAC"]: row for row in read(unlocated.summary_path(drive.log_path))}
    early = {net()["bssid"].lower(), delayed_ble(1, 10)["address"].lower()}
    for mac in early:
        assert summary[mac]["StrongestLatitude"] == summary[mac]["WeakestLongitude"] == ""
        assert summary[mac]["LogRows"] == "0"
        assert summary[mac]["FirstSeen"] == "2026-01-01 00:00:05"
    if mode == "rows":
        local = read(drive.local_paths[0])
        assert {row["MAC"] for row in local} == early
        assert {row["FirstSeen"] for row in local} == {"2026-01-01 00:00:05"}
    else:
        assert drive.local_rows == 0 and not drive.local_paths


@pytest.mark.parametrize("mode", ["summary", "rows"])
@pytest.mark.parametrize("log_mode", ["track", "extremes"])
def test_delayed_nodes_from_gps_gap_stay_local_but_covered_sightings_keep_positions(drives, mode, log_mode):
    drive, now, fix = drives(mode)
    drive.extremes = drive.tracker.extremes = log_mode == "extremes"
    fix[0] = FIX
    drive._position()
    now[0] += 10
    fix[0] = {}
    drive._position()
    now[0] += 10
    fix[0] = dict(FIX, latitude=11.0)
    drive._position()
    now[0] += 5
    # Heard at 5 (covered), 15 (gap), 23 (recovered), 10 (gap starts), and 20 (fix returns).
    lags = {1: 20, 2: 10, 3: 2, 4: 15, 5: 5}
    drive._wifi_sink([dict(net(i), lag=lag) for i, lag in lags.items()], ADAPTER)
    drive._node_ble([delayed_ble(i, lag) for i, lag in lags.items()])
    assert drive.status()["wifi"] == drive.status()["ble"] == 5
    drive.stop()

    positioned = {row["MAC"]: row for row in csv.DictReader(drive.log_path.read_text().splitlines()[1:])}
    expected = {mac.lower() for i in (1, 3, 5) for mac in (net(i)["bssid"], delayed_ble(i, 0)["address"])}
    unlocated_macs = {mac.lower() for i in (2, 4) for mac in (net(i)["bssid"], delayed_ble(i, 0)["address"])}
    assert set(positioned) == expected
    assert positioned[net(1)["bssid"].lower()]["CurrentLatitude"] == "10.0000000"
    assert positioned[delayed_ble(3, 0)["address"].lower()]["CurrentLatitude"] == "11.0000000"
    summary = {row["MAC"]: row for row in read(unlocated.summary_path(drive.log_path))}
    assert len(summary) == 10
    assert all(summary[mac]["LogRows"] == "0" and summary[mac]["StrongestLatitude"] == ""
               for mac in unlocated_macs)
    if mode == "rows":
        assert {row["MAC"] for row in read(drive.local_paths[0])} == unlocated_macs
    else:
        assert not drive.local_paths


def test_default_off_still_omits_delayed_nodes_heard_before_first_fix(drives):
    drive, now, fix = drives("off")
    drive._position()
    now[0] += 10
    fix[0] = FIX
    drive._position()
    now[0] += 5
    drive._wifi_sink([dict(net(), lag=20)], ADAPTER)
    drive._node_ble([delayed_ble(1, 20)])
    drive.stop()
    assert drive.tracker.summary()["wifi"] == drive.tracker.summary()["ble"] == 0
    assert not drive.log_paths and not drive.local_paths and not drive._local_fix_coverage.periods


@pytest.mark.parametrize("mode", ["summary", "rows"])
def test_timed_nodes_cannot_bridge_known_no_fix_boundaries(drives, mode):
    drive, now, fix = drives(mode)
    drive._position()
    now[0] += 10
    fix[0] = FIX
    drive._position()
    now[0] += 1

    def interval(index, oldest, latest):
        return dict(net(index), observation_oldest_monotonic=oldest, observation_latest_monotonic=latest,
                    observation_uncertainty_ms=round((latest - oldest) * 1000))

    # These are close enough to a fix for normal timed placement, but the first was heard before that fix.
    drive._wifi_sink([interval(1, 9.4, 9.8), interval(2, 10.2, 10.4)], ADAPTER)
    now[0] = NOW + 20
    fix[0] = {}
    drive._position()
    now[0] = NOW + 30
    fix[0] = FIX
    drive._position()
    now[0] += 1
    drive._wifi_sink([interval(3, 29.4, 29.8), interval(4, 30.2, 30.4)], ADAPTER)
    drive.stop()
    positioned = list(csv.DictReader(drive.log_path.read_text().splitlines()[1:]))
    assert {row["MAC"] for row in positioned} == {net(i)["bssid"].lower() for i in (2, 4)}
    summary = {row["MAC"]: row for row in read(unlocated.summary_path(drive.log_path))}
    assert len(summary) == 4
    assert all(summary[net(i)["bssid"].lower()]["LogRows"] == "0" for i in (1, 3))
    assert drive.local_rows == (2 if mode == "rows" else 0)


def test_local_fix_coverage_bounds_history_and_forgets_clock_reversal():
    coverage = engine._LocalFixCoverage()
    for i in range(2000):
        coverage.observe(i / 1000, i % 2 == 0)
    assert len(coverage.periods) == engine.FIX_HISTORY
    assert not coverage.contains(0.0) and coverage.contains(1.998)
    assert not coverage.contains(1.999)
    assert not coverage.contains(1.996, 1.998)  # Both endpoints valid, but a known gap lies between them.
    coverage.observe(50.0, True)
    assert coverage.periods == [(50.0, None)]
    assert not coverage.contains(20.0) and coverage.contains(50.0)
    coverage.observe(100.0, True)
    assert coverage.periods == [(60.0, None)]
    assert not coverage.contains(59.0) and coverage.contains(80.0)
    coverage.observe(10.0, False)
    assert coverage.periods == [] and not coverage.contains(80.0)


@pytest.mark.parametrize("mode", ["summary", "rows"])
@pytest.mark.parametrize("earlier_usable,later_usable", [(True, True), (True, False), (False, True)])
def test_concurrent_fix_snapshots_preserve_prior_coverage_and_order_outages(
        drives, mode, earlier_usable, later_usable):
    drive, now, fix = drives(mode)
    fix[0] = FIX
    drive._position()
    now[0] += 2
    fix[0] = {}
    drive._position()
    now[0] += 2
    fix[0] = FIX
    drive._position()

    reading, release, competing, second_snapshot = (threading.Event() for _ in range(4))
    actual_lock = drive._position_lock
    errors = []

    class ObservedLock:
        def __enter__(self):
            if threading.current_thread().name == "later-position":
                competing.set()
            return actual_lock.__enter__()

        def __exit__(self, *args):
            return actual_lock.__exit__(*args)

    def snapshot():
        name = threading.current_thread().name
        if name == "earlier-position":
            result = dict(FIX) if earlier_usable else {}
            reading.set()
            if not release.wait(5):
                raise RuntimeError("Earlier snapshot was not released")
            return result
        if name == "later-position":
            second_snapshot.set()
            return dict(FIX) if later_usable else {}
        return dict(fix[0])

    def sample():
        try:
            drive._position()
        except BaseException as exc:
            errors.append(exc)

    drive._position_lock = ObservedLock()
    drive.gps.snapshot = snapshot
    drive.node_clock = lambda: {"earlier-position": 10.0, "later-position": 11.0}.get(
        threading.current_thread().name, now[0] - NOW)
    now[0] = NOW + 11
    threads = [threading.Thread(target=sample, name=name)
               for name in ("earlier-position", "later-position")]
    try:
        threads[0].start()
        assert reading.wait(5)
        threads[1].start()
        assert competing.wait(5)
        # A later reader cannot collect a fix that the delayed older result could overwrite.
        assert not second_snapshot.is_set()
    finally:
        release.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(5)
    assert not errors and not any(thread.is_alive() for thread in threads)
    assert second_snapshot.is_set()
    assert drive._local_fix_coverage.contains(1)  # A finalized interval is retained.
    assert not drive._local_fix_coverage.contains(3)  # A known older outage stays a gap.
    assert drive._local_fix_coverage.contains(5)
    assert drive._local_fix_coverage.contains(10.5) is earlier_usable
    assert drive._local_fix_coverage.contains(11.5) is later_usable

    now[0], fix[0] = NOW + 13, FIX
    drive._position()
    now[0] += 1
    lags = {1: 13, 2: 9, 3: 3.5, 4: 2.5}
    drive._wifi_sink([dict(net(i), lag=lag) for i, lag in lags.items()], ADAPTER)
    drive._node_ble([delayed_ble(i, lag) for i, lag in lags.items()])
    drive.stop()
    expected = {1, 2} | ({3} if earlier_usable else set()) | ({4} if later_usable else set())
    positioned = list(csv.DictReader(drive.log_path.read_text().splitlines()[1:]))
    assert {row["MAC"] for row in positioned} == {
        mac.lower() for i in expected for mac in (net(i)["bssid"], delayed_ble(i, 0)["address"])}


def test_default_off_does_not_serialize_position_reads_for_local_recording(drives):
    drive, _, fix = drives("off")

    class UnusedLock:
        def __enter__(self):
            raise AssertionError("Default Off must bypass the local-recording snapshot lock")

        def __exit__(self, *args):
            pass

    drive._position_lock = UnusedLock()
    fix[0] = FIX
    assert drive._position()[2] == FIX
    assert not drive.waiting and not drive._local_fix_coverage.periods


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
