"""A recovered Scout cannot inherit an expired exact-channel ownership claim."""

from copy import deepcopy
import threading

from tests import test_scout_managed
from tests.test_nodes import TWO
from tests.test_scout_auto_recovery import break_link, setup, settle
from tests.test_scout_managed import pump
from tests.test_shared_node_integration import ALL_WIFI, adapter
from tests.test_shared_scan import Harness, INTERNAL, assert_partition


shared = test_scout_managed.shared


def shared_drive(shared):
    device, env, leases, connector, manager, owner, received = setup(shared)
    manager.set_wifi_band(TWO, "5")
    internal = dict(INTERNAL, freqs=[value for value in ALL_WIFI if value < 2500])
    host = Harness([internal, adapter(1), adapter(2)], nodes=manager, owner=owner)
    for _ in range(100):
        pump(manager, device, count=10)
        host.now = device.clock()
        host.cycle()
        host.subject._tick()
        if host.subject.status["state"] == "active":
            assert_partition(host.subject, ALL_WIFI)
            return device, env, leases, manager, owner, received, host
    raise AssertionError(host.subject.status)


def test_scout_recovery_invalidates_old_shares_and_requires_new_running_receipts(shared):
    device, env, leases, manager, owner, received, host = shared_drive(shared)
    try:
        ticket, generation = host.subject.ticket, host.subject.generation
        before = manager.channel_participants(owner)[0]
        configured, recording = deepcopy(manager.configured), manager.recording_generation
        gps_state = manager.gps_source, manager.top_real, manager.top_reserved
        old = manager.links[TWO]
        old._wifi = [{"bssid": "02:00:00:00:00:01", "heard": device.clock()}]
        old._batch_generation = recording
        break_link(device, manager)
        settle(manager)
        current = manager.channel_participants(owner)[0]
        assert current["participant_id"] != before["participant_id"]
        assert not current["operational_claim"] and current["status_at"] is None
        assert manager._shared_channels.ticket is None
        assert not manager.commit_channel_shares(ticket, generation, ALL_WIFI)
        assert manager.owner is owner and manager.recording_generation == recording
        assert manager.configured == configured
        assert (manager.gps_source, manager.top_real, manager.top_reserved) == gps_state
        assert [record["bssid"] for record in received].count("02:00:00:00:00:01") == 1
        host.now = device.clock()
        host.subject._tick()
        assert not host.subject.retired
        assert host.subject.generation > generation
        assert before["participant_id"] not in host.subject.node_targets
        assert all(member.current == member.fingerprint[5] for member in host.subject.members.values())
        # The fresh transport first resumes its ordinary plan. Reallocation
        # must then obtain current control/status replies for this identity,
        # expand replacement USB work, and commit a new exact node share.
        for _ in range(100):
            pump(manager, device, count=10)
            host.now = device.clock()
            host.cycle()
            host.subject._tick()
            if host.subject.status["state"] == "active":
                break
        assert_partition(host.subject, ALL_WIFI)
        fresh = manager.channel_participants(owner)[0]
        assert fresh["operational_claim"] and fresh["share_phase"] == "committed"
        assert fresh["participant_id"] == current["participant_id"]
        assert fresh["participant_id"] != before["participant_id"]
        assert host.subject.ticket is not ticket
        assert manager.configured == configured
        assert (manager.gps_source, manager.top_real, manager.top_reserved) == gps_state
        assert manager.active_count(owner) == 1
        assert [record["bssid"] for record in received].count("02:00:00:00:00:01") == 1
    finally:
        host.finish()
        manager.detach(owner)
        manager.disconnect_scout()
    assert leases.owner is None


def test_stop_during_recovery_fences_both_connection_and_shared_plan_commit(shared):
    device, env, leases, manager, owner, received, host = shared_drive(shared)
    entered, proceed = threading.Event(), threading.Event()
    original_factory = manager._scout_recovery.factory
    def factory(cancelled):
        fresh = original_factory(cancelled)
        original_pause = fresh.pause
        def pause(seconds):
            entered.set()
            assert proceed.wait(2)
            original_pause(seconds)
        fresh.pause = pause
        return fresh
    manager._scout_recovery.factory = factory
    ticket, generation = host.subject.ticket, host.subject.generation
    try:
        break_link(device, manager)
        assert entered.wait(2)
        manager.detach(owner)
        replacement = object()
        manager.attach(replacement, lambda records, adapter: received.extend(records))
        assert not manager.commit_channel_shares(ticket, generation, ALL_WIFI)
        proceed.set()
        settle(manager)
        assert TWO not in manager.links and manager.channel_participants(replacement) == ()
        assert leases.owner is None
    finally:
        proceed.set()
        settle(manager)
        host.finish()
        manager.disconnect_scout()
