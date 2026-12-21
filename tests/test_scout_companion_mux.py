"""A valid Companion approval reserves header pins before ordinary startup work."""

from copy import deepcopy
from functools import partial
from types import SimpleNamespace

import pytest

from quartermaster import __main__ as entry
from quartermaster.lora import sx1262, usbstick
from quartermaster.nodes.scout_companion import CompanionProfile
from quartermaster.nodes.scout_companion_profile import companion_reserved
from quartermaster.nodes.scout_managed import FirmwareProfile
from quartermaster.system import config, hardware
from quartermaster.ui import screens
from tests import test_ui
from tests.fakes import Display


@pytest.mark.parametrize("profile,expected", [
    (None, False), (object(), False), (FirmwareProfile("1.3.2-scout-gpio-exp.3", accepted=True), False),
    (CompanionProfile(), False), (CompanionProfile(accepted=True, firmware="other"), False),
    (CompanionProfile(accepted=True, source_commit="other"), False),
    (CompanionProfile(accepted=True), True),
])
def test_only_exact_valid_companion_approval_reserves_header(profile, expected):
    assert companion_reserved(profile, cardputer=True) is expected
    for cardputer in (False, "cardputer", None):
        assert companion_reserved(profile, cardputer=cardputer) is False


def approved_app(tmp_path, monkeypatch, **settings):
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, scout_profile=CompanionProfile(accepted=True)))
    return test_ui.make_app(tmp_path, **settings)


@pytest.mark.parametrize("lora", ["auto", False])
@pytest.mark.parametrize("top_usb", [True, False])
def test_app_startup_never_probes_cap_or_switches_companion_mux(tmp_path, monkeypatch, lora, top_usb):
    routed = []
    monkeypatch.setattr(hardware, "set_top_usb", lambda on: routed.append(on))
    app = approved_app(tmp_path, monkeypatch, top_usb=top_usb, lora=lora,
                       top_port="gps", gps_source="auto", scout_scan_band="5", deep_scan=False)
    before, gps = deepcopy(app.cfg), app.gps.snapshot()
    cap = app.cap.cap
    cap.spi = tmp_path / "present-spi"
    cap.spi.touch()
    cap.radio_class = lambda *_: pytest.fail("Companion reservation must exclude LoRa GPIO probing")
    assert app.companion_top_reserved and app.top_usb.reserved and cap.reserved
    assert app.top_usb.want is top_usb and not app.top_usb.on
    # Startup, periodic discovery, explicit LoRa choices and the independent
    # LoRa-off TopUsb probe must all respect the same reservation.
    for wanted in (True, False):
        cap.start(wanted)
        cap.look()
        assert not cap.look_again()
        app.top_usb.sync()
    cap.state = sx1262.OFF
    app.top_usb.sync()
    with pytest.raises(sx1262.RadioError):
        cap.radio()
    assert cap._thread is None and app.top_usb._probe is None and not routed
    assert app.cfg == before and app.gps.snapshot() == gps
    assert app.cfg["deep_scan"] is False


def test_replacement_cap_keeps_effective_reservation_and_saved_usb_preference(tmp_path, monkeypatch):
    app = approved_app(tmp_path, monkeypatch, top_usb=True)
    cap = sx1262.Cap()
    app.cap = cap
    assert app.cap.cap is cap and cap.reserved and cap.state == sx1262.ABSENT
    assert app.top_usb.reserved and app.top_usb.want and app.cfg["top_usb"] is True


def test_settings_show_paused_and_cannot_change_companion_ownership(tmp_path, monkeypatch):
    app = approved_app(tmp_path, monkeypatch, top_usb=True)
    before = deepcopy(app.cfg)
    monkeypatch.setattr(app, "save", lambda: pytest.fail("A paused choice must not rewrite saved settings"))
    monkeypatch.setattr(hardware, "set_top_usb", lambda *_: pytest.fail("A paused choice must not reroute pins"))
    for key, value in (("top_usb", False), ("top_usb", True), ("top_board", "babelfin"),
                       ("top_module", "c5-node")):
        assert screens.Settings.value(app, key) == "Paused"
        app.change(key, value)
        assert app.toast_text == "Paused · Pingequa Companion"
        assert app.cfg == before
    assert not app.top_board.active


@pytest.mark.parametrize("saved_board", ["babelfin", "cardconverter-v2", "palpack"])
def test_companion_does_not_prepare_a_conflicting_saved_top_board(tmp_path, monkeypatch, saved_board):
    app = approved_app(tmp_path, monkeypatch, top_board=saved_board, top_module="c5-node", top_usb=True)
    monkeypatch.setattr(hardware, "set_top_usb", lambda *_: pytest.fail("Saved adapter cannot reroute Companion"))
    assert app.cfg["top_board"] == saved_board and app.top_board.selected == "standard"
    assert not app.top_board.active and not app.top_board.node_enabled and not app.top_board.gps_enabled
    app.top_board.prepare()
    app.top_board.close()
    assert app.cfg["top_usb"] is True and app.top_usb.reserved


@pytest.mark.parametrize("profile", [None, FirmwareProfile("1.3.2-scout-gpio-exp.3", accepted=True), CompanionProfile(),
                                    CompanionProfile(accepted=True, firmware="wrong")])
def test_ordinary_and_flow2_usb_routing_is_unchanged(tmp_path, monkeypatch, profile):
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, scout_profile=profile))
    app = test_ui.make_app(tmp_path, top_usb=True)
    assert not app.companion_top_reserved and not app.top_usb.reserved and not app.cap.cap.reserved
    routed = []
    app.top_usb.switch = routed.append
    app.cap.cap.state = sx1262.ABSENT
    app.top_usb.sync()
    app.top_usb.set(False)
    assert routed == [True, False]


@pytest.mark.parametrize("display_profile", ["st7735-128", "st7789-240", "r36max"])
def test_companion_argument_cannot_reserve_another_platform(tmp_path, monkeypatch, display_profile):
    monkeypatch.setattr(Display, "profile", display_profile)
    monkeypatch.setattr(Display, "width", 128 if display_profile == "st7735-128" else 240, raising=False)
    app = approved_app(tmp_path, monkeypatch, top_usb=True)
    assert app._scout_profile is None and not app.companion_top_reserved and not app.top_usb.reserved


def test_companion_probe_skips_cap_and_keeps_existing_gps_discovery(monkeypatch, capsys):
    cfg = dict(config.DEFAULTS, top_usb=True, top_board="standard")
    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
    monkeypatch.setattr(hardware, "stalled_usb_adapters", lambda: [])
    ports = []
    monkeypatch.setattr(hardware, "gps_candidates", lambda **kw: ports.append(kw) or [])
    monkeypatch.setattr(usbstick, "find", lambda: [])
    monkeypatch.setattr(sx1262, "Cap", lambda *a, **kw: pytest.fail("Probe must not construct the incompatible cap"))
    before = deepcopy(cfg)
    assert entry.main(["--probe"], scout_profile=CompanionProfile(accepted=True)) == 0
    assert ports == [{"cardputer": True}] and cfg == before
    assert "Pingequa Companion approved; top USB and LoRa cap probes paused" in capsys.readouterr().out


def test_companion_entry_passes_reserved_cap_before_app_start(tmp_path, monkeypatch):
    from quartermaster.logbook import gnss, wigle
    from quartermaster.modes import engine
    from quartermaster.system import faults
    from quartermaster.ui import app as app_module, display, keys

    profile = CompanionProfile(accepted=True)
    cfg = dict(config.DEFAULTS, top_usb=True, top_board="palpack", gps_source="auto")
    before = deepcopy(cfg)
    seen = []

    class Gps:
        def __init__(self, source, candidates=None, rails=None, power=True):
            self.source, self.candidates, self.rails, self.power = source, candidates, rails, power

        def run(self, stopped):
            stopped.wait()

    def build_app(*args, cap, scout_profile, **kwargs):
        assert cap.reserved and cap.cardputer and scout_profile is profile
        assert args[2].source == "auto" and args[3] == before
        assert not hasattr(args[2], "allow_uart")  # No adapter override of the existing GPS path.
        seen.append(cap)
        return SimpleNamespace(logs_dir=tmp_path, run=lambda: None)

    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setattr(entry.signal, "signal", lambda *_: None)
    monkeypatch.setattr(display, "FramebufferDisplay", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(keys, "EvdevInput", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(gnss, "GPS", Gps)
    monkeypatch.setattr(app_module, "App", build_app)
    monkeypatch.setattr(app_module, "HardwareWatch", lambda **_: None)
    monkeypatch.setattr(engine, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(faults, "path", tmp_path / "errors.log")
    monkeypatch.setattr(wigle, "prune_empty", lambda _: None)
    monkeypatch.setattr(hardware, "set_top_usb", lambda *_: pytest.fail("Startup cannot change Companion routing"))
    assert entry.main(["--no-splash"], scout_profile=profile) == 0
    assert len(seen) == 1 and cfg == before
