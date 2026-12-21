"""Native Companion records through the real node manager, without GPIO access.

The connector handshake and physical transport have separate tests. Here an
explicitly verified port is substituted so these checks exercise host roles,
recording boundaries, identity, provenance and cleanup, not a simulated RF claim.
"""

from copy import deepcopy

import pytest

from quartermaster.logbook.timed_position import TimedPositions
from quartermaster.nodes import esp32, scout_companion, scout_recovery
from quartermaster.system import hardware
from tests.fakes import Clock, FakeAir, FakeHub
from tests.test_nodes import ONE, TWO, node_cfg


AIR = "b0b1c2d3e4f5"
CAPS = "wifi24+wifi5+compat+noled+ble+espnow+hub"


class CompanionNode(FakeHub):
    def _hello(self):
        self.last_hello = self.clock()
        self._emit("I", "1", self.node_id, self.node_id, "efuse6", seq=False)
        caps = self.caps + ("+coord1" if self.role == "hub" else "")
        self._emit("H", "1", self.node_id, "0.4.0-rc", "1.2", "4", "0", "scout-c5", caps,
                   self.country, str(self.plan["version"] if self.plan else 0),
                   "run" if self.running else "idle", seq=False)


class VerifiedPort:
    """Complete records with conservative timing, after a synthetic handshake."""

    def __init__(self, device):
        self.device = device
        self.closed = False
        self.failed = False
        self.before_read = None
        self.next_started_at = None
        self.sampled_at = device.clock()
        records = [esp32.parse(line) for line in bytes(device.out).splitlines()]
        self.verified_identity = next(item for item in records if item and item[0] == "I")
        self.verified_hello = next(item for item in records if item and item[0] == "H")
        device.out.clear()

    def write(self, data):
        if self.closed or self.failed:
            raise OSError("Companion session interrupted")
        self.device.receive(data)
        return len(data)

    def read_node_record(self):
        if self.before_read is not None:
            callback, self.before_read = self.before_read, None
            callback()
        if self.closed or self.failed:
            raise OSError("Companion session interrupted")
        self.device.tick()
        self.device.clock.advance(.05)
        self.sampled_at = self.device.clock()
        head, separator, tail = self.device.out.partition(b"\n")
        if not separator:
            return b"", None
        self.device.out = bytearray(tail)
        started = self.device.clock() if self.next_started_at is None else self.next_started_at
        self.next_started_at = None
        return bytes(head + separator), {
            "transport": scout_companion.TRANSPORT,
            "position_unknown": True,
            "transport_record_started_at": started,
            "observation_age_at_monotonic": self.device.clock(),
        }

    def status_snapshot(self):
        return {"sampled_at": self.sampled_at, "failure_reason": "reply-interrupted" if self.failed else "",
                "queued": 0, "rejected": 0, "unplaced": 0}

    def close(self):
        self.closed = True


@pytest.fixture
def companion(monkeypatch):
    clock = Clock()
    leaf = FakeAir(AIR, clock=clock)
    device = CompanionNode(TWO, clock=clock, caps=CAPS, airs=(leaf,), board="scout-c5",
                           flash_mb=4, psram_mb=0, firmware="0.4.0-rc")
    port = VerifiedPort(device)
    connector = scout_companion.CompanionConnector(cardputer=True, enabled=True,
                                                  profile=scout_companion.CompanionProfile(accepted=True),
                                                  monotonic=clock, scan_band="all")
    monkeypatch.setattr(connector, "open", lambda: port)
    # Recovery construction is exercised in connector-specific tests. The
    # manager must not start a real worker/transport when this fake fails.
    monkeypatch.setattr(scout_recovery, "connector_factory", lambda *_: lambda cancelled: connector)
    yield clock, device, leaf, port, connector
    hardware._held.clear()
    hardware._marks.clear()


def pump(manager, clock, count=80):
    for _ in range(count):
        manager.pump()
        clock.advance(.05)


def test_companion_requires_cardputer_platform_before_open(companion, monkeypatch):
    _, _, _, _, connector = companion
    monkeypatch.setattr(connector, "open", lambda: pytest.fail("Other platforms must not open Scout GPIO"))
    manager = esp32.NodeManager(allow_scout=False, threads=False)
    with pytest.raises(ValueError):
        manager.connect_scout(connector)
    assert not manager.links


def test_companion_scanner_preserves_settings_and_does_not_fabricate_gps(companion):
    clock, device, _, port, connector = companion
    cfg = node_cfg(TWO)
    cfg["nodes"][0]["board"] = "scout-c5"
    manager = esp32.NodeManager(cfg, allow_scout=True, threads=False, clock=clock)
    before = deepcopy(manager.configured)
    assert manager.connect_scout(connector) == TWO
    owner, received = object(), []
    manager.attach(owner, lambda rows, adapter: received.extend((row, adapter) for row in rows))
    pump(manager, clock)
    assert manager.configured == before
    assert device.running
    assert manager.node(TWO)["top_port"]
    assert manager.node(TWO)["transport"] == scout_companion.TRANSPORT
    assert device.wifi("02:00:00:00:00:55", b"local-example", channel=36, age=1000)
    pump(manager, clock)
    record, adapter = next(item for item in received if item[0]["bssid"] == "02:00:00:00:00:55")
    assert record["position_unknown"]
    assert record["transport_source"] == record["transport_hub"] == TWO
    assert adapter["additive"]
    assert TimedPositions().place(record, clock()) == (None, None)
    manager.detach(owner)
    pump(manager, clock, 10)
    assert not device.running
    manager.disconnect_scout()
    assert port.closed and not manager.links


def test_companion_hub_relays_leaf_and_never_claims_local_wifi_coverage(companion):
    clock, device, leaf, port, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    manager.connect_scout(connector)
    manager.set_hub(TWO, True)
    pump(manager, clock)
    assert manager.hub()["ready"] and device.role == "hub"
    assert manager.pair()
    pump(manager, clock)
    assert AIR in {item["id"] for item in manager.joining()}
    assert manager.admit(AIR, "Example leaf")
    pump(manager, clock)
    owner, received = object(), []
    manager.attach(owner, lambda rows, adapter: received.extend((row, adapter) for row in rows))
    pump(manager, clock)
    assert TWO not in manager.plans and AIR in manager.plans
    assert leaf.running
    assert leaf.wifi("02:00:00:00:00:66", b"leaf-example", channel=36, age=2000)
    pump(manager, clock)
    record, adapter = next(item for item in received if item[0]["bssid"] == "02:00:00:00:00:66")
    assert record["air"] and record["position_unknown"]
    assert record["transport_source"] == AIR and record["transport_hub"] == TWO
    assert adapter["additive"]
    assert not manager._wireless_coord.recognized(manager.air[AIR])
    manager.detach(owner)
    pump(manager, clock, 10)
    assert not device.running
    manager.disconnect_scout()
    assert port.closed


def test_companion_stop_during_read_cannot_admit_old_record_to_next_drive(companion):
    clock, device, _, port, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    manager.connect_scout(connector)
    first, second, received = object(), object(), []
    manager.attach(first, lambda *_: None)
    pump(manager, clock)
    device.out.clear()
    assert device.wifi("02:00:00:00:00:77", b"old-drive", channel=36)

    def boundary():
        manager.detach(first)
        manager.attach(second, lambda rows, _: received.extend(rows))

    port.before_read = boundary
    manager.links[TWO].pump()
    pump(manager, clock)
    assert not any(row["bssid"] == "02:00:00:00:00:77" for row in received)
    manager.detach(second)
    manager.disconnect_scout()


def test_companion_idle_fault_preserves_cached_status_and_gps_lease(companion):
    clock, _, _, port, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    gps_owner = object()
    assert hardware.hold_port("/dev/serial0", gps_owner)
    manager.connect_scout(connector)
    pump(manager, clock, 5)
    port.failed = True
    assert not manager.links[TWO].pump()
    assert TWO not in manager.links
    info = manager.node(TWO)
    assert info["transport"] == scout_companion.TRANSPORT
    assert info["transport_status"]["failure_reason"] == "reply-interrupted"
    assert info["error"] == esp32.SCOUT_INTERRUPTED
    assert hardware.hold_port("/dev/serial0", object()) is False
    hardware.let_go_port("/dev/serial0", gps_owner)


def test_companion_buffered_previous_activity_record_is_not_counted_in_next_drive(companion):
    clock, device, _, port, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    manager.connect_scout(connector)
    first, second, received = object(), object(), []
    manager.attach(first, lambda *_: None)
    pump(manager, clock)
    device.out.clear()
    assert device.wifi("02:00:00:00:00:88", b"queued-old-drive", channel=36)
    port.next_started_at = clock()
    clock.advance(1)
    manager.detach(first)
    manager.attach(second, lambda rows, _: received.extend(rows))
    pump(manager, clock)
    assert not any(row["bssid"] == "02:00:00:00:00:88" for row in received)
    manager.detach(second)
    manager.disconnect_scout()


def test_companion_does_not_open_over_an_existing_flow_connection(companion, monkeypatch):
    _, _, _, port, connector = companion
    manager = esp32.NodeManager(node_cfg(ONE, TWO), allow_scout=True, threads=False)
    existing = esp32.NodeLink("/dev/ttyRFU0", port, manager)
    existing.transport = "scout-gpio-poll-v2"
    manager.links[ONE] = existing
    monkeypatch.setattr(connector, "open", lambda: pytest.fail("A second Scout transport must not open"))
    with pytest.raises(ValueError):
        manager.connect_scout(connector)
    assert manager.links[ONE] is existing


def test_companion_full_hub_does_not_claim_the_generic_wireless_limit(companion):
    clock, _, _, _, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    manager.connect_scout(connector)
    manager.set_hub(TWO, True)
    pump(manager, clock)
    manager._admitted(False, "full")
    assert manager.pair_error and manager.pair_error != esp32.FULL_WIRELESS
    manager.disconnect_scout()
