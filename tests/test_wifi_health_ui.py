"""Fresh radio blocks must not be hidden by a scan still finishing in the worker."""

from types import SimpleNamespace

import pytest

from quartermaster.system import wifi_health
from quartermaster.ui.screens.hardware import Hardware


def screen_and_app(mode, block):
    adapter = dict(interface="wlan1", external=True, label="Test USB radio", bands=["2.4", "5", "6"],
                   radio_id="wifi:" + "a" * 32, band_label="2.4/5/6 GHz",
                   wifi_health={"rfkill": block, "admin_up": False})
    live = dict(interface="wlan1", error="", sweeps=4, active_policy="auto", bands=adapter["bands"])
    status = {"adapters": [live]}
    app = SimpleNamespace(wardriving=mode == "wardrive", recon_running=mode == "recon", cardputer=False,
                          cfg={"gps_source": "off"}, drive=SimpleNamespace(status=lambda: status),
                          recon=SimpleNamespace(radio_status=lambda: [live], deep=None),
                          hw=SimpleNamespace(stalled=[], adapters=[adapter], gps_ports=[], bluetooth=[]),
                          nodes=SimpleNamespace(known=lambda: [], found=lambda: []),
                          gps=SimpleNamespace(snapshot=lambda: {}))
    screen = Hardware()
    screen.deep_card = lambda *args: None
    screen.power_cards = lambda *args: []
    screen.aircraft_card = lambda *args: None
    screen.lora_card = lambda *args: None
    return screen, app, adapter, live, status


def radio_card(screen, app, adapter):
    return next(card for card in screen.cards(app) if card.get("radio") is adapter)


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
@pytest.mark.parametrize("block,expected", [("soft", wifi_health.SOFT), ("hard", wifi_health.HARD)])
def test_confirmed_inventory_block_overrides_stale_live_success(mode, block, expected):
    screen, app, adapter, live, _ = screen_and_app(mode, block)
    card = radio_card(screen, app, adapter)
    assert str(card["detail"]) == expected and not card["bands"] and not card["right"]
    # Unknown and recovered inventory must not invent a block or remove the
    # worker's real accumulated sweep count.
    for health in ({}, {"rfkill": "", "admin_up": True}):
        adapter["wifi_health"] = health
        card = radio_card(screen, app, adapter)
        assert "detail" not in card and card["bands"] == adapter["bands"]
        assert str(card["right"]) == "4 scan returns" and live["sweeps"] == 4


@pytest.mark.parametrize("state,expected", [
    ("error", "NetworkManager rejected Wi-Fi scan: Unavailable"),
    ("paused", "Paused to save USB power"),
    ("recovery", "Recovery: Waiting"),
    ("joining", "Starts listening in a moment"),
])
def test_existing_failure_and_transition_explanations_keep_precedence(state, expected):
    screen, app, adapter, live, status = screen_and_app("wardrive", "soft")
    if state == "error":
        live["error"] = expected
    elif state == "paused":
        status["power"] = {"parked": [adapter["interface"]]}
    elif state == "recovery":
        status["wifi_recovery_blocked"] = [adapter["interface"]]
    else:
        status["deep"] = {"joining": [adapter["interface"]]}
    assert str(radio_card(screen, app, adapter)["detail"]) == expected


def test_disabled_assignment_cannot_restore_band_badges_over_confirmed_block():
    screen, app, adapter, _, _ = screen_and_app("wardrive", "soft")
    app.cfg["radio_assignments"] = {adapter["radio_id"]: {"mode": "off", "label": adapter["label"]}}
    card = radio_card(screen, app, adapter)
    assert str(card["detail"]) == wifi_health.SOFT and not card["bands"] and not card["right"]
