"""Shared preview scenes must remain offline and restore the sample application."""

from PIL import Image
import pytest

from quartermaster.ui import gfx, screens
from tools import render_screens


@pytest.mark.parametrize("display,dimensions", [(None, (320, 170)),
    (render_screens.Hat("st7735-128", 128), (128, 128)),
    (render_screens.Hat("st7789-240", 240), (240, 240))])
def test_shared_fixtures_render_real_device_dimensions_and_restore_state(tmp_path, monkeypatch, display, dimensions):
    monkeypatch.setattr(render_screens.tones, "find_player", lambda: None)
    app = render_screens.build(tmp_path, display)
    cfg, adapters, stack = dict(app.cfg), app.hw.adapters, tuple(app.stack)
    state, radio_status, priority_status = app.recon.state, app.recon.radio_status, app.recon._channel_priority_status
    shots = {}

    def forbid(*args, **kwargs):
        pytest.fail("A preview must not start scanning or acquire radio ownership")

    monkeypatch.setattr(app.recon, "start", forbid)
    monkeypatch.setattr(app.nodes, "begin_channel_shares", forbid)

    def shot(name):
        assert isinstance(app.screen, screens.Hardware)
        shots[name] = app.compose()
        assert shots[name].size == dimensions

    try:
        render_screens.shared_screens(app, shot)
        assert tuple(shots) == ("shared-preparing", "shared-active", "shared-reassigning", "shared-degraded",
                                "shared-recovering", "shared-fallback")
        assert len({image.tobytes() for image in shots.values()}) == 6
        assert app.cfg == cfg and app.hw.adapters is adapters and tuple(app.stack) == stack
        assert (app.recon.state, app.recon.radio_status, app.recon._channel_priority_status) == (
            state, radio_status, priority_status)
    finally:
        app.shutdown()


def test_shared_fixture_cleanup_also_runs_after_a_failed_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(render_screens.tones, "find_player", lambda: None)
    app = render_screens.build(tmp_path)
    cfg, adapters, stack = dict(app.cfg), app.hw.adapters, tuple(app.stack)
    original = app.recon.state, app.recon.radio_status, app.recon._channel_priority_status
    try:
        with pytest.raises(RuntimeError, match="capture"):
            render_screens.shared_screens(app, lambda _: (_ for _ in ()).throw(RuntimeError("capture")))
        assert app.cfg == cfg and app.hw.adapters is adapters and tuple(app.stack) == stack
        assert (app.recon.state, app.recon.radio_status, app.recon._channel_priority_status) == original
    finally:
        app.shutdown()


def test_shared_preview_export_never_overwrites_an_existing_picture(tmp_path, monkeypatch):
    monkeypatch.setattr(render_screens.tones, "find_player", lambda: None)
    out = tmp_path / "pictures"
    target = out / "shared" / "cardputer" / "shared-preparing.png"
    target.parent.mkdir(parents=True)
    Image.new("RGB", (gfx.W, gfx.H), (12, 34, 56)).save(target)
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        render_screens.shared_previews(tmp_path / "samples", out)
    assert target.read_bytes() == before
