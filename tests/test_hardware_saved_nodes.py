"""Saved identities remain visible without implying live hardware detection."""

import copy

import pytest

from quartermaster.nodes import esp32
from quartermaster.system import language
from quartermaster.ui.gfx import AMBER, FAINT, GOLD
from quartermaster.ui.screens.hardware import Hardware
from tests.test_scout_hardware_status import scout_node


@pytest.mark.parametrize("name,board,title", [
    ("ESP32-C5 A1B2", None, "ESP32-C5 A1B2"),
    ("Scout Cap C3D4", "scout-c5", "Scout Cap C3D4"),
    ("Roof scout cap", "scout-c5", "Roof scout cap"),
    ("Scout Capacity", "scout-c5", "Scout Capacity  Scout Cap"),
    ("Garage", None, "Garage"),
    ("Roof", "scout-c5", "Roof  Scout Cap"),
])
def test_saved_offline_card_uses_known_identity_without_guessed_or_repeated_board(name, board, title):
    node = scout_node(name=name, board=board, configured=True, transport="", error=esp32.NOT_PLUGGED)
    before = copy.deepcopy(node)
    card = Hardware.node_card(node)
    assert card["title"] == title
    assert card["right"] == "Saved" and card["detail"] == "Disconnected"
    assert card["color"] == card["detail_color"] == FAINT
    assert node == before


def test_distinct_saved_ids_remain_separate_without_probing_or_settings_changes(tmp_path, monkeypatch):
    from quartermaster.ui import scout_gpio
    from tests.test_nodes import ONE, TWO
    from tests.test_ui import node_app

    app, rig = node_app(tmp_path, ports={}, configured=(ONE, TWO))
    app._scout_profile = None
    before, entries, opened = copy.deepcopy(app.cfg), app.nodes.entries(), len(rig.bus.ports)
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda *_: pytest.fail("Rendering cannot connect"))
    cards = [card for card in Hardware().cards(app) if card["tag"] == "NODE"]
    assert len(cards) == 2 and cards[0]["title"] != cards[1]["title"]
    assert all(card["right"] == "Saved" and card["detail"] == "Disconnected" for card in cards)
    assert [node["id"] for node in app.nodes.known()] == [ONE, TWO]
    assert app.cfg == before and app.nodes.entries() == entries and len(rig.bus.ports) == opened


@pytest.mark.parametrize("transport", ["scout-gpio-poll-v2", "scout-gpio-sync2w-v1"])
def test_saved_scout_interruption_is_not_replaced_with_plain_disconnected(transport):
    card = Hardware.node_card(scout_node(configured=True, transport=transport))
    assert card["detail"] == "Connection interrupted" and card["right"] == "Saved"
    assert card["color"] == card["detail_color"] == AMBER


def test_saved_wireless_node_keeps_its_hub_recovery_reason():
    node = scout_node(configured=True, wireless=True, error=esp32.NO_HUB)
    card = Hardware.node_card(node)
    assert card["detail"] == esp32.NO_HUB and card["color"] == FAINT


def test_connected_node_does_not_show_saved_disconnected_status():
    card = Hardware.node_card(scout_node(name="Roof", configured=True, connected=True, error=""))
    assert card["title"] == "Roof  Scout Cap"
    assert card["detail"] == "Ready. It scans in the next wardrive or Recon."
    assert card["color"] == GOLD and card["right"] != "Saved"


def test_saved_status_uses_existing_catalog_messages(monkeypatch):
    monkeypatch.setattr(language, "_code", "fr")
    monkeypatch.setattr(language, "_messages", {"Saved": "Enregistré", "Disconnected": "Déconnecté"})
    card = Hardware.node_card(scout_node(configured=True, transport="", error=esp32.NOT_PLUGGED))
    assert str(card["right"]) == "Enregistré" and str(card["detail"]) == "Déconnecté"
