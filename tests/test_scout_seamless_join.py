"""Card QM-06B tests: markerless handheld enable, boot/activity auto-join, MAC dedup, compat+noled guards."""

from copy import deepcopy
import json
import os
import threading
import time

import pytest

from quartermaster.nodes import esp32, scout_companion, scout_companion_profile, scout_companion_transport
from quartermaster.nodes.scout_managed import RECOVERY_MARK
from quartermaster.system import config, hardware, power
from quartermaster.ui import scout_gpio, scout_link, screens
from quartermaster.ui.screens import nodes as node_screens
from tests.test_nodes import ONE, TWO, Rig
from tests.test_scout_companion_transport import fixture_root
from tests.test_scout_gpio_ui import app_with_nodes
from tests.test_scout_link_ui import settle
from tests.test_ui import press, screen_text


def _frame(body):
    payload = body[1:].encode("ascii")
    return f"{body}*{esp32.xor(payload):02X}\n".encode("ascii")


class _FakeUsbSerial:
    """In-memory serial port that speaks framed Quartermaster Node lines."""

    def __init__(self, lines):
        self._buf = bytearray()
        for body in lines:
            self._buf.extend(_frame(body))
        self.sent = []
        self.closed = False
        self.timeout = 0.05

    @property
    def in_waiting(self):
        return len(self._buf)

    def read(self, size=1):
        if self.closed or not self._buf:
            return b""
        chunk = bytes(self._buf[:size])
        del self._buf[:size]
        return chunk

    def write(self, data):
        self.sent.append(bytes(data))
        return len(data)

    def open(self):
        self.closed = False

    def reset_input_buffer(self):
        pass

    def flush(self):
        pass

    def close(self):
        self.closed = True


CAPS_V041 = "wifi24+wifi5+compat+noled+ble+espnow+hub+coord1+obsclock1"
CAPS_NO_OBSCLOCK = "wifi24+wifi5+compat+noled+ble+espnow+hub"


def _wait_thread(thread, app=None, timeout=3.0):
    deadline = time.monotonic() + timeout
    while thread is not None and thread.is_alive() and time.monotonic() < deadline:
        if app is not None:
            app.step(0)
        time.sleep(0.005)
    assert thread is None or not thread.is_alive()
    if app is not None:
        app.step(0)


def _mock_cm0_root(tmp_path):
    model = tmp_path / "proc/device-tree/model"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"Raspberry Pi Compute Module 0 Rev 1.0\0")
    return tmp_path


class _FakeCompanionTransport:
    """In-memory SYNC-2W transport responding to real CompanionConnector STOP/USB/HELLO handshakes."""

    def __init__(self, factory_id, legacy_id=None, caps=CAPS_V041, firmware="0.4.1"):
        self.factory_id = factory_id
        self.legacy_id = legacy_id or factory_id
        self.caps = caps
        self.firmware = firmware
        self.failure_reason = ""
        self.closed = False
        self.writes = []
        self._inbox = []
        self._seq = 1

    def write(self, data):
        self.writes.append(data)
        text = data.decode("ascii", errors="ignore").strip()
        if text.startswith("#STOP"):
            self._inbox.append(_frame(f"@A,{self._seq},STOP,ok,"))
            self._seq += 1
        elif text.startswith("#USB"):
            self._inbox.append(_frame(f"@A,{self._seq},USB,ok,"))
            self._seq += 1
        elif text.startswith("#HELLO"):
            self._inbox.append(_frame(f"@I,1,{self.factory_id},{self.legacy_id},efuse6"))
            self._inbox.append(
                _frame(f"@H,1,{self.factory_id},{self.firmware},2.0,4,0,scout-c5,{self.caps},US,0,idle")
            )
            self._inbox.append(_frame(f"@A,{self._seq},HELLO,ok,"))
            self._seq += 1
        return len(data)

    def read_node_record(self):
        if self._inbox:
            return self._inbox.pop(0), None
        return b"", None

    def close(self):
        self.closed = True


def _real_connector(fake_transport, **kwargs):
    return scout_companion.CompanionConnector(
        port_factory=lambda **_: fake_transport,
        **kwargs,
    )


def test_config_persists_scout_companion_enabled_strict_bool(tmp_path):
    path = tmp_path / "config.json"
    cfg = config.load(path)
    assert cfg["scout_companion_enabled"] is False
    cfg["scout_companion_enabled"] = True
    config.save(cfg, path)
    reloaded = config.load(path)
    assert reloaded["scout_companion_enabled"] is True

    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["scout_companion_enabled"] = "true"
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert config.load(path)["scout_companion_enabled"] is False


@pytest.mark.skipif(os.name != "posix", reason="POSIX host checks")
def test_markerless_host_ready_and_approved_respect_flow2_and_preflight(tmp_path):
    # Real unmocked fixture tree in cold-boot state (ext_5v_out == 0 before Rails/GPS start).
    root = fixture_root(tmp_path)
    ext_5v = root / "sys/class/leds/ext_5v_out/brightness"
    ext_5v.write_bytes(b"0\n")

    # Connection preflight still requires active 5 V, while host_ready/approved decouple cold-boot power state.
    with pytest.raises(OSError, match="Scout power is off"):
        scout_companion_transport.preflight(cardputer=True, root=root)

    assert scout_companion_profile.host_ready(cardputer=False, root=root) == (False, "CardputerZero only")
    assert scout_companion_profile.host_ready(cardputer=True, root=root) == (True, "")
    assert scout_companion_profile.approved(cardputer=True, root=root, owner=os.getuid(), cfg={}) is None

    prof = scout_companion_profile.approved(
        cardputer=True, root=root, owner=os.getuid(), cfg={"scout_companion_enabled": True}
    )
    assert type(prof) is scout_companion.CompanionProfile and prof.valid() and prof.firmware == "0.4.1"
    assert prof.require_obsclock is True

    # Non-standard configured top_board must never be hijacked on boot.
    assert scout_companion_profile.approved(
        cardputer=True, root=root, owner=os.getuid(),
        cfg={"scout_companion_enabled": True, "top_board": "palpack"},
    ) is None

    # FLOW2 marker always blocks Companion takeover.
    flow = root / scout_companion_profile.FLOW_MARKER
    flow.parent.mkdir(parents=True, exist_ok=True)
    flow.write_text("{}")
    assert scout_companion_profile.host_ready(cardputer=True, root=root) == (False, "FLOW2 profile is configured")
    assert scout_companion_profile.approved(
        cardputer=True, root=root, owner=os.getuid(), cfg={"scout_companion_enabled": True}
    ) is None
    flow.unlink()

    # Real unmocked device-tree / switch violations still fail closed even when ext_5v_out == 0.
    spi_pins = root / "proc/device-tree/soc/gpio@7e200000/spi0_cs_pins/brcm,pins"
    spi_pins.write_bytes(b"\0\0\0\x07")
    assert scout_companion_profile.host_ready(cardputer=True, root=root) == (
        False, "Display SPI chip select still reserves BCM7"
    )
    assert scout_companion_profile.approved(
        cardputer=True, root=root, owner=os.getuid(), cfg={"scout_companion_enabled": True}
    ) is None
    spi_pins.write_bytes(b"\0\0\0\x08")

    (root / "sys/class/leds/ext_5v_out/trigger").write_text("none [timer]\n")
    ready, reason = scout_companion_profile.host_ready(cardputer=True, root=root)
    assert ready is False and "trigger" in reason


def test_companion_profile_require_obsclock_and_semver_gate():
    hello_ok = {
        "id": ONE, "protocol": "1", "firmware": "0.4.1", "chip": "2.0",
        "flash_mb": 4, "psram_mb": 0, "board": "scout-c5",
        "capabilities": CAPS_V041.split("+"), "country": "US", "state": "idle", "plan": 0,
    }
    strict = scout_companion.CompanionProfile(accepted=True, require_obsclock=True)
    assert strict.matches(hello_ok)
    assert strict.matches(dict(hello_ok, firmware="0.5.0"))
    assert not strict.matches(dict(hello_ok, firmware="0.4.0"))
    assert not strict.matches(dict(hello_ok, firmware="0.4.1-rc1"))
    assert not strict.matches(dict(hello_ok, capabilities=CAPS_NO_OBSCLOCK.split("+")))
    assert scout_companion.CompanionProfile(accepted=True).matches(
        dict(hello_ok, capabilities=CAPS_NO_OBSCLOCK.split("+"))
    )


def test_handheld_one_click_enable_persists_cfg_and_adds_node_on_success(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (True, ""))
    app, _ = app_with_nodes(tmp_path)
    assert app._scout_profile is None and app.cfg["scout_companion_enabled"] is False

    seen = []

    def fake_connect(connector):
        seen.append(connector)
        transport = _FakeCompanionTransport(ONE)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", fake_connect)
    app.open_nodes()
    assert [kind for kind, _ in app.screen.rows(app)] == ["scout-gpio"]
    press(app, "ENTER")
    page = app.screen
    assert isinstance(page, scout_link.ScoutLink)
    press(app, "ENTER")
    settle(app, page)

    assert len(seen) == 1 and seen[0].profile.require_obsclock is True
    assert type(app._scout_profile) is scout_companion.CompanionProfile and app._scout_profile.valid()
    assert app._scout_profile.require_obsclock is True
    assert app.companion_top_reserved is True
    assert app._cap.cap.reserved is True and app.top_usb.reserved is True
    assert app.cfg["scout_companion_enabled"] is True
    assert config.load(tmp_path / "config.json")["scout_companion_enabled"] is True
    assert [node["id"] for node in app.nodes.known()] == [ONE]
    assert app.nodes.node(ONE)["connected"] is True


def test_handheld_one_click_enable_failure_leaves_cfg_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (True, ""))
    app, _ = app_with_nodes(tmp_path)
    before = deepcopy(app.cfg)

    def fail(connector):
        raise ValueError("Scout Companion firmware or hub capability is not verified")

    monkeypatch.setattr(app.nodes, "connect_scout", fail)
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    press(app, "ENTER")
    settle(app, page)

    assert app._scout_profile is None
    assert app.cfg == before
    assert app.cfg["scout_companion_enabled"] is False
    assert not (tmp_path / "config.json").exists()


def test_unmigrated_host_keeps_my_nodes_clean_and_shows_diagnostic_in_scout_gpio(tmp_path, monkeypatch, drawn):
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    monkeypatch.setattr(
        scout_companion_profile, "host_ready",
        lambda **_: (False, "Display SPI chip select still reserves BCM7"),
    )
    app, _ = app_with_nodes(tmp_path)
    app.open_nodes()
    assert app.screen.rows(app) == []
    app.push(scout_gpio.ScoutGPIO())
    text = screen_text(app, drawn)
    assert "Top Header" in text and "BCM7" in text


def test_auto_connect_joins_enabled_companion_silently_and_skips_cooldown_or_usb(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, _ = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    app.cfg["scout_companion_enabled"] = True

    # Failure on boot is silent, does not toast a Scout error, and starts 15s cooldown for activity trigger.
    app.step(0)
    app.toast_text = ""
    calls = []

    def fail_connect(connector):
        calls.append(connector)
        raise OSError("Cap absent")

    monkeypatch.setattr(app, "SCOUT_BOOT_RETRY_DELAY", 0.02)
    monkeypatch.setattr(app.nodes, "connect_scout", fail_connect)
    assert app.auto_connect_scout("boot") is True
    _wait_thread(app._scout_auto_worker, app)
    assert len(calls) == app.SCOUT_BOOT_ATTEMPTS == 4 and app.toast_text == ""
    assert app.auto_connect_scout("activity") is False  # within 15s cooldown

    # Once cooldown expires, auto_connect succeeds and adds the verified node into the pool.
    app._scout_auto_failed_at = time.monotonic() - 20.0

    def ok_connect(connector):
        calls.append(connector)
        transport = _FakeCompanionTransport(ONE)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", ok_connect)
    assert app.auto_connect_scout("activity") is True
    _wait_thread(app._scout_auto_worker, app)
    assert len(calls) == app.SCOUT_BOOT_ATTEMPTS + 1
    assert app.nodes.scout_top_connected() is True
    assert [node["id"] for node in app.nodes.known()] == [ONE]
    # Already connected -> noop.
    assert app.auto_connect_scout("activity") is False

    # Quarantine mark blocks auto-connect.
    app.nodes.disconnect_scout()
    hardware.mark_port(scout_companion.PORT, RECOVERY_MARK)
    assert app.auto_connect_scout("boot") is False


def test_same_mac_dedup_top_then_usb_and_failover_on_top_disconnect(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    rig = Rig(tmp_path / "bus", {})
    manager = rig.manager
    manager.scout_platform(True)

    # Connect top-connector Scout first with factory ONE and legacy TWO.
    top_transport = _FakeCompanionTransport(ONE, legacy_id=TWO)
    connector = _real_connector(
        top_transport, cardputer=True, enabled=True, profile=scout_companion.CompanionProfile(accepted=True)
    )
    assert manager._connect_scout(connector) == ONE
    assert manager.scout_top_connected() is True

    # Now plug the same physical board via USB (even if it reports legacy ID TWO with factory ONE).
    usb_port = _FakeUsbSerial(
        [
            f"@I,1,{ONE},{TWO},efuse6",
            f"@H,1,{TWO},0.4.1,2.0,4,0,scout-c5,{CAPS_V041},US,0,idle",
        ]
    )
    real_usb = str(tmp_path / "ttyACM0")
    (tmp_path / "ttyACM0").write_text("")
    manager.factory = lambda *a, **k: usb_port
    assert manager._probe(real_usb, real_usb, top=False) is True
    assert list(manager.links) == [ONE]
    assert manager.twins[os.path.realpath(real_usb) if real_usb in manager.twins else real_usb] == ONE
    assert usb_port.closed is True

    # Disconnecting the top connector releases twins so USB can take over cleanly.
    manager.disconnect_scout()
    assert manager.twins == {}
    assert manager.links == {}

    usb_port2 = _FakeUsbSerial(
        [
            f"@I,1,{ONE},{TWO},efuse6",
            f"@H,1,{ONE},0.4.1,2.0,4,0,scout-c5,{CAPS_V041},US,0,idle",
        ]
    )
    manager.factory = lambda *a, **k: usb_port2
    assert manager._probe(real_usb, real_usb, top=False) is True
    assert list(manager.links) == [ONE]
    three = "a0b1c2d3e4f7"
    assert manager.scout_usb_connected(ONE) is True
    assert manager.scout_usb_connected(three) is False
    assert manager.scout_usb_connected() is False

    # A different physical Scout Cap on the top header coexists with USB Scout ONE.
    top_other = _FakeCompanionTransport(three)
    connector_other = _real_connector(
        top_other, cardputer=True, enabled=True, profile=scout_companion.CompanionProfile(accepted=True)
    )
    assert manager._connect_scout(connector_other) == three
    assert set(manager.links) == {ONE, three}
    manager.disconnect_scout()
    assert list(manager.links) == [ONE]

    # Attempting to connect the same MAC over the top header while USB is active is refused WITHOUT RECOVERY_MARK.
    top_transport2 = _FakeCompanionTransport(ONE, legacy_id=TWO)
    connector2 = _real_connector(
        top_transport2, cardputer=True, enabled=True, profile=scout_companion.CompanionProfile(accepted=True)
    )
    with pytest.raises(ValueError, match="already connected on USB"):
        manager._connect_scout(connector2)
    assert hardware.port_mark(scout_companion.PORT) != RECOVERY_MARK
    assert list(manager.links) == [ONE]


def test_compat_noled_flash_guard_and_led_suppression(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, rig = app_with_nodes(tmp_path)
    manager = rig.manager
    manager.scout_platform(True)

    # Generic board name carrying compat+noled is recognized as Companion family (no Old firmware / no flash).
    generic_companion = {
        "id": ONE, "name": "Companion", "board": "custom-esp", "firmware": "0.4.1",
        "connected": True, "configured": True, "wireless": False, "hub": False, "hub_ready": False,
        "updating": False, "state": "idle", "error": "", "port": "/dev/ttyACM9", "top_port": False,
        "transport": "", "capabilities": ["wifi24", "wifi5", "compat", "noled", "espnow", "hub"],
        "ble": False, "wifi_band": "auto", "plan_channels": [], "last_heard": None,
    }
    assert node_screens.companion_firmware(generic_companion) is True
    assert node_screens.old_firmware(generic_companion) is False
    assert node_screens.node_word(generic_companion)[0] == "Ready"
    action_keys = {key for key, _, _ in screens.NodeDetail.actions(generic_companion, app)}
    assert "light" not in action_keys and "identify" not in action_keys and "update" not in action_keys

    # Flasher entry points refuse Companion targets even if called directly.
    monkeypatch.setattr(app.nodes, "node", lambda _: generic_companion)
    app.ask_flash({"node": ONE, "path": "/dev/ttyACM9", "native": True, "mode": "update", "profile": "standard"})
    assert app.flash_job is None
    app.flash({"node": ONE, "path": "/dev/ttyACM9", "native": True, "mode": "update", "profile": "standard"}, "update")
    assert app.flash_job is None

    # NodeManager never sends #LED to a noled node on probe or set_led.
    usb_port = _FakeUsbSerial([f"@H,1,{ONE},0.4.1,2.0,4,0,scout-c5,{CAPS_V041},US,0,idle"])
    manager.configured.append({"id": ONE, "name": "Scout", "ble": False, "led": "gpio,2,1", "board": "scout-c5"})
    real_usb = str(tmp_path / "ttyACM1")
    (tmp_path / "ttyACM1").write_text("")
    manager.factory = lambda *a, **k: usb_port
    assert manager._probe(real_usb, real_usb, top=False) is True
    assert not any(b"#LED," in chunk for chunk in usb_port.sent)
    with pytest.raises(ValueError, match="not an LED"):
        manager.set_led(ONE, "gpio,2,1")
    assert manager.identify(ONE, 5) is False
    assert not any(b"#IDENT," in chunk for chunk in usb_port.sent)


def test_first_enable_recovery_mark_and_save_failure_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (True, ""))
    app, _ = app_with_nodes(tmp_path)

    # First-enable failure marks scout_companion.PORT; managed_port must map to it so recovery is not deadlocked.
    hardware.mark_port(scout_companion.PORT, RECOVERY_MARK)
    assert scout_gpio.managed_port(app) == scout_companion.PORT
    assert scout_gpio.recovery_required(app) is True

    seen = []

    def ok_recovery(connector):
        seen.append(connector)
        transport = _FakeCompanionTransport(ONE)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile,
            scan_band=connector.scan_band, recovery=connector.recovery,
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", ok_recovery)
    monkeypatch.setattr(app, "save", lambda: False)
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    assert isinstance(page, scout_link.ScoutLink)
    assert ("OK", "Recover C5") in page.hints(app)
    press(app, "ENTER")
    settle(app, page)

    assert len(seen) == 1 and seen[0].recovery is True
    # Disk save failed -> in-memory enabled flag, profile, and top link must all roll back cleanly.
    assert app.cfg["scout_companion_enabled"] is False
    assert app._scout_profile is None
    assert app.nodes.scout_top_connected() is False
    assert list(app.nodes.links) == []
    assert isinstance(app.screen, scout_link.ScoutLink)


def test_manual_scout_link_preempts_auto_connect_without_bypassing_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, _ = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    app.cfg["scout_companion_enabled"] = True

    auto_entered = threading.Event()
    auto_release = threading.Event()
    order = []

    def staged_connect(connector):
        if len(order) == 0:
            order.append("auto-start")
            auto_entered.set()
            auto_release.wait(2.0)
            order.append("auto-end")
            raise OSError("cancelled")
        order.append("manual-start")
        transport = _FakeCompanionTransport(ONE)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        node_id = app.nodes._connect_scout(real)
        order.append("manual-end")
        return node_id

    monkeypatch.setattr(app.nodes, "connect_scout", staged_connect)
    assert app.auto_connect_scout("boot") is True
    assert auto_entered.wait(1.0)
    app.open_nodes()
    press(app, "ENTER")
    page = app.screen
    assert isinstance(page, scout_link.ScoutLink)
    # Without mocking blocked(), ScoutLink must still expose OK Connect C5 and preempt auto-connect.
    assert ("OK", "Connect C5") in page.hints(app)
    press(app, "ENTER")
    auto_release.set()
    settle(app, page)

    assert order == ["auto-start", "auto-end", "manual-start", "manual-end"]
    assert app.nodes.scout_top_connected() is True
    assert list(app.nodes.links) == [ONE]


def test_auto_connect_late_cancel_before_finish_disconnects_orphan_link(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, _ = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    app.cfg["scout_companion_enabled"] = True

    def ok_connect(connector):
        transport = _FakeCompanionTransport(ONE)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", ok_connect)
    assert app.auto_connect_scout("boot") is True
    worker = app._scout_auto_worker
    worker.join(2.0)
    assert not worker.is_alive()
    assert app.nodes.scout_top_connected() is True
    # Cancel arrives after run() finished its finally block but before main thread runs finish().
    app.cancel_scout_auto()
    app.step(0)
    assert app.nodes.scout_top_connected() is False
    assert list(app.nodes.links) == []


def test_auto_connect_skips_when_sole_saved_scout_is_already_on_usb(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, rig = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    app.cfg["scout_companion_enabled"] = True
    rig.manager.configured.append({"id": ONE, "name": "Scout", "ble": False, "led": "", "board": "scout-c5"})
    usb_port = _FakeUsbSerial([f"@I,1,{ONE},{ONE},efuse6", f"@H,1,{ONE},0.4.1,2.0,4,0,scout-c5,{CAPS_V041},US,0,idle"])
    real_usb = str(tmp_path / "ttyACM2")
    (tmp_path / "ttyACM2").write_text("")
    rig.manager.factory = lambda *a, **k: usb_port
    assert rig.manager._probe(real_usb, real_usb, top=False) is True
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Must not probe top header when same board is on USB"))
    assert app.auto_connect_scout("boot") is False


@pytest.mark.skipif(os.name != "posix", reason="POSIX host checks")
def test_cold_boot_auto_connect_waits_for_rail_power_settles_and_retries_until_c5_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})

    root = fixture_root(tmp_path / "host")
    rail_file = root / "sys/class/leds/ext_5v_out/brightness"
    rail_file.write_bytes(b"0\n")
    monkeypatch.setattr(hardware, "TOP_PORT_POWER", rail_file)

    # Boot-time profile resolution succeeds while ext_5v_out is still 0.
    prof = scout_companion_profile.approved(
        cardputer=True, root=root, owner=os.getuid(), cfg={"scout_companion_enabled": True}
    )
    assert type(prof) is scout_companion.CompanionProfile and prof.valid()

    app, _ = app_with_nodes(tmp_path / "app")
    app._scout_profile = prof
    app.cfg["scout_companion_enabled"] = True
    rails = power.Rails([rail_file], keep=lambda _: False)
    app.gps.rails = rails
    app.gps.power = True
    app.gps.mode = "auto"

    monkeypatch.setattr(app, "SCOUT_BOOT_POWER_WAIT", 1.5)
    monkeypatch.setattr(app, "SCOUT_BOOT_POWER_POLL", 0.01)
    monkeypatch.setattr(app, "SCOUT_BOOT_POWER_SETTLE", 0.08)
    monkeypatch.setattr(app, "SCOUT_BOOT_RETRY_DELAY", 0.03)

    powered_at = [None]
    attempt_times = []

    def delayed_gps_power():
        time.sleep(0.04)
        assert rails.on("gps", [rail_file]) is True
        powered_at[0] = time.monotonic()

    def cold_boot_port_factory(**kwargs):
        # Verify real transport preflight (require_power=True) passes at the moment open() runs.
        scout_companion_transport.preflight(cardputer=True, root=root)
        attempt_times.append(time.monotonic())
        if len(attempt_times) == 1:
            raise OSError("Scout SYNC-2W handshake failed")
        return _FakeCompanionTransport(ONE)

    orig_connect = app.nodes._connect_scout

    def real_cold_connect(connector):
        real = scout_companion.CompanionConnector(
            cardputer=connector.cardputer,
            enabled=connector.enabled,
            profile=connector.profile,
            cancelled=connector.cancelled,
            scan_band=connector.scan_band,
            rails=connector.rails,
            recovery=connector.recovery,
            port_factory=cold_boot_port_factory,
        )
        return orig_connect(real)

    monkeypatch.setattr(app.nodes, "connect_scout", real_cold_connect)
    gps_power_thread = threading.Thread(target=delayed_gps_power, daemon=True)
    assert app.auto_connect_scout("boot") is True
    gps_power_thread.start()
    _wait_thread(app._scout_auto_worker, app)
    gps_power_thread.join(1.0)

    assert powered_at[0] is not None
    assert len(attempt_times) == 2
    # Must never touch GPIO before ext_5v_out turns on, and must honor settle window after 0 -> 1 edge.
    assert attempt_times[0] >= powered_at[0] + 0.06
    assert app.nodes.scout_top_connected() is True
    assert list(app.nodes.links) == [ONE]
    assert [node["id"] for node in app.nodes.known()] == [ONE]

    # Disconnect and release GPS power -> ext_5v_out returns cleanly to 0.
    app.nodes.disconnect_scout()
    rails.restore("gps")
    assert rail_file.read_text().strip() == "0"

    # A quarantine RECOVERY_MARK mid-boot immediately stops further boot retries.
    quarantined_calls = []

    def mark_quarantine(_connector):
        quarantined_calls.append(1)
        hardware.mark_port(scout_companion.PORT, RECOVERY_MARK)
        raise OSError("worker crashed after ready")

    rails.on("gps", [rail_file])
    monkeypatch.setattr(app.nodes, "connect_scout", mark_quarantine)
    assert app.auto_connect_scout("boot") is True
    _wait_thread(app._scout_auto_worker, app)
    assert len(quarantined_calls) == 1
    rails.restore("gps")
    hardware.mark_port(scout_companion.PORT, None)

    # Real __main__.py startup order: gps thread switches 0 -> 1 BEFORE auto_connect_scout("boot") is called.
    # _wait_scout_boot_power must still honor the remaining SCOUT_BOOT_POWER_SETTLE window via rails.switched_on_at().
    assert rail_file.read_text().strip() == "0"
    monkeypatch.setattr(app, "SCOUT_BOOT_POWER_SETTLE", 0.14)
    assert rails.on("gps", [rail_file]) is True
    t_switched = rails.switched_on_at(rail_file)
    assert t_switched is not None
    order_b_times = []

    def pre_powered_connect(connector):
        order_b_times.append(time.monotonic())
        real = scout_companion.CompanionConnector(
            cardputer=connector.cardputer,
            enabled=connector.enabled,
            profile=connector.profile,
            cancelled=connector.cancelled,
            scan_band=connector.scan_band,
            rails=connector.rails,
            recovery=connector.recovery,
            port_factory=lambda **_: _FakeCompanionTransport(ONE),
        )
        return orig_connect(real)

    monkeypatch.setattr(app.nodes, "connect_scout", pre_powered_connect)
    assert app.auto_connect_scout("boot") is True
    _wait_thread(app._scout_auto_worker, app)
    assert len(order_b_times) == 1
    assert order_b_times[0] >= t_switched + 0.12
    assert app.nodes.scout_top_connected() is True
    app.nodes.disconnect_scout()
    rails.restore("gps")
    assert rails.switched_on_at(rail_file) is None

    # Immediate cancellation during cold power wait (ext_5v_out == 0) wakes within ms and makes 0 connect attempts.
    assert rail_file.read_text().strip() == "0"
    monkeypatch.setattr(app, "SCOUT_BOOT_POWER_WAIT", 5.0)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _: pytest.fail("Cancelled power wait must not probe GPIO"))
    t_cancel_start = time.monotonic()
    assert app.auto_connect_scout("boot") is True
    time.sleep(0.02)
    worker = app.cancel_scout_auto()
    _wait_thread(worker, app, timeout=0.5)
    assert time.monotonic() - t_cancel_start < 0.5

    # Unpowered ext_5v_out == 0 with GPS power disabled or wait timeout short-circuits with 0 connect attempts.
    assert rail_file.read_text().strip() == "0"
    app.gps.power = False
    t_off = time.monotonic()
    assert app.auto_connect_scout("boot") is True
    _wait_thread(app._scout_auto_worker, app, timeout=0.5)
    assert time.monotonic() - t_off < 0.3

    app.gps.power = True
    monkeypatch.setattr(app, "SCOUT_BOOT_POWER_WAIT", 0.05)
    t_timeout = time.monotonic()
    assert app.auto_connect_scout("boot") is True
    _wait_thread(app._scout_auto_worker, app, timeout=0.5)
    assert time.monotonic() - t_timeout < 0.4


def test_scout_link_preempts_finished_auto_connect_before_finish_runs_and_surfaces_usb_error(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, _ = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    app.cfg["scout_companion_enabled"] = True

    def ok_connect(connector):
        transport = _FakeCompanionTransport(ONE)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", ok_connect)
    assert app.auto_connect_scout("boot") is True
    worker = app._scout_auto_worker
    worker.join(2.0)
    assert not worker.is_alive() and app.nodes.scout_top_connected() is True

    # Before app.step(0) runs auto.finish(), user opens ScoutLink and presses ENTER.
    app.push(scout_link.ScoutLink())
    page = app.screen
    press(app, "ENTER")
    settle(app, page)
    assert app.nodes.scout_top_connected() is True
    assert list(app.nodes.links) == [ONE]
    assert page.error == ""

    # Duplicate USB error message is preserved cleanly on ScoutLink instead of being masked.
    app.nodes.disconnect_scout()
    monkeypatch.setattr(
        app.nodes, "connect_scout",
        lambda _c: (_ for _ in ()).throw(ValueError("This node is already connected on USB")),
    )
    app.push(scout_link.ScoutLink())
    page2 = app.screen
    press(app, "ENTER")
    settle(app, page2)
    assert page2.error == "This node is already connected on USB"

    # Pending non-standard top_board in cfg blocks same-session enable and auto-connect.
    app.cfg["top_board"] = "palpack"
    assert app.auto_connect_scout("boot") is False
    app._scout_profile = None
    assert scout_gpio.companion_ready_to_enable(app) is False


def test_marker_approved_second_scout_auto_joins_ready_and_suppresses_stale_connect(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, rig = app_with_nodes(tmp_path)
    # Marker-approved host: scout_companion_enabled remains False in user config, while old Scout ONE is saved.
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    assert app.cfg["scout_companion_enabled"] is False
    rig.manager.configured.append({"id": ONE, "name": "Scout Old", "ble": False, "led": "", "board": "scout-c5"})

    def connect_second(connector):
        transport = _FakeCompanionTransport(TWO)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", connect_second)
    assert app.auto_connect_scout("boot") is True
    _wait_thread(app._scout_auto_worker, app)

    # New board TWO is automatically added and Ready; old board ONE is preserved without merging.
    assert [node["id"] for node in app.nodes.known()] == [ONE, TWO]
    assert app.nodes.node(TWO)["connected"] is True and app.nodes.node(TWO)["configured"] is True
    assert node_screens.node_word(app.nodes.node(TWO))[0] == "Ready"
    assert app.nodes.node(ONE)["connected"] is False

    # While TWO occupies the top connector, offline ONE must not advertise Connect C5.
    assert scout_gpio.saved_gpio_available(app, app.nodes.node(ONE)) is False
    assert scout_gpio.reconnect_available(app, app.nodes.node(ONE)) is False
    actions = [key for key, _, _ in node_screens.NodeDetail.actions(app.nodes.node(ONE), app)]
    assert "connect" not in actions and "remove" in actions

    # Once the top connector is disconnected, offline ONE can offer Connect C5 again.
    app.nodes.disconnect_scout()
    assert scout_gpio.saved_gpio_available(app, app.nodes.node(ONE)) is True


def test_manual_connect_second_scout_auto_adds_without_merging_saved_scout(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, rig = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    rig.manager.configured.append({"id": ONE, "name": "Scout Old", "ble": False, "led": "", "board": "scout-c5"})

    def connect_second(connector):
        transport = _FakeCompanionTransport(TWO)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", connect_second)
    app.push(scout_link.ScoutLink())
    page = app.screen
    press(app, "ENTER")
    settle(app, page)

    assert [node["id"] for node in app.nodes.known()] == [ONE, TWO]
    assert app.nodes.node(TWO)["connected"] is True and app.nodes.node(TWO)["configured"] is True
    assert isinstance(app.screen, screens.Nodes)

    # When MAX_NODES plugged-in entries are already saved, manual Connect C5 keeps the full-limit warning toast.
    app.nodes.disconnect_scout()
    for index in range(2, config.MAX_NODES):
        rig.manager.configured.append({"id": f"aa00000000{index:02x}", "name": f"N{index}", "ble": False, "led": ""})
    three = "334455667788"

    def connect_third(connector):
        transport = _FakeCompanionTransport(three)
        real = _real_connector(
            transport, cardputer=True, enabled=True, profile=connector.profile, scan_band=connector.scan_band
        )
        return app.nodes._connect_scout(real)

    monkeypatch.setattr(app.nodes, "connect_scout", connect_third)
    app.push(scout_link.ScoutLink())
    page_full = app.screen
    press(app, "ENTER")
    settle(app, page_full)
    assert app.nodes.node(three)["connected"] is True and app.nodes.node(three)["configured"] is False
    assert str(config.MAX_NODES) in str(app.toast_text)
    assert "connected through the top connector" not in str(app.toast_text)


@pytest.mark.parametrize("message,needle", [
    ("Scout experimental connection is already open", "already open"),
    ("This node is already connected or the node limit is reached", "node limit"),
    ("Scout automatic recovery is still finishing", "still finishing"),
    ("Stop and save the current activity before recovering Scout", "current activity"),
    ("Finishing the previous Scout check", "previous Scout check"),
])
def test_scout_link_surfaces_explicit_manager_rejections_instead_of_generic_fallback(
        tmp_path, monkeypatch, drawn, message, needle):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    app, _ = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda _c: (_ for _ in ()).throw(ValueError(message)))

    app.push(scout_link.ScoutLink())
    page = app.screen
    press(app, "ENTER")
    settle(app, page)

    assert page.error == message
    text = screen_text(app, drawn)
    assert "Could not connect the Scout C5" not in text
    assert needle in text


def test_handheld_disable_companion_persists_false_disconnects_and_respects_root_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "_marks", {})
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    app, _ = app_with_nodes(tmp_path)
    app._scout_profile = scout_companion.CompanionProfile(accepted=True, require_obsclock=True)
    app.cfg["scout_companion_enabled"] = True
    assert app.save() is True

    # Root marker present -> UI must not offer or perform disable.
    monkeypatch.setattr(scout_companion_profile, "read", lambda *a, **k: dict(scout_companion_profile.PROFILE))
    app._scout_companion_marker = None
    assert scout_gpio.companion_can_disable(app) is False
    assert ("D", "Disable") not in scout_link.ScoutLink().hints(app)
    assert ("D", "Disable") not in scout_link.ScoutLinkStatus(ONE).hints(app)
    assert app.disable_scout_companion() is False
    assert app.cfg["scout_companion_enabled"] is True

    # No root marker -> handheld opt-in can be disabled safely once idle.
    monkeypatch.setattr(scout_companion_profile, "read", lambda *a, **k: None)
    app._scout_companion_marker = None
    assert scout_gpio.companion_can_disable(app) is True
    assert ("D", "Disable") in scout_link.ScoutLink().hints(app)
    assert ("D", "Disable") in scout_link.ScoutLinkStatus(ONE).hints(app)

    # Active recording blocks disable.
    monkeypatch.setattr(type(app), "wardriving", property(lambda self: True))
    assert app.disable_scout_companion() is False
    assert app.cfg["scout_companion_enabled"] is True
    monkeypatch.setattr(type(app), "wardriving", property(lambda self: False))

    # Connect live top-connector Scout and test save failure rollback first (existing link stays intact).
    transport = _FakeCompanionTransport(ONE)
    real = _real_connector(transport, cardputer=True, enabled=True, profile=app._scout_profile, scan_band="5")
    assert app.nodes._connect_scout(real) == ONE
    assert app.nodes.scout_top_connected() is True
    orig_save = app.save
    monkeypatch.setattr(app, "save", lambda: False)
    assert app.disable_scout_companion() is False
    assert app.cfg["scout_companion_enabled"] is True
    assert app._scout_profile is not None
    assert app.nodes.scout_top_connected() is True
    monkeypatch.setattr(app, "save", orig_save)

    # Cancel in Confirm dialog keeps Companion enabled and connected.
    app.push(scout_link.ScoutLinkStatus(ONE))
    press(app, "D")
    assert isinstance(app.screen, screens.Confirm)
    press(app, "ENTER")  # default choice 0 = Cancel
    assert app.nodes.scout_top_connected() is True
    assert app.cfg["scout_companion_enabled"] is True

    # Confirm Disable via ScoutLinkStatus ('D' -> 'RIGHT' -> 'ENTER').
    press(app, "D")
    assert isinstance(app.screen, screens.Confirm)
    press(app, "RIGHT")
    press(app, "ENTER")

    assert app.nodes.scout_top_connected() is False
    assert app.cfg["scout_companion_enabled"] is False
    assert config.load(tmp_path / "config.json")["scout_companion_enabled"] is False
    assert app._scout_profile is None
    assert not isinstance(app.screen, scout_link.ScoutLinkStatus)
    assert "disabled" in str(app.toast_text).lower()


def test_scout_cap_doc_reflects_v041_and_dual_rail_evidence():
    text = (os.path.dirname(os.path.dirname(__file__)) + "/docs/Scout-Cap.md")
    content = open(text, encoding="utf-8").read()
    for required in ("v0.4.1", "b529da7", "B5819W", "AW35112FDR", "get_throttled == 0x0", "compat", "noled"):
        assert required in content, required
    for forbidden in ("ESP32-C5 board", "ESP32-C5 node", "ESP32-C5's own USB port", "ESP32-C5 scanners"):
        assert forbidden not in content, forbidden
