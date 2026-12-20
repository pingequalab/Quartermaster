"""Saved radio uploads remain discoverable beside the live viewers and local captures."""

from types import SimpleNamespace

import pytest

from quartermaster.online import uploads
from quartermaster.ui import lora_screens, screens, sky_screens
from tests.fakes import Display, Fleet, plane
from tests.test_ui import KEYS, hear, heard_meshtastic, make_app, mesh_app, press, screen_text, sky_app


def saved_files(app):
    paths = {}
    for kind, suffix in (("wifi", "wigle.csv"), ("aircraft", "aircraft.json.gz"), ("mesh", "mesh.json.gz")):
        path = app.logs_dir / ("quartermaster_20261215-120000." + suffix)
        path.write_bytes(b"saved fixture\n")
        paths[kind] = path
    app.stale()
    return paths


@pytest.mark.parametrize("size", [0, 128, 240])
def test_saved_log_types_filter_the_same_files_on_every_display(tmp_path, monkeypatch, size):
    if size:
        monkeypatch.setattr(Display, "profile", "st7735-128" if size == 128 else "st7789-240", raising=False)
        monkeypatch.setattr(Display, "width", size, raising=False)
        monkeypatch.setattr(Display, "height", size, raising=False)
    app = make_app(tmp_path, keys=KEYS)
    paths = saved_files(app)
    app.push(screens.Logs())
    assert len(app.screen.files(app)) == 3
    for kind in ("wifi", "aircraft", "mesh", "all"):
        if app.square:
            press(app, "TAB")
            labels = [label for label, _ in app.square.actions]
            press(app, *["DOWN"] * labels.index("Type"), "ENTER")
        else:
            press(app, "TAB")
        assert app.screen.kind == kind
        assert {entry["path"] for entry in app.screen.files(app)} == (
            set(paths.values()) if kind == "all" else {paths[kind]})


def test_captures_open_wardrive_aircraft_uploads_without_converting_raw_files(tmp_path, drawn):
    app = make_app(tmp_path, keys=KEYS)
    paths = saved_files(app)
    folder = tmp_path / "aircraft"
    folder.mkdir()
    capture = folder / "quartermaster_20261215-120000.track.csv"
    capture.write_text("Time,ICAO,Latitude,Longitude\n")
    app.push(sky_screens.Captures(SimpleNamespace(folder=folder)))
    assert ("U", "Upload logs") in app.screen.hints(app)
    before = capture.read_bytes()
    press(app, "U")
    assert isinstance(app.screen, screens.Logs) and app.screen.kind == "aircraft"
    assert [entry["path"] for entry in app.screen.files(app)] == [paths["aircraft"]]
    assert "WDGWars + Wardrift" in screen_text(app, drawn)
    assert capture.read_bytes() == before


def test_local_capture_alone_does_not_claim_to_be_an_uploadable_aircraft_log(tmp_path, drawn):
    app = make_app(tmp_path)
    app.push(sky_screens.Captures(SimpleNamespace(folder=tmp_path / "aircraft")))
    press(app, "U")
    text = screen_text(app, drawn)
    assert "No aircraft wardrive logs" in text and "separate local files" in text
    assert not app.screen.files(app)


def test_saved_mesh_logs_open_without_starting_a_live_radio(tmp_path):
    app = make_app(tmp_path)
    paths = saved_files(app)
    lora_screens.LoraMenu.open(app, "logs")
    assert isinstance(app.screen, screens.Logs) and app.screen.kind == "mesh"
    assert [entry["path"] for entry in app.screen.files(app)] == [paths["mesh"]]
    assert app.lora is None and not app.wardriving


@pytest.mark.parametrize("kind", ["aircraft", "mesh"])
def test_filtered_upload_uses_the_selected_radio_log(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path, keys=KEYS)
    paths = saved_files(app)
    requested = []
    monkeypatch.setattr(app, "upload_now", lambda name=None: requested.append(name))
    app.push(screens.Logs(kind))
    assert ("U", "Upload this log") in app.screen.hints(app)
    press(app, "U")
    assert requested == [paths[kind].name]


def test_all_logs_upload_remains_available_when_local_row_is_highlighted(tmp_path, monkeypatch):
    app = make_app(tmp_path, keys=KEYS)
    paths = saved_files(app)
    files = app.log_files()
    local = dict(files[0], name="quartermaster_20261215-130000.nofix.csv", local=True)
    files.append(local)
    monkeypatch.setattr(app, "log_files", lambda: files)
    requested = []
    monkeypatch.setattr(app, "upload_now", lambda name=None: requested.append(name))
    app.push(screens.Logs())
    app.screen.index = len(files) - 1
    assert ("U", "Upload all saved") in app.screen.hints(app)
    press(app, "U")
    assert requested == [None]
    assert set(paths) == {"wifi", "aircraft", "mesh"}


def test_individual_log_hints_distinguish_initial_upload_and_rejected_retry(tmp_path):
    app = make_app(tmp_path, keys=KEYS)
    paths = saved_files(app)
    entry = next(item for item in app.log_files() if item["path"] == paths["aircraft"])
    detail = screens.LogDetail(entry)
    assert ("U", "Upload this log") in detail.hints(app)
    app.uploader.ledger.record(entry["name"], "wdgwars", uploads.Outcome(uploads.REJECTED, "Refused"),
                               app.uploader.clock())
    assert ("U", "Retry this log") in detail.hints(app)


@pytest.mark.parametrize("queued, expected", [(0, "No uploads queued. Check log status."),
                                               (2, "Queued: 2 uploads"), (None, "Uploading now")])
def test_manual_upload_toast_reports_admission_not_immediate_network_activity(tmp_path, monkeypatch, queued, expected):
    app = make_app(tmp_path, keys=KEYS)
    saved_files(app)
    requested = []
    monkeypatch.setattr(app.uploader, "send_again", lambda name=None: requested.append(name) or queued)
    app.upload_now("quartermaster_20261215-120000.aircraft.json.gz")
    assert requested == ["quartermaster_20261215-120000.aircraft.json.gz"]
    assert app.toast_text == expected


def test_accepted_job_checks_are_not_presented_as_new_file_submissions():
    from quartermaster.ui.screens.uploads import headline
    status = {"current": ("quartermaster_20261215-120000.aircraft.json.gz", "wdgwars"),
              "current_action": "poll"}
    assert headline(status, 0)[0] == "Checking upload progress at WDGWars"
    status["current_action"] = "submit"
    assert headline(status, 0)[0] == "Sending 20261215-120000 to WDGWars"


def test_failed_manual_queue_write_reports_storage_instead_of_empty_work(tmp_path, monkeypatch):
    app = make_app(tmp_path, keys=KEYS)
    saved_files(app)
    monkeypatch.setattr(app.uploader, "send_again", lambda name=None: 0)
    status = app.upload_status()
    status["queue_error"] = "The queue cannot be saved"
    monkeypatch.setattr(app, "upload_status", lambda: status)
    app.upload_now()
    assert app.toast_text == "Upload queue could not be saved. Check storage."
    assert not app.sent


@pytest.mark.parametrize("kind", ["aircraft", "mesh"])
def test_wifi_credentials_do_not_appear_to_enable_aircraft_or_mesh_uploads(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path, keys={key: value for key, value in KEYS.items() if key.startswith("wigle")})
    saved_files(app)
    requested = []
    monkeypatch.setattr(app, "upload_now", lambda name=None: requested.append(name))
    app.push(screens.Logs(kind))
    press(app, "U")
    assert requested == []
    assert app.toast_text == "Add a WDGWars or Wardrift key under Settings > Keys"


def test_mesh_log_keeps_the_service_reason_for_no_eligible_nodes(tmp_path, drawn):
    app = make_app(tmp_path, keys=KEYS)
    paths = saved_files(app)
    reason = "Nothing to send. No node gave its own position"
    app.uploader.ledger.record(paths["mesh"].name, "wdgwars", uploads.Outcome(uploads.NOTHING, reason),
                               app.uploader.clock())
    entry = next(item for item in app.log_files() if item.get("mesh"))
    detail = screens.LogDetail(entry)
    assert any(row[:2] == ("WDGWars", reason) for row in detail.rows(app))
    app.push(detail)
    assert app.screen.title == "MESH LOG"


def test_an_active_log_is_never_sent_from_the_filtered_list(tmp_path, monkeypatch):
    app = make_app(tmp_path, keys=KEYS)
    paths = saved_files(app)
    monkeypatch.setattr(app, "active_log", lambda: paths["wifi"])
    app.stale()
    app.push(screens.Logs("wifi"))
    press(app, "U")
    assert app.toast_text == "Still recording. It is sent after the wardrive stops."
    assert not app.sent


@pytest.mark.parametrize("kind", ["aircraft", "mesh"])
def test_normal_wardrive_companion_records_are_saved_and_never_described_as_empty(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(Fleet, "found", [])
    app = sky_app(tmp_path, adsb=True, keys=KEYS) if kind == "aircraft" else mesh_app(tmp_path, keys=KEYS)
    press(app, "W")
    if kind == "aircraft":
        hear(app, plane("a1b2c3", 25.2, -77.7))
    else:
        heard_meshtastic(app, 0xA1B2C3D4)
    assert app.drive.log_path is None and not app.drive.lora_only
    press(app, "ENTER")
    assert "Nothing has been logged" not in app.screen.detail
    assert "saved and sent" in app.screen.detail
    app.ask_discard_wardrive()
    assert ("1 aircraft" if kind == "aircraft" else "1 mesh node") in app.screen.detail
    assert "0 networks" not in app.screen.detail
    app.stop_wardrive()
    app.push(screens.Logs(kind))
    entries = app.screen.files(app)
    assert len(entries) == 1 and entries[0]["path"].is_file()
    assert entries[0][kind] is True
    press(app, "ENTER")
    assert isinstance(app.screen, screens.LogDetail)
