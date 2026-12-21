"""Scout is opt-in for the CardputerZero host; ordinary ESP nodes remain available elsewhere."""

import copy
import builtins
import json
from pathlib import Path

import pytest

from quartermaster.nodes import flasher
from quartermaster.nodes.esp32 import NodeManager, SCOUT_PLATFORM
from quartermaster.system import hardware
from quartermaster.ui.app import FlashJob
from quartermaster.ui.display import FramebufferDisplay
from quartermaster.ui.screens import nodes as ui
from tests.fakes import Display, FakeFlasher, FakeNode
from tests.test_nodes import BRIDGE, HUB, NATIVE, ONE, TWO, Rig, drive, hub_rig, node_cfg
from tests.test_ui import make_app, node_app


@pytest.fixture(autouse=True)
def clean_ports():
    yield
    hardware._marks.clear()
    hardware._held.clear()


def scout_ports():
    return {"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE, board="scout-c5")),
            "ttyUSB1": ("1a86:55d4", BRIDGE, FakeNode(TWO, board="esp32-c3", caps="wifi24+ble"))}


def blank_target(tmp_path, **extra):
    return dict(node=None, path=str(tmp_path / "ttyACM0"), native=True, **extra)


def test_display_and_manager_require_explicit_cardputer_context():
    assert FramebufferDisplay.profile == "cardputer"
    assert not NodeManager({"allow_scout": True}).allow_scout
    assert not NodeManager({}, allow_scout="cardputer").allow_scout
    assert NodeManager({}, allow_scout=True).allow_scout


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max", "desktop", "hackberry", None])
def test_other_hosts_hide_scout_without_losing_generic_choices(tmp_path, monkeypatch, profile):
    if profile is None:
        monkeypatch.delattr(Display, "profile")
    else:
        monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", {"st7735-128": 128, "st7789-240": 240, "r36max": 720}.get(profile, 320),
                        raising=False)
    app = make_app(tmp_path)
    assert not app.cardputer and not app.nodes.allow_scout
    app.ask_flash(blank_target(tmp_path))
    assert [option[0] for option in app.screen.options] == ["auto", "esp32c5", "esp32c3", "esp32c6", "esp32s3"]
    before = app.screen
    app.ask_flash(blank_target(tmp_path, profile="scout"))
    assert app.screen is before and app.toast_text == SCOUT_PLATFORM


def test_cardputer_keeps_scout_choice_and_discovery(tmp_path):
    app, rig = node_app(tmp_path, ports=scout_ports())
    assert app.cardputer and rig.manager.allow_scout
    assert {node["id"] for node in rig.manager.found()} == {ONE, TWO}
    assert {item["node"] for item in ui.flash_targets(app)} == {ONE, TWO}
    app.ask_flash(blank_target(tmp_path))
    assert [option[0] for option in app.screen.options[-2:]] == ["scout", "scout-gpio"]


@pytest.mark.parametrize("configured", [False, True])
def test_non_cardputer_detected_scout_never_reappears_as_generic_flash_port(tmp_path, monkeypatch, configured):
    monkeypatch.setattr(Display, "profile", "st7789-240")
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(flasher, "SCOUT_MANIFEST", tmp_path / "excluded-scout" / "manifest.json")
    app, rig = node_app(tmp_path, ports=scout_ports(), configured=(ONE, TWO) if configured else ())
    assert not rig.manager.allow_scout
    assert [item["node"] for item in ui.flash_targets(app)] == [TWO]
    assert ONE not in {node["id"] for node in rig.manager.found()}
    scout = rig.manager.node(ONE)
    assert scout["error"] == SCOUT_PLATFORM
    assert ui.node_word(scout)[0] == "Unavailable"
    assert not ui.old_firmware(scout)
    if configured:
        assert [action[0] for action in ui.NodeDetail.actions(scout)] == ["remove"]
    else:
        assert {node["id"] for node in rig.manager.detected()} == {ONE, TWO}
        with pytest.raises(ValueError, match="only on CardputerZero"):
            rig.manager.add(ONE, "Scout")


def test_non_cardputer_saved_scout_does_not_scan_and_generic_node_still_scans(tmp_path):
    cfg = node_cfg(ONE, TWO)
    before = copy.deepcopy(cfg)
    rig = Rig(tmp_path, scout_ports(), cfg, allow_scout=False)
    rig.manager.scan()
    running = drive(rig, tmp_path)
    running.start()
    try:
        rig.settle(3)
        assert ONE not in rig.manager.plans and TWO in rig.manager.plans
        assert not {"PLAN", "START", "LED", "HUB"} & set(rig.devices["ttyACM0"].commands)
        assert rig.devices["ttyUSB1"].running
        assert cfg == before
    finally:
        running.stop()


def test_non_cardputer_saved_scout_hub_cannot_start_or_replace_key(tmp_path):
    rig = hub_rig(tmp_path, allow_scout=False)
    rig.hub.board = "scout-c5"
    before, key = copy.deepcopy(rig.manager.entries()), rig.manager.key
    rig.manager.scan()
    rig.settle()
    assert not rig.hub.hub_commands
    assert rig.manager.hub_link is None
    with pytest.raises(ValueError, match="only on CardputerZero"):
        rig.manager.set_hub(HUB, True)
    assert rig.manager.entries() == before and rig.manager.key == key


@pytest.mark.parametrize("selection", ["profile", "path", "copied"])
@pytest.mark.parametrize("profile", flasher.SCOUT_PROFILES)
def test_flash_worker_rejects_scout_before_opening_port_without_explicit_host(tmp_path, selection, profile):
    rig = Rig(tmp_path, {})
    manifest = flasher.MANIFEST
    target = blank_target(tmp_path, profile=profile if selection == "profile" else "standard")
    if selection == "path":
        manifest = flasher.manifest_for(profile)
    elif selection == "copied":
        manifest = tmp_path / "custom.json"
        manifest.write_text(json.dumps({"profile": profile}))
    log = []
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log), manifest=manifest)
    job.run()
    assert job.state == "failed" and job.error == SCOUT_PLATFORM
    assert log == [] and hardware.port_holder(target["path"]) is None
    assert SCOUT_PLATFORM in ui.Flashing.PERMANENT


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("known_target", [False, True])
def test_scout_discovered_after_generic_selection_is_not_released_or_flashed(tmp_path, configured, known_target):
    rig = Rig(tmp_path, scout_ports(), node_cfg(ONE) if configured else {}, allow_scout=False)
    rig.manager.scan()
    log = []
    target = dict(node=ONE if known_target else None, path=rig.path("ttyACM0"), native=True, profile="standard")
    job = FlashJob(rig.manager, target, "first", FakeFlasher(log))
    job.run()
    assert job.state == "failed" and job.error == SCOUT_PLATFORM
    assert log == [] and hardware.port_holder(target["path"]) == "node"
    assert rig.manager.node(ONE)["connected"]


@pytest.mark.parametrize("chip", ["esp32c3", "esp32c5", "esp32c6", "esp32s3"])
def test_standard_flashing_still_works_without_cardputer_context(tmp_path, chip):
    rig = Rig(tmp_path, {})
    log = []
    fake = FakeFlasher(log)
    fake.chip = flasher.chip_named(chip)
    target = blank_target(tmp_path, profile="standard", expected_chip=chip)
    job = FlashJob(rig.manager, target, "first", fake)
    job.run()
    assert job.state == "done" and ("install", "first") in log
    assert Path(job.manifest) == Path(flasher.MANIFEST)


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max"])
def test_other_platforms_scan_and_stop_without_importing_excluded_scout_modules(tmp_path, monkeypatch, profile):
    from tests.test_package_platform_assets import SCOUT_MODULES
    excluded = {"quartermaster." + name[:-3].replace("/", ".") for name in SCOUT_MODULES}
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        assert name not in excluded, "Other platform imported excluded Scout module: " + name
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", 128 if profile == "st7735-128" else 240, raising=False)
    app = make_app(tmp_path)
    assert not app.cardputer and not app.scout_connecting()
    assert app.flash_blocked() == ""
    with pytest.raises(ValueError, match="only on CardputerZero"):
        app.nodes.connect_scout(None)
    app.start_wardrive(ask=False)
    assert app.wardriving
    app.drive.stop()
    app.start_recon()
    assert app.recon_running
    app.recon.stop()
    assert app.flash_blocked() == ""


@pytest.mark.parametrize("profile,size", [("st7735-128", 128), ("st7789-240", 240)])
@pytest.mark.parametrize("selection", ["hub", "wireless"])
@pytest.mark.parametrize("hub_state", ["ready", "unplugged", "error"])
def test_diy_hub_and_wireless_rows_render_without_scout_modules(
        tmp_path, monkeypatch, drawn, profile, size, selection, hub_state):
    from tests.test_nodes import AIR1
    from tests.test_package_platform_assets import SCOUT_MODULES

    excluded = {"quartermaster." + name[:-3].replace("/", ".") for name in SCOUT_MODULES}
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        assert name not in excluded, "DIY hub imported excluded Scout module: " + name
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", size, raising=False)
    rig = hub_rig(tmp_path / "bus", allow_scout=False)
    app = make_app(tmp_path, manager=rig.manager)
    rig.manager.scan()
    rig.settle()
    hub = dict(rig.manager.hub())
    if hub_state == "unplugged":
        hub["connected"] = False
    elif hub_state == "error":
        hub["error"] = "Synthetic hub failure"
    monkeypatch.setattr(rig.manager, "hub", lambda: hub)
    target = HUB if selection == "hub" else AIR1
    page = ui.Nodes()
    app.push(page)
    page.index = next(i for i, (kind, node) in enumerate(page.rows(app))
                      if kind == "known" and node["id"] == target)
    image = app.compose()
    assert image.size == (size, size)
    text = " ".join(drawn)
    if hub_state == "unplugged":
        assert "unplugged" in text
        assert ui.hub_note(app)[0] == "The hub is unplugged. Wireless nodes wait for it."
    elif hub_state == "error":
        assert "Synthetic hub failure" in text
        assert ui.hub_note(app)[0] == "Synthetic hub failure"
    else:
        assert ui.hub_note(app) is None
    app.push(ui.NodeDetail(target))
    assert app.compose().size == (size, size)
