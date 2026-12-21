"""Real host coordinator and node manager with synthetic native wire and USB receipts."""

import pytest

from quartermaster.nodes import esp32
from quartermaster.nodes.shared_channels import STATUS_SECONDS, frequency
from quartermaster.radio import planner
from tests.fakes import Clock
from tests.test_nodes import ONE, TWO, node_cfg
from tests.test_shared_scan import Harness, INTERNAL, assert_partition


ALL_WIFI = tuple(frequency(item) for item in planner.channels("US")) + (5955, 5975, 6115)


def adapter(number):
    return {"interface": "wlan%d" % number, "phy": "phy%d" % number, "external": True,
            "radio_id": "wifi:" + ("%032x" % number), "freqs": list(ALL_WIFI),
            "bands": ["2.4", "5", "6"], "ifindex": number + 3}


def install_node(manager, node_id, *, scout=False):
    entry = dict(node_cfg(node_id)["nodes"][0], wifi_band="5")
    if manager._entry(node_id) is None:
        manager.configured.append(entry)
    link = esp32.NodeLink("synthetic-" + node_id, None, manager, manager.clock)
    board = "scout-c5" if scout else "c5"
    caps = "wifi24+wifi5+ble+espnow" + ("+gpio-flow2" if scout else "")
    link.hello = esp32.hello_record(["H", "1", node_id, "1.3.2", "1.2", "4", "0", board,
                                    caps, "US", "0", "idle"])
    link.identity = {"factory": node_id, "legacy": "112233445566"}
    link.ready, link.additive = True, scout
    link.transport = "scout-gpio-poll-v2" if scout else ""
    manager.links[node_id] = link
    with manager.lock:
        manager._key = None
        manager._replan()
    return link


class NativeWire:
    """Acknowledge exactly the queued host command, then report the applied plan."""

    def __init__(self, manager):
        self.manager, self.devices = manager, {}

    @staticmethod
    def emit(link, fields):
        body = ",".join(str(value) for value in fields).encode()
        wire = b"@" + body + b"*%02X\n" % esp32.xor(body)
        link._take(wire, link.clock())

    def service(self, *, status=True):
        for link in tuple(self.manager.links.values()):
            device = self.devices.setdefault(link, {"seq": 0, "plan": 0, "running": False})
            while link._outbox:
                request = link._outbox.popleft().rstrip(b"\n")
                assert request.startswith(b"#")
                # Host requests and native replies use the same payload XOR.
                # The host reply parser deliberately accepts only @ framing.
                fields = esp32.parse(b"@" + request[1:])
                assert fields
                name, detail = fields[0], ""
                if name == "PLAN":
                    device["plan"] = int(fields[1])
                    detail = fields[1]
                elif name == "START":
                    device["running"] = True
                elif name == "STOP":
                    device["running"] = False
                device["seq"] += 1
                self.emit(link, ["A", device["seq"], name, "ok", detail])
            if status and device["running"]:
                device["seq"] += 1
                self.emit(link, ["S", device["seq"], "1000", "2", "500", "10", "0", "0",
                                 device["plan"], "100000", "run"])


class Integration:
    def __init__(self):
        self.clock = Clock()
        self.manager = esp32.NodeManager(allow_scout=True, threads=False, clock=self.clock)
        self.scout = install_node(self.manager, TWO, scout=True)
        self.owner = object()
        self.manager.attach(self.owner, lambda records, radio: None)
        internal = dict(INTERNAL, freqs=[value for value in ALL_WIFI if value < 2500])
        self.host = Harness([internal, adapter(1), adapter(2)], nodes=self.manager, owner=self.owner)
        self.host.now = self.clock()
        self.wire = NativeWire(self.manager)
        self.wire.service()

    def cycle(self, *, node_status=True):
        self.host.now = self.clock()
        self.wire.service(status=node_status)
        self.host.cycle()
        self.host.subject._tick()
        self.clock.now += .1

    def settle(self):
        for _ in range(100):
            self.cycle()
            if self.host.subject.status["state"] == "active":
                return
        raise AssertionError(self.host.subject.status)

    def close(self):
        self.host.finish()
        self.manager.detach(self.owner)


@pytest.fixture
def system():
    test = Integration()
    yield test
    test.close()


def test_two_usb_plus_scout_five_ghz_converge_to_disjoint_complete_work(system):
    system.settle()
    assert_partition(system.host.subject, ALL_WIFI)
    rows = system.manager.channel_participants(system.owner)
    assert len(rows) == 1 and rows[0]["operational_claim"] and rows[0]["share_phase"] == "committed"
    assert rows[0]["frequencies"] and all(5000 < value < 5900 for value in rows[0]["frequencies"])
    assert system.manager.configured[0]["wifi_band"] == "5"


@pytest.mark.parametrize("fault", ["disconnect", "stale"])
def test_node_loss_restores_full_work_without_false_confirmed_state(system, fault):
    system.settle()
    ticket, generation = system.host.subject.ticket, system.host.subject.generation
    previous = system.manager.channel_participants(system.owner)[0]
    if fault == "disconnect":
        link = system.manager.links[TWO]
        link.closed = True
        system.manager.closed(link)
    else:
        system.clock.now += STATUS_SECONDS + .1
    system.cycle(node_status=False)
    assert not system.host.subject.retired
    assert system.host.subject.generation > generation
    assert not system.manager.commit_channel_shares(ticket, generation, ALL_WIFI)
    # Missing/stale node ownership cannot survive an epoch change. Any
    # immediately confirmed layout must be backed by replacement USB work.
    if system.host.subject.status["state"] == "active":
        assert_partition(system.host.subject, ALL_WIFI)
        assert previous["participant_id"] not in system.host.subject.node_targets
    system.settle()
    assert_partition(system.host.subject, ALL_WIFI)
    if fault == "disconnect":
        assert system.host.subject.ticket is not ticket
        assert system.host.subject.status["node_participant_count"] == 0
    else:
        assert system.host.subject.status["node_participant_count"] == 1


def test_stop_and_new_recording_fence_old_channel_commit(system):
    system.settle()
    ticket, generation = system.host.subject.ticket, system.host.subject.generation
    system.manager.detach(system.owner)
    system.manager.attach(object(), lambda records, adapter: None)
    assert not system.manager.commit_channel_shares(ticket, generation, ALL_WIFI)
    system.host.subject._tick()
    assert system.host.subject.retired


def test_new_native_node_is_added_before_current_receivers_reduce_work(system):
    system.settle()
    previous = {key: tuple(member.current) for key, member in system.host.subject.members.items()}
    install_node(system.manager, ONE)
    system.host.sources()
    assert not system.host.subject.retired
    assert system.host.subject.status["state"] == "pending"
    for key, before in previous.items():
        assert set(before).issubset(system.host.subject.members[key].current)
    system.settle()
    assert_partition(system.host.subject, ALL_WIFI)
    assert system.host.subject.status["node_participant_count"] == 2


def test_removing_all_usb_restores_scout_coverage_and_replug_rebalances(system):
    system.settle()
    ticket, generation = system.host.subject.ticket, system.host.subject.generation
    scout = system.manager.channel_participants(system.owner)[0]
    system.host.adapters = [item for item in system.host.adapters if item.get("external") is False]
    system.settle()
    restored = system.manager.channel_participants(system.owner)[0]
    assert not system.host.subject.retired
    assert system.host.subject.status["uncovered_channels"] == 3
    assert restored["frequencies"] == restored["legal_frequencies"]
    assert restored["operational_claim"]
    assert not system.manager.commit_channel_shares(ticket, generation, ALL_WIFI)
    assert system.manager.configured[0]["wifi_band"] == "5"
    system.host.adapters.append(adapter(1))
    system.settle()
    assert_partition(system.host.subject, ALL_WIFI)
    current = system.manager.channel_participants(system.owner)[0]
    assert current["participant_id"] == scout["participant_id"]
    assert current["share_phase"] == "committed" and current["operational_claim"]


def test_stock_plus_scout_without_usb_uses_configured_band_and_fresh_receipts(system):
    system.host.adapters = [item for item in system.host.adapters if item.get("external") is False]
    system.settle()
    expected = tuple(frequency(item) for item in planner.channels("US"))
    assert_partition(system.host.subject, expected)
    row = system.manager.channel_participants(system.owner)[0]
    assert row["frequencies"] == row["legal_frequencies"]
    assert row["operational_claim"] and row["share_phase"] == "committed"
    assert system.host.subject.status["usb_participant_count"] == 0
    assert system.host.subject.status["node_participant_count"] == 1
    assert system.manager.configured[0]["wifi_band"] == "5"


def test_recovered_saved_scout_replaces_old_band_scope_without_inheriting_receipts(system):
    system.host.adapters = [item for item in system.host.adapters if item.get("external") is False]
    system.settle()
    previous = system.manager.channel_participants(system.owner)[0]
    old = system.manager.links[TWO]
    old.closed = True
    system.manager.closed(old)
    system.manager.set_wifi_band(TWO, "2.4")
    install_node(system.manager, TWO, scout=True)
    changed = system.manager.channel_participants(system.owner)[0]
    assert changed["source_id"] == previous["source_id"]
    assert changed["participant_id"] != previous["participant_id"]
    assert not changed["operational_claim"]
    system.settle()
    expected = tuple(frequency(item) for item in planner.channels("US") if item[0] == "2.4")
    assert_partition(system.host.subject, expected)
    assert system.host.subject.required == expected and system.host.subject.uncovered == ()
    assert system.manager.configured[0]["wifi_band"] == "2.4"


def test_recovered_scout_cannot_inherit_the_old_connection_receipt(system):
    system.settle()
    old_ticket, generation = system.host.subject.ticket, system.host.subject.generation
    old_row = system.manager.channel_participants(system.owner)[0]
    old = system.manager.links[TWO]
    old.closed = True
    system.manager.closed(old)
    replacement = install_node(system.manager, TWO, scout=True)
    new_row = system.manager.channel_participants(system.owner)[0]
    assert new_row["participant_id"] != old_row["participant_id"]
    assert not new_row["operational_claim"] and new_row["status_at"] is None
    assert replacement is not old
    system.host.subject._tick()
    assert not system.host.subject.retired
    assert system.host.subject.generation > generation
    assert not system.manager.commit_channel_shares(old_ticket, generation, ALL_WIFI)
    assert old_row["participant_id"] not in system.host.subject.node_targets
    assert all(member.current == member.fingerprint[5] for member in system.host.subject.members.values())
    system.settle()
    current = system.manager.channel_participants(system.owner)[0]
    assert current["operational_claim"] and current["share_phase"] == "committed"
    assert current["participant_id"] == new_row["participant_id"]
    assert system.host.subject.ticket is not old_ticket
    assert_partition(system.host.subject, ALL_WIFI)
