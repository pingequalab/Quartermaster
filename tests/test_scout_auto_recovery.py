"""Automatic recovery uses fresh sessions without changing activity ownership."""

from copy import deepcopy
import threading
import time

import pytest

from quartermaster.nodes import esp32, scout_managed, scout_recovery
from quartermaster.nodes.scout_poll import Frame, Kind
from tests import test_scout_managed
from tests.test_nodes import ONE, TWO, node_cfg
from tests.test_scout_managed import connection, pump
from tests.test_scout_recovery import advance_firmware


shared = test_scout_managed.shared


@pytest.fixture(autouse=True)
def immediate_backoff(monkeypatch):
    monkeypatch.setattr(scout_recovery, "BACKOFF_SECONDS", 0)


def setup(shared):
    device, env, leases, connector = connection(shared)
    env.out_waiting = 0
    sessions = iter(range(123, 140))
    connector.nonce = lambda: next(sessions)
    connector.pause = lambda seconds: advance_firmware(device, seconds)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=device.clock)
    manager.connect_scout(connector)
    got, owner = [], object()
    manager.attach(owner, lambda records, adapter: got.extend(records))
    pump(manager, device)
    return device, env, leases, connector, manager, owner, got


def settle(manager):
    until = time.monotonic() + 3
    while time.monotonic() < until:
        with manager.lock:
            thread = manager._scout_recovery.thread
        if thread is None:
            return
        thread.join(.05)
    pytest.fail("Automatic recovery worker did not finish")


def break_link(device, manager):
    link = manager.links[TWO]
    link._outbox.clear()
    def bad_once(frame):
        device.change_reply = lambda response: response.encode()
        return frame.encode()[:-2] + b"!\n"
    device.change_reply = bad_once
    assert not link.pump()
    return link


def test_verified_active_scout_recovers_fresh_session_and_preserves_activity(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    config, bands, generation = deepcopy(manager.configured), manager.bands, manager.recording_generation
    before, count = device.clock(), len(device.writes)
    old = break_link(device, manager)
    settle(manager)
    assert manager.owner is owner and manager.recording_generation == generation
    assert manager.configured == config and manager.bands == bands
    assert manager.links[TWO] is not old and old.closed
    assert manager.scout_recovery_status(TWO)["state"] == "connected"
    assert manager.scout_recovery_status(TWO)["attempts"] == 1
    assert device.clock() - before >= scout_managed.RECOVERY_SECONDS
    frames = [Frame.decode(wire) for wire in device.writes[count:]]
    assert [frame.kind for frame in frames].count(Kind.OPEN) == 1
    assert not any(frame.kind == Kind.CLOSE for frame in frames[:2])
    assert manager.links[TWO].port.client.session != old.port.client.session
    # START does not synthesize a running @S receipt. The emulated firmware
    # publishes status every two seconds, like the real firmware.
    pump(manager, device, count=60)
    assert device.node.running
    assert manager.active_count(owner) == 1
    manager.detach(owner)
    manager.disconnect_scout()
    assert leases.owner is None


def test_already_accepted_batch_is_delivered_once_and_failed_transaction_not_replayed(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    old = manager.links[TWO]
    old._wifi = [{"bssid": "02:00:00:00:00:01", "heard": device.clock()}]
    old._batch_generation = manager.recording_generation
    break_link(device, manager)
    settle(manager)
    pump(manager, device)
    assert [record["bssid"] for record in got].count("02:00:00:00:00:01") == 1
    assert not old.pump() and not old._outbox
    manager.disconnect_scout()


@pytest.mark.parametrize("action", ["detach", "disconnect", "stop", "platform", "remove", "flash", "new-activity"])
def test_cancellation_during_lease_wait_prevents_reconnect_commit(shared, action):
    device, env, leases, connector, manager, owner, got = setup(shared)
    entered, proceed = threading.Event(), threading.Event()
    original_factory = manager._scout_recovery.factory
    def factory(cancelled):
        fresh = original_factory(cancelled)
        advance = fresh.pause
        def pause(seconds):
            entered.set()
            assert proceed.wait(2)
            advance(seconds)
        fresh.pause = pause
        return fresh
    manager._scout_recovery.factory = factory
    break_link(device, manager)
    assert entered.wait(2)
    count = len(device.writes)
    if action == "detach":
        manager.detach(owner)
    elif action == "disconnect":
        manager.disconnect_scout()
    elif action == "stop":
        manager.stop()
    elif action == "platform":
        manager.scout_platform(False)
    elif action == "remove":
        manager.remove(TWO)
    elif action == "flash":
        assert manager.release(TWO) is None
    else:
        manager.detach(owner)
        manager.attach(object(), lambda records, adapter: got.extend(records))
    proceed.set()
    settle(manager)
    assert TWO not in manager.links and len(device.writes) == count
    assert leases.owner is None
    assert manager.scout_recovery_status()["state"] in ("cancelled", "idle")


@pytest.mark.parametrize("stage", ["before-open", "after-open"])
def test_recording_owner_change_fences_pending_open_and_installed_identity(shared, stage, monkeypatch):
    device, env, leases, connector, manager, owner, got = setup(shared)
    original = scout_managed.ScoutConnector.open
    def changed(fresh):
        port = original(fresh) if stage == "after-open" else None
        manager.detach(owner)
        manager.attach(object(), lambda records, adapter: got.extend(records))
        return port if port is not None else original(fresh)
    monkeypatch.setattr(scout_managed.ScoutConnector, "open", changed)
    break_link(device, manager)
    settle(manager)
    assert TWO not in manager.links and leases.owner is None
    assert manager.scout_recovery_status()["state"] in ("cancelled", "idle")


def test_wrong_identity_cannot_join_activity_or_consume_retry_budget_repeatedly(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    device.node.node_id = ONE
    break_link(device, manager)
    settle(manager)
    assert manager.links == {} and leases.owner is None
    status = manager.scout_recovery_status(TWO)
    assert status["state"] == "failed" and status["attempts"] == 1
    assert status["failure_category"] == "verification"
    assert manager.owner is owner and not got


def test_two_attempt_budget_applies_across_repeated_failures_in_same_activity(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    for attempt in (1, 2):
        break_link(device, manager)
        settle(manager)
        assert manager.scout_recovery_status()["state"] == "connected"
        assert manager.scout_recovery_status()["attempts"] == attempt
        pump(manager, device)
    break_link(device, manager)
    settle(manager)
    assert manager.links == {} and manager.scout_recovery_status()["state"] == "failed"
    assert manager.scout_recovery_status()["attempts"] == 2 and env.opens == 3


def test_idle_or_intentionally_disconnected_scout_does_not_auto_open(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    manager.detach(owner)
    break_link(device, manager)
    settle(manager)
    assert env.opens == 1 and manager.links == {}
    assert manager.scout_recovery_status()["attempts"] == 0


def test_recovery_snapshot_is_identity_scoped_cached_and_has_no_private_ids(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    count, snapshots, opens = len(device.writes), len(env.snapshots), env.opens
    status = manager.scout_recovery_status(TWO)
    assert status == {"state": "idle", "attempts": 0, "max_attempts": 2,
                      "phase": "", "remaining_seconds": None, "failure_category": ""}
    assert manager.scout_recovery_status(ONE) == status
    assert (len(device.writes), len(env.snapshots), env.opens) == (count, snapshots, opens)
    assert TWO not in repr(status)
    manager.disconnect_scout()


def test_manual_recovery_active_owner_block_is_not_bypassed(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    manager.disconnect_scout()
    connector.recovery = True
    with pytest.raises(ValueError, match="Stop and save"):
        manager.connect_scout(connector)
    assert env.opens == 1


def test_detach_after_verified_commit_before_worker_start_closes_only_recovered_link(shared, monkeypatch):
    device, env, leases, connector, manager, owner, got = setup(shared)
    original = manager._connect_scout
    def connect_then_save(fresh, token):
        result = original(fresh, token)
        manager.detach(owner)
        return result
    monkeypatch.setattr(manager, "_connect_scout", connect_then_save)
    break_link(device, manager)
    settle(manager)
    assert TWO not in manager.links and leases.owner is None
    assert manager.owner is None and manager.scout_recovery_status()["state"] == "cancelled"


def test_recovery_remains_active_until_abandoned_link_cleanup_finishes(shared, monkeypatch):
    device, env, leases, connector, manager, owner, got = setup(shared)
    original_connect, original_stop = manager._connect_scout, esp32.NodeLink.stop
    cleanup_entered, release_cleanup, cleanup_finished = (threading.Event() for _ in range(3))

    def connect_then_save(fresh, token):
        result = original_connect(fresh, token)
        manager.detach(owner)
        return result

    def blocked_stop(link, reason=""):
        if getattr(link, "_scout_recovery_token", None) is not None:
            cleanup_entered.set()
            try:
                assert release_cleanup.wait(2)
                return original_stop(link, reason)
            finally:
                cleanup_finished.set()
        return original_stop(link, reason)

    monkeypatch.setattr(manager, "_connect_scout", connect_then_save)
    monkeypatch.setattr(esp32.NodeLink, "stop", blocked_stop)
    try:
        break_link(device, manager)
        assert cleanup_entered.wait(2)
        with manager.lock:
            worker = manager._scout_recovery.thread
            assert worker is not None and worker.is_alive()
            assert manager._scout_recovery.active()
            assert TWO in manager.links and leases.owner is not None
        opens = env.opens
        with pytest.raises(ValueError, match="automatic recovery is still finishing"):
            original_connect(connector)
        assert env.opens == opens
    finally:
        release_cleanup.set()
        assert cleanup_finished.wait(2)
        settle(manager)
    assert TWO not in manager.links and leases.owner is None
    assert not manager._scout_recovery.active()


def test_failure_during_successful_worker_exit_retains_the_second_attempt(shared, monkeypatch):
    device, env, leases, connector, manager, owner, got = setup(shared)
    recovery = manager._scout_recovery
    original_valid = recovery.valid
    interrupted = []

    def fail_at_exit(token):
        valid = original_valid(token)
        if valid and recovery.state == "connected" and not interrupted:
            interrupted.append(True)
            break_link(device, manager)
        return valid

    monkeypatch.setattr(recovery, "valid", fail_at_exit)
    break_link(device, manager)
    settle(manager)
    assert interrupted == [True]
    assert manager.scout_recovery_status()["state"] == "connected"
    assert manager.scout_recovery_status()["attempts"] == 2
    assert TWO in manager.links and not manager.links[TWO].closed
    manager.disconnect_scout()
    assert leases.owner is None


def test_immediate_failure_during_new_worker_start_is_not_lost(shared, monkeypatch):
    device, env, leases, connector, manager, owner, got = setup(shared)
    starts = []
    def start(link):
        starts.append(link)
        if len(starts) == 1:
            break_link(device, manager)
    monkeypatch.setattr(esp32.NodeLink, "start", start)
    manager.threads = True
    break_link(device, manager)
    settle(manager)
    assert len(starts) == 2 and starts[0].closed and not starts[1].closed
    assert manager.scout_recovery_status()["state"] == "connected"
    assert manager.scout_recovery_status()["attempts"] == 2
    manager.disconnect_scout()


def test_duplicate_failure_notifications_share_one_recovery_worker(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    entered, proceed = threading.Event(), threading.Event()
    original_factory = manager._scout_recovery.factory
    def factory(cancelled):
        fresh = original_factory(cancelled)
        advance = fresh.pause
        def pause(seconds):
            entered.set()
            assert proceed.wait(2)
            advance(seconds)
        fresh.pause = pause
        return fresh
    manager._scout_recovery.factory = factory
    old = break_link(device, manager)
    assert entered.wait(2)
    worker = manager._scout_recovery.thread
    for _ in range(10):
        manager.closed(old)
    assert manager._scout_recovery.thread is worker
    assert manager.scout_recovery_status()["phase"] == "lease"
    proceed.set()
    settle(manager)
    assert env.opens == 2 and manager.scout_recovery_status()["attempts"] == 1
    manager.disconnect_scout()


def test_recovery_factory_copies_profile_and_does_not_capture_old_ui_cancellation(shared):
    device, env, leases, connector, manager, owner, got = setup(shared)
    connector.cancelled = lambda: True
    connector.scan_band = "2.4"
    fresh = manager._scout_recovery.factory(lambda: False)
    assert not fresh.cancelled() and fresh is not connector and fresh.scan_band == "5"
    assert fresh.profile.expected_factory_id == TWO and connector.profile.expected_factory_id is None
    manager.disconnect_scout()


def test_transport_open_failures_exhaust_two_fresh_attempts_without_replaying(shared, monkeypatch):
    device, env, leases, connector, manager, owner, got = setup(shared)
    calls = []
    def open_failure(fresh):
        calls.append(fresh)
        raise OSError("synthetic absent UART")
    monkeypatch.setattr(scout_managed.ScoutConnector, "open", open_failure)
    old = break_link(device, manager)
    count = len(device.writes)
    settle(manager)
    assert len(calls) == 2 and calls[0] is not calls[1]
    assert manager.scout_recovery_status()["state"] == "failed"
    assert manager.scout_recovery_status()["failure_category"] == "transport"
    assert len(device.writes) == count and old.closed and leases.owner is None
