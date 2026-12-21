"""Exact work ownership requires fresh matching receipts at every handoff."""
from copy import deepcopy
import threading

import pytest

from quartermaster.radio import managed_scan, shared_scan
from quartermaster.system.radio_choices import frequency_band


INTERNAL = {"interface": "wlan0", "phy": "phy0", "external": False,
            "bands": ["2.4"], "freqs": [2412, 2437, 2462], "connected": True, "default_route": True}
FREQUENCIES = [2412, 2437, 2462, 5180, 5200, 5220, 5240, 5260, 5500, 5955, 5975, 6115]


def radio(number, frequencies=FREQUENCIES):
    return {"interface": "wlan" + str(number), "phy": "phy" + str(number), "external": True,
            "radio_id": "wifi:" + ("%032x" % number), "freqs": list(frequencies),
            "bands": sorted({frequency_band(f) for f in frequencies}), "ifindex": number + 3}


class Proxy:
    instances = []

    def __init__(self, iface, **expected):
        self.iface, self.expected, self.state = iface, expected, "new"
        self.recovery_ok, self.calls = True, []
        self.instances.append(self)

    def open(self, *, cancelled):
        assert not cancelled()
        self.calls.append("open")
        self.state = "ready"

    def close(self, **kwargs):
        self.calls.append("close")
        self.state = "restored" if self.recovery_ok else "pending"
        return self.recovery_ok

    def restore(self, **kwargs):
        return self.close(**kwargs)


class Harness:
    features = {managed_scan.FEATURE, managed_scan.SELECTED_FEATURE}

    def __init__(self, adapters, *, cfg=None, **options):
        self.adapters, self.now, self.requests, self.executed = deepcopy(adapters), 100., [], []
        self.halt = threading.Event()
        self.subject = shared_scan.Shared({"wifi_channel_priority": "shared"} if cfg is None else cfg,
            connect=lambda: (self, "ready", ""), proxy=Proxy, clock=lambda: self.now,
            **dict({"held": lambda _: True}, **options))

    def request(self, command, **kwargs):
        self.requests.append(command)
        assert command == "adapters"
        return {"adapters": [dict(a, usb=a.get("external") is True, connected=False,
            default_route=False) for a in self.adapters]}

    def close(self):
        pass

    def sources(self):
        return self.subject.attach(deepcopy(self.adapters))

    def cycle(self, *, internal=True, accept=True):
        sources = self.sources()
        prepared = []
        for source in sources:
            try:
                result = source["scan_plan"].prepare(source, self.halt) if "scan_plan" in source else source
            except shared_scan._Transition:
                continue
            prepared.append(result)
            if result.get("scan_policy") == "selected-bands":
                self.executed.append((self.subject.generation, source["radio_id"], tuple(result["scan_freqs"])))
                if accept:
                    source["scan_observer"](result, "completed", len(result["scan_freqs"]) * .1)
            elif source.get("external") is False and internal and "scan_observer" in source:
                source["scan_observer"](result, "completed", .3)
        return prepared

    def settle(self, *, internal=True):
        for _ in range(30):
            self.cycle(internal=internal)
            # Production cleanup runs asynchronously. Let the deterministic
            # successful fake finish before advancing the next handoff tick.
            for member, _ in tuple(self.subject.retiring.values()):
                if member.plan.cleanup and member.plan.proxy.recovery_ok:
                    member.plan.cleanup.join(1)
            self.subject._tick()
            if self.subject.status["state"] == "active":
                return
        raise AssertionError(self.subject.status)

    def finish(self):
        self.subject.close()
        for member in tuple(self.subject.members.values()) + tuple(m for m, _ in self.subject.retiring.values()):
            worker = member.plan.cleanup
            if worker:
                worker.join(2)
                assert not worker.is_alive()


@pytest.fixture
def make():
    items = []
    def create(adapters, **options):
        item = Harness(adapters, **options)
        items.append(item)
        return item
    yield create
    for item in items:
        item.finish()


def owned(subject):
    return {name: set(member.current) for name, member in subject.members.items()}


def assert_partition(subject, expected):
    shares = list(owned(subject).values()) + [set(v) for v in subject.node_targets.values()]
    shares += [set(fp[5]) for fp in subject.fixed]
    assert set().union(*shares) == set(expected)
    assert sum(map(len, shares)) == len(set(expected))
    assert subject.status["state"] == "active"
    for member in subject.members.values():
        assert set(member.current) <= set(member.fingerprint[5])


@pytest.mark.parametrize("adapters", [[radio(1)], [radio(1), radio(2)],
    [radio(1, FREQUENCIES[:9]), radio(2)]])
def test_exact_partition_single_identical_and_mixed_capabilities(make, adapters):
    test = make(adapters)
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert all(a.get("scan_policy") != "shared-idle" or a["scan_freqs"] == () for a in test.cycle())


def test_internal_internet_radio_only_credited_after_ordinary_completion(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle(internal=False)
    assert test.subject.fixed == ()
    assert any(2412 in m.current for m in test.subject.members.values())
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert test.subject.status["fixed_participant_count"] == 1
    assert all(2412 not in m.current for m in test.subject.members.values())
    assert not any(p.iface == "wlan0" for p in Proxy.instances)
    assert test.adapters[0] == INTERNAL


def test_hotplug_expands_before_reducing_old_work_and_preserves_all_channels(make):
    test = make([radio(1)])
    test.settle()
    old = set(next(iter(test.subject.members.values())).current)
    test.adapters.append(radio(2))
    test.cycle(accept=False)
    first = test.subject.members[radio(1)["radio_id"]]
    assert set(first.current) == old
    assert test.subject.status["state"] == "pending"
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert all(m.current for m in test.subject.members.values())


@pytest.mark.parametrize("outcome", ["error", "aborted", "deadline", "polled", "unverified", "cancelled"])
def test_unsuccessful_current_request_revokes_previous_receipt(make, outcome):
    test = make([radio(1), radio(2)])
    test.settle()
    source = test.sources()[0]
    prepared = source["scan_plan"].prepare(source, test.halt)
    member = test.subject.members[source["radio_id"]]
    assert member.receipt
    source["scan_observer"](prepared, outcome, .1)
    assert member.receipt is None and not test.subject.retired
    assert member.identity not in test.subject.members
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert test.subject.status["quarantined_participant_count"] == 1


def test_stale_and_wrong_revision_callbacks_cannot_create_proof(make):
    test = make([radio(1)])
    source = test.sources()[0]
    prepared = source["scan_plan"].prepare(source, test.halt)
    member = next(iter(test.subject.members.values()))
    source["scan_observer"](dict(prepared, shared_revision=99), "completed", 1.)
    assert member.receipt is None
    test.adapters.append(radio(2))
    test.sources()
    source["scan_observer"](prepared, "completed", 1.)
    assert member.receipt is None
    source["scan_observer"](prepared, "error", 1.)
    assert not test.subject.retired


def test_existing_callback_accepts_new_pinned_request_without_inventory_rebind(make):
    test = make([radio(1)])
    source = test.sources()[0]
    test.subject._restart_locked()
    prepared = source["scan_plan"].prepare(source, test.halt)
    source["scan_observer"](prepared, "completed", 1.)
    member = next(iter(test.subject.members.values()))
    assert member.receipt[0] == test.subject.generation


def test_empty_assignment_is_idle_never_an_unrestricted_scan(make):
    test = make([radio(1, [2412]), radio(2, [2412])])
    test.settle()
    assert_partition(test.subject, [2412])
    idle = [a for a in test.cycle() if a.get("scan_policy") == "shared-idle"]
    assert len(idle) == 1 and idle[0]["scan_freqs"] == () and idle[0]["scan_bands"] == []


@pytest.mark.parametrize("mutation", ["unplug", "regulatory", "identity"])
def test_loss_or_changed_identity_replans_without_silently_losing_six_ghz(make, mutation):
    test = make([radio(1, FREQUENCIES[:9]), radio(2)])
    test.settle()
    if mutation == "unplug":
        test.adapters.pop()
    elif mutation == "regulatory":
        test.adapters[-1] = radio(2, FREQUENCIES[:9])
    else:
        test.adapters[-1]["ifindex"] = 500
    test.settle()
    assert not test.subject.retired
    if mutation == "unplug":
        assert 5955 in test.subject.required
        assert test.subject.uncovered == tuple(FREQUENCIES[9:])
    else:
        assert_partition(test.subject, FREQUENCIES[:9] if mutation == "regulatory" else FREQUENCIES)


def test_pending_restore_blocks_ordinary_scans_and_status_claim(make):
    test = make([radio(1)])
    test.settle()
    source = test.sources()[0]
    member = next(iter(test.subject.members.values()))
    member.plan.proxy.recovery_ok = False
    member.plan.failed(source, OSError("request failed"))
    worker = member.plan.cleanup
    if worker:
        worker.join(2)
    with pytest.raises(shared_scan._Transition, match="restoration"):
        member.plan.prepare(source, test.halt)
    assert not test.subject.status["ordinary_restored"]
    member.plan.proxy.recovery_ok = True
    test.now += 10
    test.subject._tick()
    worker = member.plan.cleanup
    if worker:
        worker.join(2)
    test.subject._tick()
    test.settle()
    assert not test.subject.retired
    assert next(iter(test.subject.members.values())) is not member
    with pytest.raises(shared_scan._Transition, match="restoration"):
        member.plan.prepare(source, test.halt)
    assert_partition(test.subject, FREQUENCIES)


def test_no_guard_ownership_leaves_ordinary_scans_then_bounded_pause(make):
    test = make([radio(1)], held=lambda _: False)
    assert test.cycle()[0].get("scan_freqs") is None
    assert not test.requests
    test.now += shared_scan.TRANSITION_SECONDS
    test.cycle()
    assert not test.subject.retired and test.subject.status["quarantined_participant_count"] == 1


def test_stop_fences_late_receipts_and_cannot_reacquire(make):
    test = make([radio(1)])
    source = test.sources()[0]
    prepared = source["scan_plan"].prepare(source, test.halt)
    test.subject.close()
    source["scan_observer"](prepared, "completed", .5)
    assert next(iter(test.subject.members.values())).receipt is None
    with pytest.raises(shared_scan._Transition, match="stopping"):
        source["scan_plan"].prepare(source, test.halt)


def test_old_internal_callback_cannot_credit_reappeared_device(make):
    test = make([INTERNAL, radio(1)])
    old = test.sources()[0]
    test.adapters = [radio(1)]
    test.sources()
    test.adapters.insert(0, deepcopy(INTERNAL))
    test.sources()
    old["scan_observer"](old, "completed", .5)
    assert not test.subject.internal_receipts


def test_incompatible_never_acquire_or_decorate():
    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected side effect")
    for cfg in ({"wifi_channel_priority": mode, key: True}
                for mode in ("auto", "popular", "coordinated", "shared")
                for key in ("deep_scan", "direct_scan", "radio_tuning")):
        plan = shared_scan.Shared(cfg, connect=forbidden, guard_factory=forbidden)
        radios = [INTERNAL, radio(1)]
        assert plan.attach(radios) is radios
        plan.reserve(radios)
        plan.close()


def test_input_snapshots_are_bounded_and_copied(make):
    test = make([radio(1)])
    bad = radio(2)
    bad["bands"] = [["5"]]
    test.adapters.append(bad)
    test.settle()
    assert len(test.subject.members) == 1
    assert test.subject.status["independent_participant_count"] == 1
    snapshot = test.subject.status
    snapshot["assignments"].clear()
    assert test.subject.status["assignments"]
    test.subject.attach([radio(i) for i in range(1, 34)])
    assert test.subject.retired


class Nodes:
    """Deterministic native-node contract, including separately delayed receipts."""
    def __init__(self):
        self.clock = lambda: 100.
        self.expanded_ack = self.committed_ack = True
        self.valid_lease, self.released, self.commits = True, False, []
        self.phase, self.generation, self.targets = "", None, {}
        self.ticket = object()
        self.rows = {"node-1": dict(participant_id="node-1", recording_generation=1,
            legal_frequencies=tuple(FREQUENCIES[3:9]), frequencies=tuple(FREQUENCIES[3:9]),
            plan_version=1, acknowledged=True, operational_claim=True, status_at=100.,
            max_age_seconds=10., share_generation=None, share_phase="", reported_state="run", status_valid=True)}

    def channel_participants(self, owner):
        return tuple(dict(r) for r in self.rows.values())

    def channel_independent_count(self, owner):
        return 0

    def begin_channel_shares(self, owner):
        return self.ticket

    def renew_channel_shares(self, ticket):
        return ticket is self.ticket and self.valid_lease

    def stage_channel_shares(self, ticket, shares, generation):
        self.targets, self.generation, self.phase = dict(shares), generation, "expanded"
        for name, target in shares.items():
            row = self.rows[name]
            row.update(frequencies=tuple(sorted(set(row["frequencies"]) | set(target))),
                share_generation=generation, share_phase="expanded", status_at=self.clock(),
                acknowledged=self.expanded_ack, operational_claim=self.expanded_ack)
        return True

    def commit_channel_shares(self, ticket, generation, replacement_frequencies=()):
        final = set(f for fs in self.targets.values() for f in fs)
        removed = {f for row in self.rows.values() for f in row["frequencies"]} - final
        assert removed <= set(replacement_frequencies)
        assert all(r["acknowledged"] and r["operational_claim"] for r in self.rows.values())
        self.commits.append(tuple(replacement_frequencies))
        self.phase = "committed"
        for name, target in self.targets.items():
            self.rows[name].update(frequencies=target, share_phase="committed",
                status_at=self.clock(), acknowledged=self.committed_ack, operational_claim=self.committed_ack)
        return True

    def release_channel_shares(self, ticket):
        self.released = True


def test_usb_node_and_internal_channels_are_a_complete_partition(make):
    nodes = Nodes()
    test = make([INTERNAL, radio(1), radio(2)], nodes=nodes, owner=object())
    nodes.clock = lambda: test.now
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert nodes.commits
    assert nodes.targets["node-1"]
    assert set(nodes.targets["node-1"]) < set(FREQUENCIES[3:9])
    assert test.subject.status["participant_count"] == 3
    assert test.subject.status["fixed_participant_count"] == 1


def test_node_expansion_requires_fresh_exact_ack_before_any_usb_reduction(make):
    nodes = Nodes()
    nodes.expanded_ack = False
    test = make([radio(1), radio(2)], nodes=nodes, owner=object())
    for _ in range(8):
        test.cycle()
    assert not nodes.commits
    assert test.subject.phase == "expanding"
    assert all(set(m.current) == set(FREQUENCIES) for m in test.subject.members.values())
    for row in nodes.rows.values():
        row.update(acknowledged=True, operational_claim=True)
    test.settle()
    assert_partition(test.subject, FREQUENCIES)


def test_usb_expansion_requires_completed_receipts_before_node_reduction(make):
    nodes = Nodes()
    test = make([radio(1)], nodes=nodes, owner=object())
    test.cycle(accept=False)
    assert not nodes.commits and not nodes.targets
    test.settle()
    assert nodes.commits and nodes.targets


def test_pending_node_commit_has_only_short_precommit_ownership_grace(make):
    nodes = Nodes()
    nodes.committed_ack = False
    test = make([radio(1), radio(2)], nodes=nodes, owner=object())
    for _ in range(8):
        test.cycle()
    assert test.subject.phase == "settling" and not test.subject.retired
    test.now += 10.01
    test.subject._tick()
    assert test.subject.retired and nodes.released


@pytest.mark.parametrize("failure", ["idle", "refused", "lease", "missing", "generation"])
def test_node_failures_refresh_epoch_without_claiming_stale_coverage(make, failure):
    nodes = Nodes()
    test = make([radio(1), radio(2)], nodes=nodes, owner=object())
    test.settle()
    if failure == "idle":
        nodes.rows["node-1"].update(reported_state="idle", operational_claim=False)
    elif failure == "refused":
        nodes.rows["node-1"].update(plan_refused=True, operational_claim=False)
    elif failure == "lease":
        nodes.valid_lease = False
    elif failure == "missing":
        nodes.rows.clear()
    else:
        nodes.rows["node-1"]["recording_generation"] += 1
    test.subject._tick()
    if failure == "generation":
        assert test.subject.retired and nodes.released
    else:
        assert not test.subject.retired
        assert test.subject.status["state"] != "active"
        if failure == "lease":
            for _ in range(12):
                test.cycle()
            assert test.subject.retired and nodes.released
        else:
            test.settle()
            assert_partition(test.subject, FREQUENCIES)


def test_stopped_node_ticket_is_released_without_late_restage(make):
    nodes = Nodes()
    test = make([radio(1)], nodes=nodes, owner=object())
    test.settle()
    count = len(nodes.commits)
    test.subject.close()
    test.subject._tick()
    assert nodes.released and len(nodes.commits) == count


@pytest.mark.parametrize("refusal", ["idle", "refused", "malformed"])
def test_explicit_node_refusal_during_commit_does_not_consume_grace(make, refusal):
    nodes = Nodes()
    nodes.committed_ack = False
    test = make([radio(1), radio(2)], nodes=nodes, owner=object())
    for _ in range(8):
        test.cycle()
    assert test.subject.phase == "settling"
    test.now += 1
    row = nodes.rows["node-1"]
    if refusal == "idle":
        row.update(status_at=test.now, reported_state="idle", status_valid=True)
    elif refusal == "refused":
        row["plan_refused"] = True
    else:
        row.update(status_at=test.now, status_valid=False)
    test.subject._tick()
    assert test.subject.retired and nodes.released


def test_internal_freshness_expires_at_exact_boundary_and_usb_regains_work(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle()
    test.now += shared_scan.FRESH_SECONDS
    test.settle(internal=False)
    assert test.subject.fixed == ()
    assert_partition(test.subject, FREQUENCIES)


def test_stop_during_helper_discovery_prevents_late_lease_acquisition(make):
    test = make([radio(1)])
    entered, release, finished = threading.Event(), threading.Event(), []
    def connect():
        entered.set()
        assert release.wait(2)
        return test, "ready", ""
    test.subject.connect = connect
    source = test.sources()[0]
    def prepare():
        try:
            source["scan_plan"].prepare(source, test.halt)
        except managed_scan.Pending:
            finished.append(True)
        except Exception as exc:
            finished.append(type(exc).__name__)
    worker = threading.Thread(target=prepare)
    worker.start()
    assert entered.wait(1)
    test.subject.close()
    release.set()
    worker.join(2)
    assert not worker.is_alive()
    assert finished == [True] or finished == ["ScanUnavailable"]
    assert source["scan_plan"].proxy is None


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), -1., 10**1000, True])
def test_invalid_duration_never_qualifies_a_handoff(make, duration):
    test = make([radio(1)])
    source = test.sources()[0]
    result = source["scan_plan"].prepare(source, test.halt)
    source["scan_observer"](result, "completed", duration)
    assert test.subject.retired


def test_missing_node_methods_fail_conservatively_instead_of_throwing(make):
    nodes = Nodes()
    test = make([radio(1)], nodes=nodes, owner=object())
    nodes.stage_channel_shares = lambda *a: (_ for _ in ()).throw(RuntimeError("unavailable"))
    for _ in range(4):
        test.cycle()
    assert test.subject.retired


def test_node_independent_count_is_bounded_and_does_not_change_assignments(make):
    nodes = Nodes()
    nodes.channel_independent_count = lambda _: 3
    test = make([radio(1)], nodes=nodes, owner=object())
    test.settle()
    assert test.subject.status["independent_participant_count"] == 3
    assert_partition(test.subject, FREQUENCIES)


def test_rebalance_node_expansion_cannot_outlive_previous_ownership_receipt(make):
    nodes = Nodes()
    test = make([radio(1), radio(2)], nodes=nodes, owner=object())
    nodes.clock = lambda: test.now
    test.settle()
    nodes.expanded_ack = False
    test.adapters.append(radio(3))
    for _ in range(8):
        test.cycle()
    assert test.subject.phase == "expanding" and not test.subject.retired
    test.now += 10.01
    test.subject._tick()
    assert test.subject.retired and nodes.released


def test_internal_without_qualifying_receipt_is_reported_independent(make):
    test = make([INTERNAL, radio(1)])
    test.settle(internal=False)
    assert test.subject.status["independent_participant_count"] == 1


def test_unknown_node_independence_does_not_claim_zero_independent_radios(make):
    nodes = Nodes()
    nodes.channel_independent_count = lambda _: None
    test = make([radio(1)], nodes=nodes, owner=object())
    test.settle()
    assert test.subject.status["independent_participant_count"] > 0
    assert not test.subject.status["independent_count_known"]


def test_attach_waiting_on_operations_cannot_create_members_after_close(make):
    test = make([radio(1)])
    entered = threading.Event()
    lock = threading.RLock()
    class Operations:
        def __enter__(self):
            if threading.current_thread().name == "late-attach":
                entered.set()
            lock.acquire()
        def __exit__(self, *args):
            lock.release()
    test.subject.operations = Operations()
    result = []
    with test.subject.operations:
        worker = threading.Thread(target=lambda: result.extend(test.sources()), name="late-attach")
        worker.start()
        assert entered.wait(1)
        test.subject.close()
    worker.join(2)
    assert not worker.is_alive()
    assert not test.subject.members
    assert "scan_plan" not in result[0]


def test_overlapping_internal_radios_are_not_both_claimed_disjoint(make):
    second = dict(INTERNAL, interface="wlan3", phy="phy3")
    test = make([INTERNAL, second, radio(1)])
    test.settle()
    assert test.subject.status["fixed_participant_count"] == 1
    assert test.subject.status["independent_participant_count"] == 1
    assert_partition(test.subject, FREQUENCIES)
