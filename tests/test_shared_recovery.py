"""Bounded Shared restarts require restored ownership and fresh generation proof."""

from copy import deepcopy
import threading

import pytest

from quartermaster.radio import selected_scan, shared_scan
from tests.test_shared_scan import FREQUENCIES, Harness, INTERNAL, Proxy, assert_partition, radio
from tests.test_shared_node_integration import ALL_WIFI, Integration, adapter
from tests.test_nodes import TWO


TIMEOUT = "Channel sharing did not complete; restoring ordinary scans"


@pytest.fixture
def make():
    tests = []

    def create(adapters, **options):
        test = Harness(adapters, **options)
        tests.append(test)
        return test

    yield create
    for test in tests:
        for member in tuple(test.subject.members.values()) + tuple(
                item for item, _ in test.subject.retiring.values()):
            if member.plan.proxy is not None:
                member.plan.proxy.recovery_ok = True
        test.finish()


@pytest.fixture
def native():
    test = Integration()
    yield test
    test.close()


def cleanup(test):
    # A retirement discovered inside a native stage call starts restoration on
    # the next tick. Start that work before joining the immediate fake helper,
    # so virtual-time retries do not race the operating-system worker schedule.
    test.subject._tick()
    for member in tuple(test.subject.members.values()) + tuple(
            item for item, _ in test.subject.retiring.values()):
        if member.plan.cleanup is not None and member.plan.proxy.recovery_ok:
            member.plan.cleanup.join(2)
            assert not member.plan.cleanup.is_alive()
    test.subject._tick()


def retire(test, reason=TIMEOUT):
    with test.subject.lock:
        test.subject._retire_locked(reason)
    test.subject._tick()
    cleanup(test)


def advance(test, seconds):
    test.now += seconds
    test.subject._tick()


def test_timeout_recovery_requires_new_full_scans_and_internal_receipts(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle()
    before = test.sources()
    pinned = [(source, source["scan_plan"].prepare(source, test.halt))
              for source in before if source.get("external")]
    old_internal = before[0]
    old_members = dict(test.subject.members)
    generation = test.subject.generation
    retire(test)
    assert test.subject.ordinary_restored and test.subject.retired
    assert test.subject.status["reason_code"] == "handoff-timeout"
    advance(test, 9.99)
    assert test.subject.retired and test.subject.recovery_attempts == 0
    advance(test, .02)
    assert not test.subject.retired and test.subject.recovery_attempts == 1
    assert test.subject.generation > generation
    assert not test.subject.members and not test.subject.internal_receipts and not test.subject.fixed
    # A timer creates no lease. A late scan callback cannot create proof in
    # the new generation, even if its metadata is relabelled by a bad caller.
    for source, prepared in pinned:
        source["scan_observer"](prepared, "completed", 1.)
        source["scan_observer"](dict(prepared, shared_generation=test.subject.generation), "error", 1.)
        with pytest.raises(shared_scan._Transition):
            source["scan_plan"].prepare(source, test.halt)
    old_internal["scan_observer"](old_internal, "completed", 1.)
    assert not test.subject.internal_receipts
    assert all(member.plan.proxy is None and member.receipt is None for member in test.subject.members.values())
    assert all(test.subject.members[key] is not member for key, member in old_members.items())
    first = test.cycle(internal=False)
    full = [row for row in first if row.get("scan_policy") == "selected-bands"]
    assert full and tuple(full[0]["scan_freqs"]) == tuple(FREQUENCIES)
    test.settle(internal=False)
    assert_partition(test.subject, FREQUENCIES)
    assert test.subject.fixed == ()
    test.settle()
    assert len(test.subject.fixed) == 1
    assert test.subject.status["recovery_state"] == ""
    assert test.subject.status["reason_code"] == "handoff-timeout"
    test.subject.close()
    assert test.subject.status["reason_code"] == "handoff-timeout"
    assert test.subject.status["state"] == "stopped"


def test_topology_must_be_stable_for_five_seconds_without_resetting_backoff(make):
    test = make([radio(1)])
    test.settle()
    retire(test)
    due = test.subject.recovery_due
    advance(test, 9)
    test.adapters.append(radio(2))
    test.sources()
    assert test.subject.recovery_due == due
    advance(test, 4.99)
    assert test.subject.retired and test.subject.recovery_attempts == 0
    advance(test, .02)
    assert not test.subject.retired and test.subject.recovery_attempts == 1
    test.settle()
    assert_partition(test.subject, FREQUENCIES)


def test_no_survivors_do_not_burn_retries_or_forget_missing_coverage(make):
    test = make([radio(1), radio(2, FREQUENCIES[:9])])
    test.settle()
    retire(test)
    test.adapters = []
    test.sources()
    for _ in range(10):
        advance(test, 100)
    assert test.subject.retired and test.subject.recovery_attempts == 0
    assert test.subject.required == tuple(FREQUENCIES)
    test.adapters = [radio(2, FREQUENCIES[:9])]
    test.sources()
    advance(test, 5)
    test.settle()
    assert test.subject.uncovered == tuple(FREQUENCIES[9:])
    assert test.subject.recovery_attempts == 1


def test_restarts_use_finite_exponential_backoff_and_keep_activity_budgets(make):
    test = make([radio(1)])
    test.settle()
    identity = radio(1)["radio_id"]
    test.subject.physical_failures[identity] = 1
    ticket_context = (("old-native-context", (1, (5180,))),)
    test.subject.ticket_failures[ticket_context] = 2
    required = dict(test.subject.target_sources)
    for attempt, delay in enumerate(shared_scan.RECOVERY_BACKOFF, 1):
        retire(test)
        assert test.subject.recovery_due == test.now + delay
        advance(test, delay - .01)
        assert test.subject.retired and test.subject.recovery_attempts == attempt - 1
        advance(test, .02)
        assert test.subject.recovery_attempts == attempt and not test.subject.retired
        assert test.subject.physical_failures[identity] == 1
        assert test.subject.ticket_failures[ticket_context] == 2
        assert test.subject.target_sources == required
        test.settle()
    retire(test)
    assert test.subject.status["recovery_state"] == "exhausted"
    assert test.subject.status["recovery_remaining_seconds"] is None
    members = dict(test.subject.members)
    for _ in range(4):
        advance(test, 1000)
    assert test.subject.members == members and test.subject.recovery_attempts == 3


def test_uncertain_usb_cleanup_blocks_all_retries_and_has_a_terminal_deadline(make):
    test = make([radio(1)])
    test.settle()
    proxy = next(iter(test.subject.members.values())).plan.proxy
    proxy.recovery_ok = False
    retire(test)
    advance(test, 20)
    assert test.subject.retired and not test.subject.ordinary_restored
    assert test.subject.status["recovery_state"] == "restoring"
    assert test.subject.recovery_attempts == 0
    advance(test, shared_scan.TRANSITION_SECONDS)
    assert test.subject.status["recovery_state"] == "terminal"
    assert test.subject.status["reason_code"] == "ownership-timeout"
    proxy.recovery_ok = True
    cleanup(test)
    advance(test, 100)
    assert test.subject.retired and test.subject.recovery_attempts == 0


def test_usb_settling_expiry_does_not_blame_a_native_node(make):
    test = make([radio(1), radio(2)])
    for _ in range(10):
        test.cycle()
        test.subject._tick()
        if test.subject.phase == "settling":
            break
    assert test.subject.phase == "settling"
    advance(test, shared_scan.FRESH_SECONDS + .01)
    assert test.subject.retired
    assert test.subject.status["reason_code"] == "scan-failed"
    assert test.subject.recoverable


def test_exhausted_physical_radio_remains_paused_across_global_restart(make):
    test = make([radio(1), radio(2)])
    test.settle()
    identity = radio(2)["radio_id"]
    for failure in range(1, 4):
        source = next(source for source in test.sources() if source.get("radio_id") == identity)
        prepared = source["scan_plan"].prepare(source, test.halt)
        source["scan_observer"](prepared, "error", .1)
        cleanup(test)
        assert test.subject.physical_failures[identity] == failure
        advance(test, shared_scan.RETRY_SECONDS * failure)
        test.settle()
    assert identity not in test.subject.members
    quarantine = dict(test.subject.quarantined)
    retire(test)
    advance(test, 10)
    test.settle()
    assert test.subject.recovery_attempts == 1
    assert identity not in test.subject.members
    assert test.subject.physical_failures[identity] == 3
    assert test.subject.quarantined == quarantine
    assert test.subject.status["quarantined_participant_count"] == 1
    assert_partition(test.subject, FREQUENCIES)


@pytest.mark.parametrize("reason,code", [
    ("Node channel plan was rejected; restoring ordinary scans", "plan-rejected"),
    ("Node channel status was invalid; restoring ordinary scans", "invalid-receipt"),
    ("Channel assignments could not be validated; restoring ordinary scans", "invalid-plan"),
    ("Adapter inventory is unavailable; restoring ordinary scans", "inventory-unavailable"),
    ("Too many changed radio identities; restoring ordinary scans", "capacity-limit"),
    ("The recording owner changed; restoring ordinary scans", "owner-changed"),
    ("Node channel ownership repeatedly expired; restoring ordinary scans", "retry-exhausted"),
])
def test_terminal_faults_never_rearm_after_stable_topology(make, reason, code):
    test = make([radio(1)])
    test.settle()
    retire(test, reason)
    advance(test, 1000)
    assert test.subject.retired and test.subject.recovery_attempts == 0
    assert test.subject.status["reason_code"] == code
    assert test.subject.status["recovery_state"] == "terminal"


@pytest.mark.parametrize("operation", ["cancelled", "failed", "release", "prepare", "internal", "attach", "tick"])
def test_stop_started_blocks_retirement_quarantine_and_new_work(make, operation):
    stopped = threading.Event()
    test = make([INTERNAL, radio(1)], stopping=stopped.is_set)
    test.settle()
    sources = test.sources()
    source = sources[1]
    prepared = source["scan_plan"].prepare(source, test.halt)
    before = test.subject.generation, dict(test.subject.physical_failures), dict(test.subject.internal_receipts)
    stopped.set()
    if operation == "cancelled":
        source["scan_observer"](prepared, "cancelled", 1.)
    elif operation == "failed":
        source["scan_plan"].failed(prepared, OSError("cancelled"))
    elif operation == "release":
        source["scan_plan"].release(source["interface"])
    elif operation == "prepare":
        with pytest.raises(shared_scan._Transition):
            source["scan_plan"].prepare(source, test.halt)
    elif operation == "internal":
        sources[0]["scan_observer"](sources[0], "cancelled", 1.)
    elif operation == "attach":
        test.adapters.append(radio(2))
        test.sources()
    else:
        test.subject._tick()
    assert (test.subject.generation, test.subject.physical_failures, test.subject.internal_receipts) == before
    assert not test.subject.quarantined and not test.subject.retired


@pytest.mark.parametrize("phase", ["stabilizing", "backoff"])
@pytest.mark.parametrize("operation", ["close", "stop"])
def test_stopped_recovery_never_rearms(make, phase, operation):
    stopped = threading.Event()
    test = make([radio(1)], stopping=stopped.is_set)
    test.settle()
    retire(test)
    if phase == "backoff":
        advance(test, 5)
    assert test.subject.recovery_state == phase
    if operation == "close":
        test.subject.close()
    else:
        stopped.set()
    advance(test, 100)
    test.sources()
    assert test.subject.retired and test.subject.recovery_attempts == 0


def test_countdown_uses_zero_timestamp_without_extending_stability(make):
    test = make([radio(1)])
    test.now = 0.
    test.settle()
    retire(test)
    assert test.subject.status["recovery_remaining_seconds"] == 10.
    advance(test, 6)
    assert test.subject.status["recovery_remaining_seconds"] == 4.


def test_scanner_halt_is_checked_before_prepare_can_tick_a_due_recovery(make):
    test = make([radio(1)])
    test.settle()
    old = test.sources()[0]
    retire(test)
    test.now += 10
    test.halt.set()
    with pytest.raises(shared_scan._Transition):
        old["scan_plan"].prepare(old, test.halt)
    assert test.subject.retired and test.subject.recovery_attempts == 0


def test_rearm_cannot_bypass_independent_selected_lease_cleanup(make):
    selected = dict(radio(1), scan_selection=["5", "6"])
    test = make([selected])
    test.settle()
    old_source = test.sources()[0]
    old_plan = old_source["scan_plan"]
    retire(test)
    selections = selected_scan.Selections(held=lambda _: True, connect=lambda: (test, "ready", ""),
        proxy=Proxy, clock=lambda: test.now)
    independent = selections.attach(test.sources())[0]
    independent_plan = independent["scan_plan"]
    assert not getattr(independent_plan, "shared_scan_owner", False)
    independent_result = independent_plan.prepare(independent, test.halt)
    assert independent_result["scan_policy"] == "selected-bands"
    independent_plan.proxy.recovery_ok = False
    try:
        advance(test, 10)
        assert not test.subject.retired and test.subject.recovery_attempts == 1
        with pytest.raises(shared_scan._Transition):
            old_plan.prepare(old_source, test.halt)
        assert all(member.plan.proxy is None for member in test.subject.members.values())
        # The normal pipeline sees and closes the independent lease before
        # any fresh Shared plan is exposed to a scanner.
        fresh = selections.attach(test.sources())[0]
        assert fresh["shared_selection_barriers"] == (independent_plan,)
        with pytest.raises(shared_scan._Transition):
            fresh["scan_plan"].prepare(fresh, test.halt)
        assert fresh["scan_plan"].proxy is None
        independent_plan.proxy.recovery_ok = True
        independent_plan.cleanup.join(2)
        assert not independent_plan.cleanup.is_alive()
        result = fresh["scan_plan"].prepare(fresh, test.halt)
        assert result["scan_policy"] == "selected-bands"
        assert set(result["scan_freqs"]) == set(FREQUENCIES[3:])
        assert not set(FREQUENCIES[:3]).intersection(result["scan_freqs"])
        assert independent_plan.proxy.state == "restored"
    finally:
        independent_plan.proxy.recovery_ok = True
        selections.close()
        if independent_plan.cleanup is not None:
            independent_plan.cleanup.join(2)


def test_native_handoff_timeout_restores_then_requalifies_with_new_ticket(native):
    native.settle()
    host, subject = native.host, native.host.subject
    old_ticket, generation = subject.ticket, subject.generation
    host.adapters.append(adapter(3))
    host.sources()
    native.clock.now += 10.01
    host.now = native.clock()
    subject._tick()
    cleanup(host)
    assert subject.retired and subject.status["reason_code"] == "node-expired"
    assert subject.ticket is None and subject.recovery_state == "restoring"
    assert not native.manager.commit_channel_shares(old_ticket, generation, ALL_WIFI)
    # Releasing the ticket is not receipt evidence. The ordinary PLAN and
    # START must be acknowledged and a fresh status must name that plan.
    native.clock.now += 10
    host.now = native.clock()
    subject._tick()
    assert subject.recovery_attempts == 0
    native.wire.service()
    subject._tick()
    assert subject.recovery_attempts == 1 and not subject.retired
    assert subject.ticket is None and not subject.internal_receipts
    native.settle()
    assert subject.ticket is not old_ticket
    assert_partition(subject, ALL_WIFI)
    assert subject.status["recovery_state"] == ""
    assert subject.status["reason_code"] == "node-expired"
    assert native.manager.configured[0]["wifi_band"] == "5"


def test_missing_ordinary_native_receipt_cannot_wait_unbounded_or_bypass_cleanup(native):
    native.settle()
    retire(native.host)
    assert native.host.subject.ticket is None
    assert native.host.subject.recovery_state == "restoring"
    native.clock.now += shared_scan.TRANSITION_SECONDS + .1
    native.host.now = native.clock()
    native.host.subject._tick()
    assert native.host.subject.status["reason_code"] == "ownership-timeout"
    assert native.host.subject.status["recovery_state"] == "terminal"
    native.wire.service()
    native.host.subject._tick()
    assert native.host.subject.retired and native.host.subject.recovery_attempts == 0


def test_owner_change_during_backoff_is_terminal(native):
    native.settle()
    retire(native.host)
    native.manager.detach(native.owner)
    native.manager.attach(object(), lambda records, source: None)
    native.clock.now += 20
    native.host.now = native.clock()
    native.host.subject._tick()
    assert native.host.subject.status["reason_code"] == "owner-changed"
    assert native.host.subject.status["recovery_state"] == "terminal"
    assert native.host.subject.recovery_attempts == 0


def test_node_disappearing_inside_stage_is_recoverable_not_a_plan_refusal(native, monkeypatch):
    original = native.manager.stage_channel_shares
    called = []

    def disappearing(ticket, shares, generation):
        if not called:
            called.append(True)
            native.scout.closed = True
            native.manager.closed(native.scout)
        return original(ticket, shares, generation)

    monkeypatch.setattr(native.manager, "stage_channel_shares", disappearing)
    for _ in range(15):
        native.cycle()
        if native.host.subject.retired:
            break
    assert called and native.host.subject.retired
    assert native.host.subject.status["reason_code"] == "node-expired"
    cleanup(native.host)
    native.clock.now += 10.1
    native.host.now = native.clock()
    native.host.subject._tick()
    native.settle()
    assert native.host.subject.recovery_attempts == 1
    assert native.host.subject.status["node_participant_count"] == 0
    assert_partition(native.host.subject, ALL_WIFI)
    assert TWO not in native.manager.links


@pytest.mark.parametrize("mutation,code", [
    ("unchanged", "plan-rejected"), ("malformed", "invalid-receipt"),
    ("owner", "owner-changed"), ("exception", "invalid-receipt")])
def test_unchanged_or_unsafe_stage_failure_is_not_automatically_retried(native, monkeypatch, mutation, code):
    def refused(ticket, shares, generation):
        if mutation == "malformed":
            monkeypatch.setattr(native.manager, "channel_participants", lambda owner: ("invalid",))
        elif mutation == "exception":
            def unavailable(owner):
                raise OSError("unavailable")
            monkeypatch.setattr(native.manager, "channel_participants", unavailable)
        elif mutation == "owner":
            native.manager.detach(native.owner)
            native.manager.attach(object(), lambda records, source: None)
        return False

    monkeypatch.setattr(native.manager, "stage_channel_shares", refused)
    for _ in range(15):
        native.cycle()
        if native.host.subject.retired:
            break
    assert native.host.subject.retired
    assert native.host.subject.status["reason_code"] == code
    assert native.host.subject.status["recovery_state"] == "terminal"
    assert native.host.subject.recovery_attempts == 0


def test_stock_auto_keeps_settings_and_never_acquires_usb_ownership():
    cfg = {"wifi_channel_priority": "auto", "deep_scan": False, "radio_assignments": {},
           "scout_scan_band": "5", "wifi_bands": "all", "gps_source": "auto"}
    before = deepcopy(cfg)
    subject = shared_scan.Shared(cfg)
    rows = [INTERNAL]
    sources = subject.attach(rows)
    assert len(sources) == 1 and "scan_plan" not in sources[0]
    sources[0]["scan_observer"](sources[0], "completed", .1)
    subject._tick()
    subject._tick()
    assert not subject.members and subject.status["state"] == "active"
    assert subject.status["visit_mode"] == "auto"
    assert subject.guard is None and subject.history is None
    assert subject.recovery_attempts == 0 and cfg == before
    subject.close()
