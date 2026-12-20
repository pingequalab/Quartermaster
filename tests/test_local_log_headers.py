"""Local-only log lists explain their destination without replacing mixed upload status."""

import pytest

from quartermaster.logbook import wigle
from quartermaster.online import uploads
from quartermaster.ui import gfx, screens
from quartermaster.ui.screens.base import TOP
from quartermaster.ui.screens.uploads import headline
from tests.fakes import FIX
from tests.test_core import NOW
from tests.test_ui import KEYS, make_app


LOCAL = "Local records without GPS are never uploaded"


def save_local(app, suffix="summary.csv"):
    path = app.logs_dir / ("quartermaster_20261215-120000." + suffix)
    path.write_text("MAC,Type\n02:00:00:00:00:01,WIFI\n", encoding="utf-8")
    app.stale()
    return path


def save_positioned(app):
    path = app.logs_dir / "quartermaster_20261215-130000.wigle.csv"
    writer = wigle.WigleWriter(path)
    writer.write("WIFI", {"mac": "02:00:00:00:00:02", "name": "Test network"}, -60, FIX, NOW)
    writer.close()
    app.stale()


def rendered(app, monkeypatch):
    found, put = [], gfx.Canvas.put

    def capture(canvas, xy, text, face, fill=gfx.TEXT, anchor="la", *, direction=None):
        if canvas.image.size == (320, 170):
            found.append((xy, str(text), canvas.ink(xy, text, face, anchor, direction=direction)))
        return put(canvas, xy, text, face, fill, anchor, direction=direction)

    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "put", capture)
        image = app.compose()
    assert image.size == (320, 170)
    return image, found, [text for (x, y), text, bounds in found if TOP - 2 <= y < TOP + 11]


@pytest.mark.parametrize("kind", ["all", "wifi"])
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("suffix", ["summary.csv", "nofix.csv"])
def test_local_only_header_uses_full_width_without_upload_labels(tmp_path, monkeypatch, kind, configured, suffix):
    app = make_app(tmp_path, keys=KEYS if configured else None)
    try:
        path = save_local(app, suffix)
        app.push(screens.Logs(kind))
        assert app.upload_status()["files"] == 0  # Local files remain excluded from upload accounting.
        image, found, header = rendered(app, monkeypatch)
        assert header == [LOCAL]
        assert all(text not in ("Automatic", "Manual", "WiGLE", "WDG", "DRIFT",
                                "WiGLE + WDGWars + Wardrift") for _, text, _ in found)
        row = next(row for row in found if row[1] == LOCAL)
        assert row[0] == (8, TOP - 2) and 8 <= row[2][0] <= row[2][1] <= 312
        assert any(text == "LOCAL" for _, text, _ in found)
        assert not any(key == "U" for key, _ in app.screen.hints(app))
        assert path not in app.uploader.logs() and uploads.sites(path.name) == ()
        detail = screens.LogDetail(app.screen.files(app)[0])
        assert not any(key == "U" for key, _ in detail.hints(app))
        assert app.screen.VISIBLE == 6 and app.screen.LIST_TOP == TOP + 24
        image.save(tmp_path / (kind + "-local.png"))
    finally:
        app.shutdown()


@pytest.mark.parametrize("kind", ["all", "wifi"])
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("automatic", [False, True])
def test_normal_and_mixed_lists_keep_the_existing_upload_header(
        tmp_path, monkeypatch, kind, configured, mixed, automatic):
    app = make_app(tmp_path, keys=KEYS if configured else None, auto_upload=automatic)
    try:
        save_positioned(app)
        if mixed:
            save_local(app)
        app.push(screens.Logs(kind))
        status = app.upload_status()
        for index, entry in enumerate(app.screen.files(app)):
            app.screen.index = index
            expected = headline(status, app.uploader.clock(), "Press U to send")[0] if kind == "all" else \
                "WiGLE + WDGWars + Wardrift"
            _, found, header = rendered(app, monkeypatch)
            assert header == [expected, "Automatic" if automatic else "Manual"]
            assert LOCAL not in header
            assert {"WiGLE", "WDG", "DRIFT"}.issubset({text for _, text, _ in found})
            expected_send = [("U", "Upload all saved")] if kind == "all" else \
                [] if entry.get("local") else [("U", "Upload this log")]
            assert [(key, label) for key, label in app.screen.hints(app) if key == "U"] == expected_send
            if entry.get("local"):
                assert entry["path"] not in app.uploader.logs() and uploads.sites(entry["name"]) == ()
    finally:
        app.shutdown()


@pytest.mark.parametrize("kind", ["all", "wifi"])
def test_active_local_recording_keeps_local_header_and_rec_badge(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path, keys=KEYS)
    try:
        path = save_local(app)
        monkeypatch.setattr(app, "is_active_log", lambda candidate: candidate == path)
        app.stale()
        app.push(screens.Logs(kind))
        _, found, header = rendered(app, monkeypatch)
        assert header == [LOCAL] and any(text == "REC" for _, text, _ in found)
        assert not any(key == "U" for key, _ in app.screen.hints(app))
        assert app.upload_status()["files"] == 0 and path not in app.uploader.logs()
    finally:
        app.shutdown()


@pytest.mark.parametrize("kind", ["all", "wifi"])
def test_empty_list_retains_its_existing_message(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path)
    try:
        app.push(screens.Logs(kind))
        _, found, _ = rendered(app, monkeypatch)
        words = {text for _, text, _ in found}
        assert ("No wardrives saved yet" if kind == "all" else "No Wi-Fi / BT logs yet") in words
        assert LOCAL not in words
    finally:
        app.shutdown()


@pytest.mark.parametrize("configured", [False, True])
def test_wifi_filter_header_uses_visible_local_files_when_other_log_types_exist(tmp_path, monkeypatch, configured):
    app = make_app(tmp_path, keys=KEYS if configured else None)
    try:
        save_local(app)
        (app.logs_dir / "quartermaster_20261215-130000.aircraft.json.gz").write_bytes(b"saved aircraft fixture\n")
        app.stale()
        app.push(screens.Logs("wifi"))
        assert len(app.log_files()) == 2 and len(app.screen.files(app)) == 1
        assert rendered(app, monkeypatch)[2] == [LOCAL]
    finally:
        app.shutdown()
