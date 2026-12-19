"""Automatic host roles stay inside Cardputer wardriving and preserve user choices."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.modes import engine
from tests.test_scan_roles import INTERNAL, USB, OTHER


def mode(**changes):
    args = dict(display_profile="cardputer", lora_only=False, cfg={}, _scan_roles=None, guard=None,
                adapters=[INTERNAL, USB, OTHER], _unparked=lambda adapters: adapters,
                _usb_connection_status=lambda: {"wlan1": "held", "wlan2": "already-blocked"})
    args.update(changes)
    return SimpleNamespace(**args)


@pytest.mark.parametrize("changes", [
    {"display_profile": "waveshare-1.44"}, {"display_profile": "waveshare-1.3"},
    {"display_profile": "desktop"}, {"lora_only": True},
    {"cfg": {"deep_scan": True}}, {"cfg": {"deep_scan": "debug"}},
    {"cfg": {"direct_scan": True}}, {"cfg": {"radio_tuning": True}},
    {"cfg": {"wifi_bands": "5+6"}},
])
def test_other_profiles_explicit_modes_and_global_band_choices_are_untouched(changes, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("automatic role must not start here")
    monkeypatch.setattr(engine.scan_roles, "Roles", never)
    subject = mode(**changes)
    before = deepcopy(subject.cfg)
    assert engine.Wardrive._automatic_roles(subject, subject.adapters) is subject.adapters
    assert subject.cfg == before and subject._scan_roles is None


def test_new_policy_cannot_change_monitor_scout_gps_or_existing_settings(monkeypatch):
    cfg = {"deep_scan": False, "direct_scan": False, "radio_tuning": False, "wifi_bands": "all",
           "wifi_pause": 0.0, "scout_scan_band": "5", "scout_role": "scanner", "gps_source": "auto",
           "drive_alert_volume": "high", "ble_source": "auto"}
    before = deepcopy(cfg)
    calls = []
    class Plan:
        def __init__(self, adapters, held):
            calls.append((list(adapters), held))
        def attach(self, adapters, available):
            calls.append((list(adapters), list(available)))
            return adapters
    monkeypatch.setattr(engine.scan_roles, "Roles", Plan)
    subject = mode(cfg=cfg)
    assert engine.Wardrive._automatic_roles(subject, subject.adapters) is subject.adapters
    assert calls[0][1]("wlan1") and calls[0][1]("wlan2") and not calls[0][1]("wlan0")
    assert cfg == before


@pytest.mark.parametrize("selected", ["internal", "external", ["wlan1", "wlan2"]])
def test_explicit_radio_selection_is_respected_before_allocation(selected):
    subject = mode(cfg={"wifi_adapters": selected})
    chosen = engine.Wardrive._chosen_adapters(subject)
    result = engine.Wardrive._automatic_roles(subject, chosen)
    assert result == chosen
    assert not any("scan_freqs" in a or "helper" in a for a in result)
    if selected == "internal":
        assert chosen == [INTERNAL]
    else:
        assert chosen == [USB, OTHER]


def test_disabled_internal_never_supplies_an_assumed_24_ghz_keeper():
    internal = dict(INTERNAL, radio_id="wifi:" + "3" * 32)
    subject = mode(adapters=[internal, USB, OTHER], cfg={"radio_assignments": {
        internal["radio_id"]: {"mode": "off"}}})
    chosen = engine.Wardrive._chosen_adapters(subject)
    assert engine.Wardrive._automatic_roles(subject, chosen) == [USB, OTHER]
