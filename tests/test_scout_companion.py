"""Companion profile and handshake acceptance without opening physical ports."""

from collections import deque
from dataclasses import replace

import pytest

from quartermaster.nodes import esp32, scout_companion as companion, scout_gpio
from quartermaster.nodes.scout_managed import ConnectionCancelled, RECOVERY_MARK
from quartermaster.system import hardware
from tests.fakes import Clock


IDENTITY = "102030405060"
CAPS = "wifi24+wifi5+compat+noled+ble+espnow+hub"


def record(body):
    raw = body.encode("ascii")
    checksum = 0
    for byte in raw:
        checksum ^= byte
    return b"@" + raw + b"*%02X\n" % checksum


class Port:
    def __init__(self, clock, *, caps=CAPS, identity=IDENTITY, firmware=companion.FIRMWARE):
        self.clock, self.caps, self.identity, self.firmware = clock, caps, identity, firmware
        self.pending, self.sent = deque(), []
        self.closed, self.failure_reason = False, ""
        self.refuse, self.delay, self.extra_identity_record = "", 0, False

    def write(self, line):
        self.sent.append(line)
        name = line.split(b"*", 1)[0][1:].decode()
        ok = "err" if name == self.refuse else "ok"
        if name == "HELLO":
            self.pending.append(record("I,1,%s,%s,efuse6" % (self.identity, self.identity)))
            if self.extra_identity_record:
                self.pending.append(record("A,0,STOP,ok,"))
            self.pending.append(record("H,1,%s,%s,1.2,4,0,scout-c5,%s,US,0,idle" % (
                self.identity, self.firmware, self.caps)))
        self.pending.append(record("A,1,%s,%s," % (name, ok)))
        return len(line)

    def read_node_record(self):
        self.clock.advance(.05)
        if self.delay:
            self.delay -= 1
            return b"", None
        return (self.pending.popleft(), None) if self.pending else (b"", None)

    def close(self):
        self.closed = True


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(hardware, "_marks", {})
    clock = Clock()
    port = Port(clock)
    connector = companion.CompanionConnector(cardputer=True, enabled=True,
        profile=companion.CompanionProfile(accepted=True), monotonic=clock,
        port_factory=lambda **_: port)
    yield connector, port, clock
    assert not hardware._held


def test_handshake_verifies_idle_identity_capabilities_and_retains_no_stale_data(rig):
    connector, raw, _ = rig
    port = connector.open()
    assert raw.sent == [esp32.command(name) for name in ("STOP", "USB", "HELLO")]
    assert port.verified_identity[2] == IDENTITY
    assert port.profile.expected_factory_id == IDENTITY
    assert port.verify_hello(esp32.hello_record(port.verified_hello))
    assert connector.progress_snapshot()["phase"] == "connected"
    assert not raw.pending
    port.close()
    port.close()
    assert raw.closed


@pytest.mark.parametrize("caps", [CAPS.replace("+hub", ""), CAPS.replace("+espnow", ""),
                                   CAPS + "+gpio-flow2", CAPS + "+hub"])
def test_non_hub_wrong_or_duplicate_capabilities_are_refused(rig, caps):
    connector, port, _ = rig
    port.caps = caps
    with pytest.raises(ValueError, match="capability"):
        connector.open()
    assert port.closed


@pytest.mark.parametrize("caps", [CAPS, CAPS.replace("+ble", ""), CAPS + "+coord1"])
def test_live_optional_capabilities_do_not_invalidate_identity(rig, caps):
    connector, raw, _ = rig
    raw.caps = caps
    port = connector.open()
    port.close()


@pytest.mark.parametrize("firmware", ["0.4.1", "0.4.2", "0.5.0"])
def test_release_semver_at_or_above_minimum_is_accepted_and_locked_for_connection(rig, firmware):
    connector, raw, _ = rig
    raw.firmware = firmware
    port = connector.open()
    assert port.verify_hello(esp32.hello_record(port.verified_hello))
    changed = dict(esp32.hello_record(port.verified_hello), firmware="0.9.0")
    assert not port.verify_hello(changed)
    port.close()


@pytest.mark.parametrize("field,value", [("firmware", "0.4.0"), ("firmware", "0.4.0-rc"),
                                        ("firmware", "0.4.0-rc3"), ("firmware", "0.4.1-rc1"),
                                        ("firmware", "01.4.1"), ("identity", "000000000000"),
                                        ("identity", "ffffffffffff")])
def test_wrong_firmware_or_invalid_identity_never_enters_node_manager(rig, field, value):
    connector, port, _ = rig
    setattr(port, field, value)
    with pytest.raises(ValueError):
        connector.open()
    assert port.closed


@pytest.mark.parametrize("name", ["STOP", "USB", "HELLO"])
def test_refused_idle_or_hello_command_closes_only_new_connection(rig, name):
    connector, port, _ = rig
    port.refuse = name
    with pytest.raises(ValueError, match="refused"):
        connector.open()
    assert port.closed


def test_identity_must_immediately_precede_hello(rig):
    connector, port, _ = rig
    port.extra_identity_record = True
    with pytest.raises(ValueError):
        connector.open()


def test_delayed_response_is_waited_for_within_budget(rig):
    connector, raw, _ = rig
    raw.delay = 40
    port = connector.open()
    port.close()


def test_cancel_before_open_sends_nothing(rig):
    connector, port, _ = rig
    connector.cancelled = lambda: True
    with pytest.raises(ConnectionCancelled):
        connector.open()
    assert not port.sent


def test_recovery_factory_pins_identity_and_preserves_settings(rig):
    connector, _, _ = rig
    factory = connector.recovery_factory(IDENTITY)
    cancellation = lambda: False
    replacement = factory(cancellation)
    assert replacement.recovery and replacement.cancelled is cancellation
    assert replacement.profile.expected_factory_id == IDENTITY
    assert replacement.port_factory is connector.port_factory
    assert replacement.scan_band == connector.scan_band
    replacement.profile = replace(replacement.profile, expected_factory_id="aabbccddeeff")
    with pytest.raises(ValueError):
        replacement.open()


def test_unresolved_flow_session_prevents_companion_open(rig):
    connector, port, _ = rig
    hardware.mark_port(scout_gpio.PORT, RECOVERY_MARK)
    with pytest.raises(ValueError, match="Existing Scout"):
        connector.open()
    assert not port.sent


def test_unapproved_or_other_platform_profile_cannot_open(rig):
    connector, port, _ = rig
    for field in ("cardputer", "enabled"):
        setattr(connector, field, False)
        with pytest.raises(ValueError):
            connector.open()
        setattr(connector, field, True)
    connector.profile = replace(connector.profile, accepted=False)
    with pytest.raises(ValueError):
        connector.open()
    assert not port.sent


def test_power_claim_does_not_release_gps_owner(rig, tmp_path, monkeypatch):
    from quartermaster.system.power import Rails
    connector, _, _ = rig
    rail = tmp_path / "power"
    rail.write_text("0")
    monkeypatch.setattr(hardware, "TOP_PORT_POWER", rail)
    rails = Rails([rail])
    assert rails.on("gps")
    connector.rails = rails
    port = connector.open()
    port.close()
    assert rail.read_text() == "1"
    rails.restore("gps")
    assert rail.read_text() == "0"
