"""A GPIO session ending does not establish that the seated Scout was unplugged."""

import pytest

from quartermaster.nodes import esp32, scout_managed
from quartermaster.system import language
from quartermaster.ui.gfx import AMBER, FAINT, GOLD
from quartermaster.ui.screens.hardware import Hardware
from quartermaster.ui.screens.nodes import node_status


def scout_node(**changes):
    node = {"name": "Scout", "board": "scout-c5", "wireless": False, "port": "",
            "connected": False, "hub": False, "updating": False, "error": esp32.SCOUT_INTERRUPTED,
            "transport": scout_managed.TRANSPORT, "firmware": "1.3.2-scout-gpio-exp.3", "in_use": False}
    return dict(node, **changes)


@pytest.mark.parametrize("error", [esp32.SCOUT_INTERRUPTED, esp32.UNPLUGGED, esp32.SILENT])
def test_cached_scout_fault_does_not_claim_physical_removal(error):
    node = scout_node(error=error, transport_status={"failure_reason": "write-timeout", "received": 123})
    before = dict(node)
    card = Hardware.node_card(node)
    assert card["detail"] == "Connection interrupted"
    assert card["color"] == card["detail_color"] == AMBER
    assert node == before


@pytest.mark.parametrize("error", ["", esp32.NOT_PLUGGED])
def test_clean_scout_disconnect_is_neutral(error):
    card = Hardware.node_card(scout_node(error=error))
    assert card["detail"] == "Disconnected"
    assert card["color"] == card["detail_color"] == FAINT


@pytest.mark.parametrize("board", ["c5", "scout-c5"])
def test_ordinary_disconnected_usb_node_keeps_its_existing_status(board):
    card = Hardware.node_card(scout_node(board=board, transport="", error=esp32.UNPLUGGED))
    assert card["detail"] == "Not plugged in"
    assert card["color"] == card["detail_color"] == FAINT


def test_saved_scout_without_transport_evidence_is_not_declared_interrupted():
    node = scout_node(error=esp32.NOT_PLUGGED)
    del node["transport"]
    card = Hardware.node_card(node)
    assert card["detail"] == "Not plugged in" and card["color"] == FAINT


@pytest.mark.parametrize("profile,width,height", [("cardputer", 320, 240), ("st7735-128", 128, 128),
                                                 ("st7789-240", 240, 240)])
def test_generic_usb_disconnected_wording_survives_cardputer_and_diy_rendering(
        tmp_path, monkeypatch, drawn, profile, width, height):
    from tests.fakes import Display
    from tests.test_ui import make_app, screen_text

    for key, value in (("profile", profile), ("width", width), ("height", height)):
        monkeypatch.setattr(Display, key, value, raising=False)
    app = make_app(tmp_path)
    screen = Hardware()
    card = Hardware.node_card(scout_node(board="c5", transport="", error=esp32.UNPLUGGED))
    monkeypatch.setattr(screen, "cards", lambda owner: [card])
    app.push(screen)
    text = screen_text(app, drawn)
    assert "Not plugged in" in text and "interrupted" not in text.lower()


def test_scout_interruption_uses_existing_translation_without_changing_state(monkeypatch):
    monkeypatch.setattr(language, "_code", "fr")
    monkeypatch.setattr(language, "_messages", {"Connection interrupted": "Connexion interrompue"})
    node = scout_node()
    assert str(Hardware.node_card(node)["detail"]) == "Connexion interrompue"
    assert str(node_status(node["error"])) == "Connexion interrompue"
    assert node["error"] == esp32.SCOUT_INTERRUPTED and type(node["error"]) is str


def test_connected_scout_is_still_ready():
    card = Hardware.node_card(scout_node(connected=True, error=""))
    assert card["detail"] == "Ready. It scans in the next wardrive or Recon."
    assert card["color"] == GOLD


def test_scout_update_status_takes_precedence_over_old_disconnect():
    card = Hardware.node_card(scout_node(updating=True))
    assert card["detail"] == "Being updated" and card["detail_color"] == GOLD
