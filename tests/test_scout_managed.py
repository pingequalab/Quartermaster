"""Guarded experimental GPIO connection through the real portable core; no devices."""

from dataclasses import replace

import pytest

from quartermaster.nodes import esp32, scout_managed
from quartermaster.nodes.scout_poll import Frame, Kind
from quartermaster.radio import planner
from quartermaster.system import hardware
from tests import test_scout_poll_host
from tests.fakes import FakeAir, FakeHub
from tests.test_nodes import AIR1, ONE, TWO, node_cfg, two_nodes
from tests.test_scout_gpio import Leases, snapshot
from tests.test_scout_poll_host import Device


shared = test_scout_poll_host.shared
VERSION = "1.3.2-scout-gpio-exp.1"
CAPS = "wifi24+wifi5+ble+espnow+gpio-flow2"


@pytest.mark.parametrize("failure", [False, True])
def test_shared_power_owner_survives_gps_release_and_cleans_up(shared, tmp_path, monkeypatch, failure):
    from quartermaster.system.power import Rails
    device, env, leases, connector = connection(shared)
    path = tmp_path / "top"
    path.write_text("0")
    rails = Rails([path], keep=lambda _: False)
    assert rails.on("gps")
    connector.rails = rails
    monkeypatch.setattr(hardware, "TOP_PORT_POWER", path)
    real_open = env.open

    def release_gps_before_open():
        rails.restore("gps")
        assert path.read_text() == "1"
        if failure:
            raise OSError("Synthetic open failure")
        return real_open()

    env.open = release_gps_before_open
    if failure:
        with pytest.raises(OSError, match="Synthetic"):
            connector.open()
    else:
        port = connector.open()
        assert path.read_text() == "1"
        port.close()
        port.close()
    assert path.read_text() == "0" and leases.owner is None
    assert not rails._users and not rails._original


def test_power_claim_refusal_never_opens_gpio(shared, tmp_path, monkeypatch):
    from quartermaster.system.power import Rails
    device, env, leases, connector = connection(shared)
    path = tmp_path / "top"
    path.write_text("0")
    connector.rails = Rails([path])
    monkeypatch.setattr(hardware, "TOP_PORT_POWER", path)
    with pytest.raises(ValueError, match="power is unavailable"):
        connector.open()
    assert env.opens == 0 and leases.owner is None and path.read_text() == "0"


@pytest.mark.parametrize("baud", [True, 0, 9600, 57600, "38400"])
def test_only_reviewed_profile_baud_allowed(shared, baud):
    device, env, leases, connector = connection(shared, baudrate=baud)
    assert not connector.available()
    with pytest.raises(ValueError):
        connector.open()
    assert env.opens == 0 and leases.owner is None


def test_slow_profile_does_not_accept_a_different_environment_baud(shared):
    device, env, leases, connector = connection(shared, baudrate=38400)
    env.baudrate = 115200
    with pytest.raises(ValueError, match="UART speed"):
        connector.open()
    assert env.opens == 0 and leases.owner is None


def test_selected_profile_creates_matching_environment(shared, monkeypatch):
    device, env, leases, connector = connection(shared, baudrate=38400)
    calls = []
    connector.environment = None
    monkeypatch.setattr(scout_managed.scout_gpio, "_Environment",
                        lambda **kw: calls.append(kw) or env)
    port = connector.open()
    port.close()
    assert calls == [{"baudrate": 38400}]


class Scout(FakeHub):
    def _hello(self):
        self.last_hello = self.clock()
        self._emit("I", "1", self.node_id, "112233445566", "efuse6", seq=False)
        self._emit("H", "1", self.node_id, self.firmware, "1.2", "4", "0", self.board, self.caps,
                   self.country, str(self.plan["version"] if self.plan else 0),
                   "run" if self.running else "idle", seq=False)


class EmulatedDevice(Device):
    def __init__(self, lib):
        super().__init__(lib, chunk=7)
        self.node = Scout(TWO, clock=self.clock, caps=CAPS, firmware=VERSION, board="scout-c5",
                          flash_mb=4, psram_mb=0, airs=[FakeAir(AIR1)])
        self.node.out.clear()

    def flush(self):
        lines, self.node.out = bytes(self.node.out), bytearray()
        for line in lines.splitlines(keepends=True):
            if line.startswith(b"@"):
                assert self.enqueue(line, uncertainty_ms=20 if line.startswith(b"@W,") else 0xffffffff)

    def write(self, wire, timeout):
        count = super().write(wire, timeout)
        line = self.command()
        if line is not None:
            self.node.receive(line)
            self.flush()
        if Frame.decode(wire).kind == Kind.CLOSE:
            self.node.running = False
        return count


class LeaseRegistry(Leases):
    def mark_port(self, path, mark):
        assert path == "/dev/ttyRFU0"
        self.mark = mark


class Environment:
    def __init__(self, device):
        self.device = device
        self.state = snapshot()
        self.opens = 0
        self.closed = False
        self.timeout = self.write_timeout = .5
        self.stale = b""
        self.request = bytearray()
        self.snapshots = []

    def snapshot(self):
        self.snapshots.append(self.state)
        return self.state

    def clock(self, remaining):
        assert 0 < remaining <= .5

    def open(self):
        self.opens += 1
        return self

    def verify_open(self, port, before):
        assert port is self and before == self.state

    def write(self, data):
        self.request.extend(data)
        if self.request.endswith(b"\n"):
            wire = bytes(self.request)
            self.request.clear()
            assert self.device.write(wire, self.write_timeout) == len(wire)
        return len(data)

    def read(self, size):
        if self.stale:
            data, self.stale = self.stale[:size], self.stale[size:]
            return data
        return self.device.read(size, self.timeout)

    def close(self):
        self.closed = True


def connection(shared, **profile_changes):
    device = EmulatedDevice(shared)
    env, leases = Environment(device), LeaseRegistry()
    profile = scout_managed.FirmwareProfile(VERSION, accepted=True, clock_rate_error_ppm=10000,
                                            allow_historical_placement=True)
    profile = replace(profile, **profile_changes)
    connector = scout_managed.ScoutConnector(cardputer=True, enabled=True, profile=profile, environment=env,
                                            leases=leases, monotonic=device.clock,
                                            kernel=lambda: scout_managed.KERNEL, nonce=lambda: 123)
    return device, env, leases, connector


def pump(manager, device, count=30):
    for _ in range(count):
        manager.pump()
        device.clock.now += .05
        device.node.tick()
        device.flush()


@pytest.fixture(autouse=True)
def release_hardware_marks():
    yield
    hardware._held.clear()
    hardware._marks.clear()


@pytest.mark.parametrize("fault", ["platform", "disabled", "profile", "acceptance", "kernel", "host", "busy", "stale"])
def test_connection_refuses_unaccepted_or_changed_host_without_protocol(shared, fault):
    device, env, leases, connector = connection(shared)
    if fault == "platform":
        connector.cardputer = False
    elif fault == "disabled":
        connector.enabled = False
    elif fault == "profile":
        connector.profile = None
    elif fault == "acceptance":
        connector.profile = replace(connector.profile, accepted=False)
    elif fault == "kernel":
        connector.kernel = lambda: "other"
    elif fault == "host":
        env.state = replace(env.state, aux_clock=399999999)
    elif fault == "busy":
        leases.mark = "gps"
    else:
        env.stale = b"x"
    with pytest.raises(Exception):
        connector.open()
    assert not device.writes and leases.owner is None
    assert env.opens == (fault == "stale")


def test_fresh_country_01_identity_opens_only_the_prepared_link_and_releases_it(shared):
    device, env, leases, connector = connection(shared)
    port = connector.open()
    assert port.verified_hello[9] == "01" and port.verified_hello[2] == TWO
    assert device.node.commands == ["HELLO"] and leases.owner is not None
    assert all(item == snapshot() for item in env.snapshots)
    port.close()
    assert env.closed and leases.owner is None and leases.mark is None
    assert Frame.decode(device.writes[-1]).kind == Kind.CLOSE


@pytest.mark.parametrize("attribute,value", [("firmware", "1.1.0"), ("caps", "wifi24+wifi5+ble+espnow"),
                                             ("board", "stamp-c5"), ("country", "ZZ")])
def test_factory_or_unverified_firmware_never_enters_managed_nodes(shared, attribute, value):
    device, env, leases, connector = connection(shared)
    setattr(device.node, attribute, value)
    manager = esp32.NodeManager(allow_scout=True, threads=False, clock=device.clock)
    with pytest.raises(ValueError):
        manager.connect_scout(connector)
    assert manager.links == {} and leases.owner is None and env.closed


def test_managed_scanner_is_additive_and_preserves_native_usb_channel_plan(shared, tmp_path):
    device, env, leases, connector = connection(shared)
    rig = two_nodes(tmp_path, cfg=node_cfg(ONE, TWO))
    rig.devices["ttyUSB1"].unplug()
    rig.devices["ttyACM0"].caps = "wifi24+ble"
    rig.devices["ttyACM0"]._hello()
    rig.manager.scan()
    rig.manager.clock = device.clock
    got, owner = [], object()
    rig.manager.attach(owner, lambda records, adapter: got.extend((record, adapter) for record in records))
    original = rig.manager.plans[ONE]
    assert rig.manager.connect_scout(connector) == TWO
    rig.manager.set_wifi_band(TWO, "5")
    assert rig.manager.plans[ONE] == original
    assert rig.manager.wifi_bands() == ("wifi24",)
    assert {band for band, _ in planner.share_of(rig.manager.plans[TWO])} == {"5"}
    pump(rig.manager, device, 80)
    assert device.node.running and device.node.wifi("00:11:22:33:44:55", b"test", channel=36, age=2500)
    device.flush()
    pump(rig.manager, device)
    record, adapter = next((record, adapter) for record, adapter in got if record["bssid"] == "00:11:22:33:44:55")
    assert record["position_unknown"] is False and record["lag"] >= 2.5
    assert record["observation_age_upper_ms"] >= record["observation_age_lower_ms"] >= 2480
    assert record["observation_oldest_monotonic"] <= record["observation_latest_monotonic"]
    assert record["observation_latest_monotonic"] - record["observation_oldest_monotonic"] <= 1
    assert record["transport_source"] == record["transport_hub"] == TWO
    assert adapter["additive"] and adapter["transport"] == scout_managed.TRANSPORT
    assert rig.manager.node(TWO)["top_port"] and not rig.manager.links[TWO].send("BOOTLOADER")
    rig.manager.disconnect_scout()
    assert TWO not in rig.manager.links and ONE in rig.manager.links and rig.manager.plans[ONE] == original
    assert env.closed and leases.owner is None


def test_managed_gpio_hub_pairs_and_preserves_wireless_provenance_without_usb_claims(shared):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    manager.set_hub(TWO, True)
    pump(manager, device)
    assert manager.hub()["ready"] and not device.node.running
    assert manager.pair()
    pump(manager, device)
    assert AIR1 in [entry["id"] for entry in manager.joining()]
    assert manager.admit(AIR1, "Air node")
    pump(manager, device)
    got, owner = [], object()
    manager.attach(owner, lambda records, adapter: got.extend((record, adapter) for record in records))
    pump(manager, device)
    assert TWO not in manager.plans and AIR1 in manager.plans and manager.wifi_bands() == ()
    air = device.node.airs[AIR1]
    assert air.running and air.wifi("00:11:22:33:44:66", b"air", age=3000)
    device.node.tick()
    device.flush()
    pump(manager, device)
    record, adapter = next((record, adapter) for record, adapter in got if record["bssid"] == "00:11:22:33:44:66")
    assert record["air"] and record["position_unknown"] and record["lag"] >= 3
    assert record["transport_source"] == AIR1 and record["transport_hub"] == TWO and adapter["additive"]
    assert "observation_oldest_monotonic" not in record and "observation_latest_monotonic" not in record
    assert not manager.identify(AIR1)
    manager.detach(owner)
    pump(manager, device)
    assert not device.node.running
    manager.disconnect_scout()
    assert env.closed and leases.owner is None


def test_pending_connection_is_fenced_when_user_disconnects(shared):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(allow_scout=True, threads=False, clock=device.clock)
    original = connector.open
    def cancelled_open():
        port = original()
        manager.disconnect_scout()
        return port
    connector.open = cancelled_open
    with pytest.raises(ValueError, match="cancelled"):
        manager.connect_scout(connector)
    assert manager.links == {} and leases.owner is None and env.closed


def test_cancelled_connection_before_open_never_touches_the_port(shared):
    device, env, leases, connector = connection(shared)
    connector.cancelled = lambda: True
    with pytest.raises(scout_managed.ConnectionCancelled, match="cancelled"):
        connector.open()
    assert env.opens == 0 and device.writes == [] and leases.owner is None
    assert connector.error == "Scout connection was cancelled"
    assert connector.progress_snapshot() == {"phase": "cancelled", "remaining_seconds": None}


def test_cancelled_identity_command_closes_only_after_complete_reply(shared):
    device, env, leases, connector = connection(shared)
    connector.cancelled = lambda: len(device.writes) >= 2
    with pytest.raises(Exception):
        connector.open()
    assert env.closed and leases.owner is None and leases.mark is None
    assert [Frame.decode(wire).kind for wire in device.writes] == [Kind.OPEN, Kind.COMMAND, Kind.CLOSE]


def test_corrupt_reply_quarantines_port_without_close_or_retry_writes(shared):
    device, env, leases, connector = connection(shared)
    port = connector.open()
    device.change_reply = lambda frame: frame.encode()[:-2] + b"!\n"
    before = len(device.writes)
    with pytest.raises(OSError):
        port.read_node_record()
    assert len(device.writes) == before + 1 and Frame.decode(device.writes[-1]).kind == Kind.POLL
    assert env.closed and leases.owner is None and leases.mark == scout_managed.RECOVERY_MARK
    with pytest.raises(ValueError, match="recovery"):
        connector.open()
    assert len(device.writes) == before + 1


@pytest.mark.parametrize("fault", ["short", "delay"])
def test_interrupted_gpio_burst_never_writes_another_piece_or_cleanup(shared, fault):
    device, env, leases, connector = connection(shared)
    original = env.write
    bursts = []

    def interrupted(part):
        bursts.append(part)
        if len(bursts) == 2:
            if fault == "short":
                return 1
            device.clock.now += .55
        return original(part)

    env.write = interrupted
    with pytest.raises(scout_managed.TransportError):
        connector.open()
    assert len(bursts) == 2 and not device.writes
    assert env.closed and leases.owner is None and leases.mark == scout_managed.RECOVERY_MARK


def test_lost_ack_reply_ends_session_without_repeating_the_record(shared):
    device, env, leases, connector = connection(shared)
    port = connector.open()
    assert device.enqueue(test_scout_poll_host.native(b"L,1,status", b"@"))
    device.change_reply = lambda f: b"" if Frame.decode(device.writes[-1]).kind == Kind.ACK else f.encode()
    with pytest.raises(OSError):
        port.read_node_record()
    assert Frame.decode(device.writes[-1]).kind == Kind.ACK
    assert port.closed and leases.owner is None and leases.mark == scout_managed.RECOVERY_MARK
    count = len(device.writes)
    port.close()
    assert len(device.writes) == count


def test_changed_host_is_closed_and_never_reconfigured(shared):
    device, env, leases, connector = connection(shared)
    port = connector.open()
    env.state = replace(env.state, powered=False)
    device.clock.now += 3
    before = len(device.writes)
    with pytest.raises(OSError):
        port.read_node_record()
    assert len(device.writes) == before and env.closed and leases.owner is None
    assert leases.mark == scout_managed.RECOVERY_MARK and env.state.powered is False


def test_periodic_slow_host_guard_keeps_wire_budget_and_nonblocking_surplus_read(shared):
    device, env, leases, connector = connection(shared)
    port = connector.open()
    device.clock.now += 3
    normal_clock = env.clock
    guards = []

    def slow_clock(remaining):
        assert not device.pending, "Guard must run before a request, not during its reply"
        guards.append(remaining)
        device.clock.now += .4
        normal_clock(remaining)

    env.clock = slow_clock
    # Accumulated slow host checks cannot use the deadline of a later wire exchange.
    normal_snapshot = env.snapshot
    def slow_snapshot():
        assert not device.pending
        device.clock.now += .2
        return normal_snapshot()
    env.snapshot = slow_snapshot
    line, metadata = port.read_node_record()
    assert line == b"" and metadata is None
    assert guards == [.4] and not port.client.io.failed and not port.closed
    assert leases.owner is not None and leases.mark is None
    port.close()
    assert env.closed and leases.owner is None


def test_changed_running_firmware_identity_closes_managed_gpio_link(shared):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    device.node.firmware = "1.1.0"
    device.node._hello()
    device.flush()
    for _ in range(4):
        manager.pump()
    assert TWO not in manager.links and manager.node(TWO)["error"] == esp32.IDENTITY_REVIEW
    assert env.closed and leases.owner is None


@pytest.mark.parametrize("selected,expected", [("2.4", "2.4"), ("5", "5"), ("all", "auto")])
def test_new_gpio_node_uses_selected_band_but_keeps_existing_choice(shared, selected, expected):
    device, env, leases, connector = connection(shared)
    connector.scan_band = selected
    manager = esp32.NodeManager(allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    manager.add(TWO)
    assert manager.node(TWO)["wifi_band"] == expected
    manager.set_wifi_band(TWO, "2.4")
    manager.add(TWO)
    assert manager.node(TWO)["wifi_band"] == "2.4"
    manager.disconnect_scout()


def test_transport_status_is_worker_sampled_and_ui_snapshot_never_performs_io(shared):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    device.clock.now += 3
    manager.pump()
    before = len(device.writes)
    for _ in range(20):
        status = manager.node(TWO)["transport_status"]
        assert status["counter_scope"] == "device_runtime"
        assert status["queued"] >= 0 and status["capacity_refusals"] == 0
        assert status["abandoned"] == status["invalid"] == status["unplaced"] == 0
    assert len(device.writes) == before
    manager.disconnect_scout()


@pytest.mark.parametrize("expected", ["bad", "A0B1C2D3E4F6", "000000000000", "ffffffffffff", 123])
def test_invalid_backed_up_identity_bound_never_opens_port(shared, expected):
    device, env, leases, connector = connection(shared, expected_factory_id=expected)
    assert not connector.available()
    with pytest.raises(ValueError):
        connector.open()
    assert env.opens == 0 and device.writes == []


def test_wrong_physical_board_stops_after_identity_before_any_scan_or_plan(shared):
    device, env, leases, connector = connection(shared, expected_factory_id="112233445566")
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    with pytest.raises(ValueError, match="backed-up board"):
        manager.connect_scout(connector)
    assert device.node.commands == ["HELLO"] and manager.links == {}
    assert env.closed and leases.owner is None


def test_matching_backed_up_identity_can_join_managed_nodes(shared):
    device, env, leases, connector = connection(shared, expected_factory_id=TWO)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    assert manager.connect_scout(connector) == TWO
    assert connector.profile.matches(manager.links[TWO].hello)
    manager.disconnect_scout()


def test_saved_scout_survives_app_restart_without_claiming_a_live_link(shared):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    saved = []
    manager.on_change = lambda entries: saved.append(entries)
    manager.connect_scout(connector)
    assert saved and saved[-1][0]["board"] == "scout-c5"
    manager.disconnect_scout()
    restarted = esp32.NodeManager({"nodes": saved[-1]}, allow_scout=True, threads=False)
    node = restarted.node(TWO)
    assert node["board"] == "scout-c5" and node["configured"]
    assert not node["connected"] and not node["capabilities"] and node["firmware"] is None
    assert len(restarted.known()) == 1 and not restarted.links


def test_new_scout_records_board_only_after_verified_connection(shared):
    device, env, leases, connector = connection(shared)
    manager = esp32.NodeManager(allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    manager.add(TWO, "Scout Cap")
    assert manager.entries()[0]["board"] == "scout-c5"
    manager.disconnect_scout()


def test_scout_name_alone_never_identifies_hardware():
    manager = esp32.NodeManager({"nodes": [{"id": TWO, "name": "Scout Cap"}]}, allow_scout=True, threads=False)
    assert manager.node(TWO)["board"] is None


def test_scout_saved_label_does_not_enable_non_cardputer_support():
    manager = esp32.NodeManager({"nodes": [{"id": TWO, "name": "Saved node", "board": "scout-c5"}]},
                               allow_scout=False, threads=False)
    assert manager.node(TWO)["board"] is None and not manager.allow_scout
