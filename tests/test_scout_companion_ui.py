"""Companion UI stays opt-in, Cardputer-only and separate from GPIO I/O."""

from copy import deepcopy
import time

import pytest

from quartermaster.nodes import scout_companion, scout_companion_transport
from quartermaster.nodes.scout_managed import RECOVERY_MARK
from quartermaster.system import hardware
from quartermaster.ui import scout_gpio, scout_link, screens
from quartermaster.ui.screens import nodes as node_screens
from tests.test_nodes import ONE, TWO
from tests.test_scout_gpio_ui import app_with_nodes
from tests.test_scout_link_ui import settle
from tests.test_scout_saved_ui import disconnected
from tests.test_ui import press, screen_text


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    app, source = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)

    def forbidden(*args, **kwargs):
        pytest.fail("A Companion page must not open or inspect physical GPIO")

    monkeypatch.setattr(scout_companion_transport, "open_port", forbidden)
    monkeypatch.setattr(scout_companion_transport, "preflight", forbidden)
    monkeypatch.setattr(scout_gpio.scout_gpio, "check", forbidden)
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", forbidden)
    return app, source


def test_companion_navigation_is_passive_and_labels_its_test_profile(rig, monkeypatch, drawn):
    app, source = rig
    before, gps = deepcopy(app.cfg), app.gps.snapshot()
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Navigation cannot connect"))
    app.open_nodes()
    assert [kind for kind, _ in app.screen.rows(app)] == ["scout-gpio"]
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink)
    assert ("OK", "Connect C5") in app.screen.hints(app)
    text = screen_text(app, drawn)
    assert "Host GPS" in text and "Pingequa Companion · test profile" in text
    assert app.screen.worker is None and not source.bus.ports
    assert app.cfg == before and app.gps.snapshot() == gps


@pytest.mark.parametrize("cardputer,accepted,allow_scout", [
    (False, True, True), ("cardputer", True, True), (True, False, True), (True, True, False),
])
def test_companion_approval_never_expands_platform_or_manager_scope(rig, cardputer, accepted, allow_scout):
    app, _ = rig
    app.cardputer = cardputer
    app.nodes.allow_scout = allow_scout
    app._scout_profile = scout_companion.CompanionProfile(accepted=accepted)
    assert not scout_link.available(app)
    app.push(scout_link.ScoutLink())
    assert ("OK", "Connect C5") not in app.screen.hints(app)
    press(app, "ENTER")
    assert app.screen.worker is None
    if cardputer is not True or not allow_scout:
        assert all(kind != "scout-gpio" for kind, _ in screens.Nodes.rows(app))


@pytest.mark.parametrize("recovery", [False, True])
def test_companion_connect_uses_its_own_connector_and_preserves_gps(rig, monkeypatch, recovery):
    app, source = rig
    if recovery:
        hardware.mark_port(scout_companion.PORT, RECOVERY_MARK)
    before, gps, calls = deepcopy(app.cfg), app.gps.snapshot(), []
    monkeypatch.setattr(app.nodes, "connect_scout", lambda connector: calls.append(connector) or ONE)
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    press(app, "ENTER")
    settle(app, page)
    assert len(calls) == 1 and type(calls[0]) is scout_companion.CompanionConnector
    assert calls[0].profile is app._scout_profile and calls[0].recovery is recovery
    assert calls[0].rails is getattr(app.gps, "rails", None)
    assert isinstance(app.screen, screens.Nodes)
    assert not source.bus.ports and app.cfg == before and app.gps.snapshot() == gps


def test_companion_reuses_saved_scout_identity_without_a_duplicate_entry(tmp_path, monkeypatch, drawn):
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: True)
    app, source = disconnected(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True, expected_factory_id=ONE)
    before, gps, count = deepcopy(app.cfg), app.gps.snapshot(), len(source.bus.ports)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Saved row navigation cannot connect"))
    app.open_nodes()
    rows = app.screen.rows(app)
    assert [(kind, node["id"]) for kind, node in rows] == [("known", ONE), ("known", TWO)]
    assert "Connect C5" in screen_text(app, drawn)
    press(app, "ENTER")
    assert isinstance(app.screen, screens.NodeDetail) and app.screen.node_id == ONE
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink) and app.screen.worker is None
    assert app.cfg == before and app.gps.snapshot() == gps and len(source.bus.ports) == count


def live_node(app):
    node = app.nodes.node(ONE)
    node.update(connected=True, configured=True, board="scout-c5", firmware="0.4.0-rc",
                transport=scout_companion.TRANSPORT,
                capabilities=["wifi24", "wifi5", "compat", "noled", "espnow", "hub", "ble"],
                transport_status={"sampled_at": time.monotonic(), "queued": 3, "received": 456,
                                  "uplink_data_frames": 4317, "uplink_crc_retries": 9,
                                  "unplaced": 19, "placement": "unverified"})
    return node


def test_companion_live_status_uses_actual_counters_and_discloses_unverified_gps_time(rig, monkeypatch, drawn):
    app, source = rig
    node = live_node(app)
    before, gps = deepcopy(app.cfg), app.gps.snapshot()
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Status cannot connect"))
    app.push(scout_link.ScoutLinkStatus(ONE))
    text = screen_text(app, drawn)
    assert "Top connector · Live" in text
    assert "Data frames" in text and "4,317" in text
    assert "CRC retries" in text and "9" in text
    assert "Unplaced records have no verified GPS time." in text
    assert "Companion record GPS timing is unverified." not in text
    assert "Counters show the last verified status." in text
    assert "power cycle" not in text and "Last boot" not in text
    assert app.cfg == before and app.gps.snapshot() == gps and not source.bus.ports


def test_companion_stale_status_does_not_claim_live(rig, monkeypatch, drawn):
    app, _ = rig
    node = live_node(app)
    node["transport_status"]["sampled_at"] -= 10
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    app.push(scout_link.ScoutLinkStatus(ONE))
    text = screen_text(app, drawn)
    assert "Waiting for status" in text and "Live" not in text
    assert "Unplaced records have no verified GPS time." in text
    assert "Counters show the last verified status." in text


def test_companion_retains_role_controls_without_cross_family_firmware_update(rig):
    app, _ = rig
    node = live_node(app)
    keys = {key for key, _, _ in screens.NodeDetail.actions(node, app)}
    assert {"hub", "band", "ble", "transport"} <= keys
    assert "update" not in keys
    assert not node_screens.old_firmware(node)


def test_companion_fault_mark_does_not_quarantine_ordinary_flow_setup(rig):
    app, _ = rig
    from quartermaster.nodes.scout_managed import FirmwareProfile
    hardware.mark_port(scout_companion.PORT, RECOVERY_MARK)
    assert scout_gpio.recovery_required(app)
    app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.3", accepted=True)
    assert not scout_gpio.recovery_required(app)
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    assert scout_gpio.recovery_required(app)


@pytest.mark.parametrize("connected", [False, True])
@pytest.mark.parametrize("board,caps", [
    ("scout-c5", ["wifi24", "wifi5", "compat", "noled", "espnow", "hub"]),
    ("c5", ["wifi24", "wifi5", "compat", "espnow", "hub"]),
    ("stamp-c5", ["wifi24", "wifi5", "compat"]),
])
def test_companion_usb_never_appears_as_a_bundled_firmware_update(rig, monkeypatch, connected, board, caps):
    app, _ = rig
    node = live_node(app)
    node.update(connected=connected, port="/dev/ttyACM9", top_port=False, transport="", board=board, capabilities=caps)
    app.hw.serial_ports = ([{"real": node["port"], "path": node["port"], "name": "ttyACM9", "native": True}]
                           if connected else [])
    monkeypatch.setattr(app.nodes, "known", lambda: [node])
    monkeypatch.setattr(app.nodes, "detected", lambda: [])
    assert not node_screens.old_firmware(node)
    assert node_screens.flash_targets(app) == []


@pytest.mark.parametrize("board,firmware,caps,profile", [
    ("scout-c5", "1.3.2-scout-gpio-exp.3", ["wifi24", "wifi5", "gpio-flow2"], "scout-gpio"),
    ("c5", "1.3.2", ["wifi24", "wifi5", "ble"], "standard"),
])
def test_companion_flash_filter_preserves_other_firmware_families(rig, monkeypatch, board, firmware, caps, profile):
    app, _ = rig
    node = live_node(app)
    node.update(port="/dev/ttyACM9", top_port=False, transport="", board=board, firmware=firmware,
                capabilities=caps)
    app.hw.serial_ports = [{"real": node["port"], "path": node["port"], "name": "ttyACM9", "native": True}]
    monkeypatch.setattr(app.nodes, "known", lambda: [node])
    monkeypatch.setattr(app.nodes, "detected", lambda: [])
    targets = node_screens.flash_targets(app)
    assert len(targets) == 1 and targets[0]["profile"] == profile
    assert targets[0]["node"] == ONE and targets[0]["mode"] == "update"


def test_unidentified_usb_still_has_explicit_first_install(rig, monkeypatch):
    app, _ = rig
    app.hw.serial_ports = [{"real": "/dev/ttyACM9", "path": "/dev/ttyACM9", "name": "ttyACM9", "native": True}]
    monkeypatch.setattr(app.nodes, "known", lambda: [])
    monkeypatch.setattr(app.nodes, "detected", lambda: [])
    targets = node_screens.flash_targets(app)
    assert len(targets) == 1 and targets[0]["mode"] == "first" and targets[0]["node"] is None


@pytest.mark.parametrize("board", [None, "", "unknown", "c3", "c6", "s3"])
def test_companion_family_requires_an_explicit_c5_board(board):
    assert not node_screens.companion_firmware({"board": board, "capabilities": ["compat"]})
