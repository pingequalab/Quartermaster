"""Each visit mode schedules only its fenced, capability-constrained owned share."""

from copy import deepcopy
from types import SimpleNamespace
import threading

import pytest

from quartermaster.radio import channel_priority, shared_scan, wifi
from tests.test_shared_scan import Harness, INTERNAL, Nodes, assert_partition, radio
from tests.test_shared_node_integration import ALL_WIFI, Integration, adapter


MODES = ("auto", "popular", "coordinated", "shared")


class History:
    def __init__(self):
        self.profile = channel_priority.Profile(tuple((freq, index + 1) for index, freq in enumerate(ALL_WIFI)),
                                                1000., 1000.)
        self.starts = self.closes = 0

    def start(self):
        self.starts += 1

    def snapshot(self):
        return self.profile

    def close(self):
        self.closes += 1


@pytest.fixture
def make(tmp_path):
    items = []

    def create(mode="auto", radios=None, *, history=True, **options):
        book = History()
        test = Harness([adapter(1), adapter(2)] if radios is None else radios,
            cfg={"wifi_channel_priority": mode}, logs=tmp_path if history else None,
            history_factory=lambda *args, **kwargs: book, wall_clock=lambda: 1000., **options)
        test.book = book
        items.append(test)
        return test

    yield create
    for test in items:
        test.finish()


def prepared(test, identity=None):
    source = next(row for row in test.sources() if row.get("external") is True and
                  (identity is None or row.get("radio_id") == identity))
    return source, source["scan_plan"].prepare(source, test.halt)


def complete(test, source, request, *, duration=1., outcome="completed"):
    source["scan_observer"](request, outcome, duration)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("radios", [
    [radio(1, [2412, 2437, 2462])],
    [radio(1, [2412, 2437, 2462, 5180, 5200]), adapter(2)],
    [radio(1, [2412, 2437, 2462]), radio(2, [5180, 5200]), radio(3, [5955, 5975])],
    [dict(adapter(1), scan_selection=["5", "6"]), dict(adapter(2), scan_selection=["2.4"])],
])
def test_all_modes_partition_heterogeneous_saved_and_hardware_capabilities(make, mode, radios):
    original = deepcopy(radios)
    test = make(mode, radios)
    test.settle()
    expected = {freq for row in radios for freq in row["freqs"] if
                shared_scan.frequency_band(freq) in row.get("scan_selection", row["bands"])}
    assert_partition(test.subject, expected)
    for _ in range(5):
        for row in test.cycle():
            if row.get("scan_policy") != "selected-bands":
                continue
            member = test.subject.members[row["radio_id"]]
            assert set(row["scan_freqs"]) <= set(member.current) <= set(member.fingerprint[5])
            assert set(row["scan_bands"]) <= set(member.fingerprint[4])
    assert test.adapters == original
    assert test.subject.status["policy"] == "shared"
    assert test.subject.status["visit_mode"] == ("auto" if mode == "shared" else mode)


@pytest.mark.parametrize("mode", MODES)
def test_last_six_ghz_radio_loss_remains_visible_in_every_mode(make, mode):
    test = make(mode, [radio(1, [2412, 5180]), radio(2, [5955, 5975])])
    test.settle()
    test.adapters.pop()
    test.settle()
    assert test.subject.uncovered == (5955, 5975)
    assert set(test.subject.members[radio(1)["radio_id"]].current) == {2412, 5180}
    assert test.subject.status["uncovered_channels"] == 2


@pytest.mark.parametrize("mode", ("auto", "shared", None, "unknown"))
def test_auto_and_alias_never_schedule_a_subset_or_read_usb_only_history(make, mode):
    test = make(mode)
    test.settle()
    for _ in range(4):
        for row in test.cycle():
            if row.get("scan_policy") == "selected-bands":
                assert row["shared_request_kind"] == "full"
                assert tuple(row["scan_freqs"]) == tuple(row["shared_assigned_freqs"])
    assert test.book.starts == 0 and test.subject.history is None
    assert test.subject.status["priority_usb_participant_count"] == 0
    assert test.subject.status["full_usb_participant_count"] == 2


@pytest.mark.parametrize("mode", ("popular", "coordinated"))
def test_no_history_keeps_full_assigned_sweeps_without_releasing_the_lease(make, mode):
    test = make(mode)
    test.book.profile = None
    test.settle()
    leases = {key: member.plan.proxy for key, member in test.subject.members.items()}
    for _ in range(4):
        for row in test.cycle():
            if row.get("scan_policy") == "selected-bands":
                assert row["shared_request_kind"] == "full"
                assert set(row["scan_freqs"]) == set(row["shared_assigned_freqs"])
    assert test.book.starts == 1
    assert all(member.plan.proxy is leases[key] and leases[key].calls == ["open"]
               for key, member in test.subject.members.items())


def test_popular_visits_do_not_renew_full_share_coverage_or_change_full_cost(make):
    test = make("popular")
    test.settle()
    source, request = prepared(test)
    member = test.subject.members[source["radio_id"]]
    receipt, cost, last_full = member.receipt, member.cost_ms, member.schedule.last_full
    assert request["shared_request_kind"] == "priority"
    assert set(request["scan_freqs"]) < set(member.current)
    test.now += 1
    complete(test, source, request, duration=.01)
    assert member.receipt == receipt and member.cost_ms == cost
    assert member.schedule.last_full == last_full
    assert member.last_success == test.now and member.schedule.priority_sweeps == 1
    assert test.subject.status["priority_usb_participant_count"] == 2
    assert test.subject.status["full_usb_participant_count"] == 0


def test_popular_cadence_has_two_priority_visits_then_a_complete_assigned_sweep(make):
    test = make("popular")
    test.settle()
    kinds = []
    for _ in range(3):
        source, request = prepared(test)
        kinds.append(request["shared_request_kind"])
        test.now += 1
        complete(test, source, request)
    assert kinds == ["priority", "priority", "full"]
    member = test.subject.members[source["radio_id"]]
    assert tuple(request["scan_freqs"]) == member.current
    assert member.receipt[3] == test.now


def test_full_share_deadline_preempts_remaining_priority_visits(make):
    test = make("popular")
    test.settle()
    source, request = prepared(test)
    complete(test, source, request)
    test.now += channel_priority.FULL_SECONDS
    source, request = prepared(test)
    assert request["shared_request_kind"] == "full"
    assert set(request["scan_freqs"]) == set(request["shared_assigned_freqs"])


def test_full_receipt_expires_even_when_subset_requests_continue_succeeding(make):
    test = make("popular")
    test.settle()
    source, request = prepared(test)
    member = test.subject.members[source["radio_id"]]
    test.now += shared_scan.FRESH_SECONDS
    complete(test, source, request)
    assert member.last_success == test.now
    assert not test.subject._fresh(member)
    test.subject._tick()
    assert member.identity not in test.subject.members


def test_failed_full_request_never_claims_a_fresh_complete_share(make):
    test = make("popular")
    test.settle()
    test.now += channel_priority.FULL_SECONDS
    source, request = prepared(test)
    member = test.subject.members[source["radio_id"]]
    assert request["shared_request_kind"] == "full"
    complete(test, source, request, outcome="aborted")
    assert member.receipt is None and member.identity not in test.subject.members


def test_full_plus_popular_chooses_one_stable_owned_usb_share(make):
    test = make("coordinated", [adapter(1), adapter(2), adapter(3)])
    test.settle()
    assert test.subject.status["priority_usb_participant_count"] == 1
    assert test.subject.status["full_usb_participant_count"] == 2
    chosen = test.subject.priority_identity
    test.adapters.reverse()
    for _ in range(4):
        requests = test.cycle()
        assert test.subject.priority_identity == chosen
        for row in requests:
            if row.get("shared_request_kind") == "priority":
                assert row["radio_id"] == chosen
    test.adapters = [row for row in test.adapters if row["radio_id"] != chosen]
    test.settle()
    assert test.subject.status["priority_usb_participant_count"] == 1
    assert test.subject.priority_identity != chosen
    assert_partition(test.subject, ALL_WIFI)


def test_full_plus_popular_with_one_usb_keeps_full_own_share(make):
    test = make("coordinated", [adapter(1)])
    test.settle()
    assert test.subject.status["priority_usb_participant_count"] == 0
    for _ in range(4):
        source, request = prepared(test)
        assert request["shared_request_kind"] == "full"
        complete(test, source, request)


@pytest.mark.parametrize("field,value", [
    ("shared_request", True), ("shared_request", 99999), ("shared_generation", 99999),
    ("shared_generation", True), ("shared_revision", True),
    ("shared_revision", 99999), ("shared_request_kind", "full"),
    ("scan_freqs", [7125]), ("shared_assigned_freqs", [2412]), ("scan_result_bands", ("5",)),
])
def test_forged_or_mismatched_subset_completion_cannot_advance_receipts(make, field, value):
    test = make("popular")
    test.settle()
    source, request = prepared(test)
    member = test.subject.members[source["radio_id"]]
    before = member.receipt, member.schedule.priority_sweeps, member.pending_request
    bad = dict(request, **{field: value})
    complete(test, source, bad)
    assert (member.receipt, member.schedule.priority_sweeps, member.pending_request) == before
    complete(test, source, request)
    assert member.schedule.priority_sweeps == before[1] + 1


def test_same_shape_late_and_duplicate_requests_are_fenced_by_single_use_token(make):
    test = make("auto")
    test.settle()
    source, old = prepared(test)
    _, current = prepared(test)
    member = test.subject.members[source["radio_id"]]
    assert old["scan_freqs"] == current["scan_freqs"]
    assert old["shared_request"] != current["shared_request"]
    before = member.receipt
    test.now += 1
    complete(test, source, old)
    assert member.receipt == before
    complete(test, source, current)
    confirmed = member.receipt
    test.now += 1
    complete(test, source, current)
    assert member.receipt == confirmed


def test_new_generation_requires_full_requests_even_with_same_share_and_recent_full(make):
    test = make("popular")
    test.settle()
    source, old = prepared(test)
    member = test.subject.members[source["radio_id"]]
    before = member.current
    with test.subject.lock:
        test.subject._restart_locked()
    _, current = prepared(test, member.identity)
    assert member.current == before
    assert current["shared_request_kind"] == "full"
    complete(test, source, old)
    assert member.receipt is None
    complete(test, source, current)
    assert member.receipt[0] == test.subject.generation


def test_expired_history_returns_to_full_share_without_an_unrestricted_fallback(make):
    test = make("popular")
    test.settle()
    leases = {key: member.plan.proxy for key, member in test.subject.members.items()}
    test.book.profile = channel_priority.Profile(((5180, 1),), 0., -channel_priority.HISTORY_AGE)
    test.settle()
    source, request = prepared(test)
    assert request["shared_request_kind"] == "full"
    assert set(request["scan_freqs"]) == set(request["shared_assigned_freqs"])
    assert all(member.plan.proxy is leases[key] and leases[key].calls == ["open"]
               for key, member in test.subject.members.items())


def test_outstanding_priority_request_cannot_qualify_a_narrowed_capability(make):
    test = make("popular")
    test.settle()
    source, old = prepared(test)
    previous = test.subject.members[source["radio_id"]]
    test.adapters[0] = radio(1, [2412, 2437, 2462])
    test.sources()
    complete(test, source, old)
    assert previous.identity not in test.subject.members or test.subject.members[previous.identity] is not previous
    test.settle()
    source, new = prepared(test, previous.identity)
    assert set(new["scan_freqs"]) <= {2412, 2437, 2462}
    assert set(new["shared_assigned_freqs"]) <= {2412, 2437, 2462}
    assert_partition(test.subject, ALL_WIFI)


FRESH_CACHE = "\n".join(
    "BSS 02:00:00:00:00:%02x(on wlan1)\n\tfreq: %d\n\tsignal: -40.00 dBm\n"
    "\tSSID: sample-%d\n\tlast seen: %d ms ago" % (index, freq, index, age)
    for index, freq, age in ((1, 2412, 50), (2, 5180, 60), (3, 5955, 70), (4, 5260, 60000)))


def cache_scanner(test, source, requests, *, callback=None):
    scanner = wifi.AdapterScanner(source, clock=lambda: test.now,
        requester=SimpleNamespace(close=lambda: None), health_reader=lambda *args: {},
        runner=lambda *args, **kwargs: pytest.fail("An owned scan cannot use an ordinary fallback"))

    def read(command, **options):
        assert command == "scan"
        requests.append(dict(scanner.scan_adapter))
        assert options["freqs"] == list(requests[-1]["scan_freqs"])
        if callback is not None:
            callback(scanner)
        return {"text": FRESH_CACHE}

    source["scan_plan"].proxy.request = read
    source["scan_plan"].proxy.features = {"scan_freqs"}
    return scanner


@pytest.mark.parametrize("mode", ("auto", "popular"))
@pytest.mark.parametrize("scope", ("all", "5+6", "dual"))
def test_cached_results_use_saved_supported_bands_without_qualifying_unrequested_coverage(make, mode, scope):
    first = radio(1)
    if scope == "5+6":
        first["scan_selection"] = ["5", "6"]
    elif scope == "dual":
        first = radio(1, [2412, 5180, 5260])
    test = make(mode, [INTERNAL, first, radio(2, [5955, 5975, 6115])])
    test.book.profile = channel_priority.Profile(((5180, 9),), 1000., 1000.)
    test.settle()
    source = next(row for row in test.sources() if row.get("external"))
    member = test.subject.members[source["radio_id"]]
    before = member.receipt
    requests = []
    scanner = cache_scanner(test, source, requests)
    try:
        test.now += 1
        observed = scanner.scan()
        request = requests[-1]
        assert request["shared_request_kind"] == ("priority" if mode == "popular" else "full")
        assert set(request["scan_freqs"]) <= set(member.current)
        assert not {2412, 5955}.intersection(request["scan_freqs"])
        assert request["scan_bands"] == ["5"]  # Internal and other USB own the other bands.
        expected = {"5", "6"} if scope == "5+6" else {"2.4", "5"} if scope == "dual" else {"2.4", "5", "6"}
        assert set(request["scan_result_bands"]) == expected
        assert isinstance(request["scan_result_bands"], tuple)
        assert {item["band"] for item in observed} == expected
        assert all(item["ssid"] != "sample-4" and item["lag"] <= .07 for item in observed)
        if mode == "popular":
            assert request["scan_freqs"] == [5180] and request["scan_bands"] == ["5"]
            assert member.receipt == before and member.schedule.priority_sweeps == 1
        else:
            assert member.receipt[2] == member.current and member.receipt[3] == test.now
        assert not {2412, 5955}.intersection(member.receipt[2])
    finally:
        scanner.close()


@pytest.mark.parametrize("change", ("saved-bands", "capability"))
def test_result_allowance_and_callback_remain_pinned_through_a_scope_handoff(make, change):
    test = make("popular", [INTERNAL, radio(1)])
    test.book.profile = channel_priority.Profile(((5180, 9),), 1000., 1000.)
    test.settle()
    source = next(row for row in test.sources() if row.get("external"))
    old = test.subject.members[source["radio_id"]]
    requests = []

    def change_scope(scanner):
        test.adapters[1] = (dict(radio(1), scan_selection=["5", "6"]) if change == "saved-bands"
                            else radio(1, [5180, 5260, 5955, 6115]))
        scanner.adapter = next(row for row in test.sources() if row.get("external"))

    scanner = cache_scanner(test, source, requests, callback=change_scope)
    try:
        assert {item["band"] for item in scanner.scan()} == {"2.4", "5", "6"}
        assert requests[-1]["scan_result_bands"] == ("2.4", "5", "6")
        assert test.subject.members.get(old.identity) is not old
        test.settle()
        current_source = next(row for row in test.sources() if row.get("external"))
        current = test.subject.members[old.identity]
        before = current.receipt
        source["scan_observer"](requests[-1], "completed", .1)
        assert current.receipt == before
        next_scanner = cache_scanner(test, current_source, requests)
        try:
            assert {item["band"] for item in next_scanner.scan()} == {"5", "6"}
            assert requests[-1]["scan_result_bands"] == ("5", "6")
        finally:
            next_scanner.close()
    finally:
        scanner.close()


def test_ordinary_fallback_cannot_inherit_a_previous_shared_result_allowance(make):
    test = make("popular", [radio(1)])
    test.settle()
    _, request = prepared(test)
    assert "scan_result_bands" in request
    assert "scan_result_bands" not in shared_scan._ordinary(request)


def scanner_for(test, monkeypatch):
    scanner = wifi.AdapterScanner(test.sources()[0], clock=lambda: test.now,
        requester=SimpleNamespace(close=lambda: None), health_reader=lambda *args: {})

    def successful():
        scanner._scan_outcome = "completed"
        return []

    monkeypatch.setattr(scanner, "_scan", successful)
    return scanner


def test_scanner_drops_only_restored_old_shared_plans_across_many_scope_revisions(make, monkeypatch):
    test = make("auto", [radio(1)])
    test.settle()
    scanner = scanner_for(test, monkeypatch)
    old_plans = []
    try:
        for revision in range(24):
            test.adapters[0] = radio(1, [2412, 5180] if revision % 2 else [2412, 5180, 5955])
            test.settle()
            scanner.adapter = test.sources()[0]
            assert scanner.scan() == []
            assert scanner._plans == [scanner.adapter["scan_plan"]]
            old_plans.append(scanner.adapter["scan_plan"])
        assert len({id(plan) for plan in old_plans}) == 24
        assert all(plan.closed and plan.proxy.state == "restored" for plan in old_plans[:-1])
        assert len(test.subject.members) == 1 and not test.subject.retiring
    finally:
        scanner.close()


def test_scanner_retains_current_pending_unsafe_and_other_plan_types():
    released = []

    def plan(name, *, state="restored", closed=True, shared=True, cleaning=False):
        return SimpleNamespace(shared_scan_owner=shared, closed=closed,
            proxy=SimpleNamespace(state=state), cleanup=SimpleNamespace(is_alive=lambda: cleaning),
            release=lambda interface: released.append((name, interface)))

    old = plan("old")
    active = plan("active", closed=False)
    pending = plan("pending", state="pending")
    unsafe = plan("unsafe", state="ready")
    cleaning = plan("cleaning", cleaning=True)
    unrelated = plan("unrelated", shared=False)
    current = plan("current")
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, requester=SimpleNamespace(close=lambda: None))
    scanner._plans = [old, active, pending, unsafe, cleaning, unrelated, current]
    scanner._remember_plan(current)
    assert all(any(held is wanted for held in scanner._plans)
               for wanted in (active, pending, unsafe, cleaning, unrelated, current))
    assert not any(held is old for held in scanner._plans)
    assert len(scanner._plans) == 6
    scanner.close()
    assert released == [(name, "wlan1") for name in
                        ("active", "pending", "unsafe", "cleaning", "unrelated", "current")]


def test_scanner_pins_old_in_flight_callback_and_prunes_after_safe_scope_handoff(make, monkeypatch):
    test = make("popular", [radio(1)])
    test.settle()
    scanner = scanner_for(test, monkeypatch)
    old_source = scanner.adapter
    old_plan = old_source["scan_plan"]
    captured = []

    def handoff_during_scan():
        captured.append(dict(scanner.scan_adapter))
        test.adapters[0] = radio(1, [2412, 5180])
        test.settle()
        scanner.adapter = test.sources()[0]
        scanner._scan_outcome = "completed"
        return ["received before handoff"]

    monkeypatch.setattr(scanner, "_scan", handoff_during_scan)
    try:
        assert scanner.scan() == ["received before handoff"]
        member = test.subject.members[radio(1)["radio_id"]]
        assert member.plan is not old_plan and old_plan.closed
        receipt, failures = member.receipt, dict(test.subject.physical_failures)
        scanner._remember_plan(member.plan)
        assert not any(held is old_plan for held in scanner._plans)
        old_source["scan_observer"](captured[0], "error", 1.)
        assert member.receipt == receipt and test.subject.physical_failures == failures
        assert not test.subject.retired
    finally:
        scanner.close()


@pytest.mark.parametrize("mode", MODES)
def test_history_is_lazy_for_stock_hardware_and_stopped_sessions(make, mode):
    stopped = threading.Event()
    test = make(mode, [INTERNAL], stopping=stopped.is_set)
    test.settle()
    assert test.book.starts == 0 and test.subject.history is None
    stopped.set()
    test.adapters.append(adapter(1))
    test.sources()
    assert test.book.starts == 0 and not test.subject.members


def test_auto_history_starts_only_when_usb_and_native_ownership_coexist(make):
    nodes = Nodes()
    test = make("auto", [INTERNAL], nodes=nodes, owner=object())
    nodes.clock = lambda: test.now
    test.settle()
    assert test.book.starts == 0
    test.adapters.append(adapter(1))
    test.settle()
    assert test.book.starts == 1
    for _ in range(3):
        test.sources()
    assert test.book.starts == 1


def test_invalid_native_six_ghz_capability_is_not_a_shared_participant(make):
    nodes = Nodes()
    nodes.rows["node-1"].update(legal_frequencies=(5955,), frequencies=(5955,))
    test = make("auto", [adapter(1)], nodes=nodes, owner=object())
    test.settle()
    assert test.subject.status["node_participant_count"] == 0
    assert test.subject.status["independent_count_known"] is False
    assert all(freq in test.subject.members[adapter(1)["radio_id"]].current for freq in (5955, 5975, 6115))


def test_popular_subset_visits_do_not_send_native_plan_changes():
    system = Integration()
    try:
        system.host.subject.visit_mode = "popular"
        system.host.subject.history = History()
        system.host.subject.wall_clock = lambda: 1000.
        system.settle()
        manager_version = system.manager.version
        ticket_generation = system.host.subject.ticket.generation
        requests = 0
        for _ in range(3):
            system.host.now = system.clock()
            source, request = prepared(system.host)
            if request["shared_request_kind"] == "priority":
                requests += 1
            complete(system.host, source, request)
            system.wire.service()
        assert requests > 0
        assert system.manager.version == manager_version
        assert system.host.subject.ticket.generation == ticket_generation
    finally:
        system.close()


@pytest.mark.parametrize("mode", ("auto", "popular", "coordinated"))
@pytest.mark.parametrize("ack_delay,persistent", ((4, False), (8, False), (8, True)))
def test_delayed_native_ack_and_slow_usb_scans_requalify_after_internal_flaps(
        mode, ack_delay, persistent, monkeypatch):
    system = Integration()
    try:
        host, subject = system.host, system.host.subject
        subject.visit_mode = mode
        subject.history = History()
        subject.wall_clock = lambda: 1000.
        system.settle()
        beginning = system.clock()
        delayed, in_flight, timeline, expired_ages, fault_starts, plan_commands = {}, {}, [], [], [], 0
        retire = subject._retire_locked
        close_share = shared_scan._Share.close

        def immediate_fake_cleanup(plan):
            close_share(plan)
            if plan.cleanup is not None and plan.proxy.recovery_ok:
                plan.cleanup.join(2)
                assert not plan.cleanup.is_alive()

        # The fake helper restores immediately. Join only that fake cleanup
        # so operating-system thread timing does not change the virtual trace.
        monkeypatch.setattr(shared_scan._Share, "close", immediate_fake_cleanup)

        def observed_retire(reason):
            was_retired, phase = subject.retired, subject.phase
            retire(reason)
            if subject.retired and not was_retired:
                prior = tuple(subject.node_prior.values()) + tuple(subject.node_transition.values())
                fault_starts.append((round(host.now - beginning, 2), phase, reason, subject.recovery_attempts,
                    max((host.now - row["status_at"] for row in prior), default=None)))

        monkeypatch.setattr(subject, "_retire_locked", observed_retire)
        initial_generation = subject.generation
        # A deterministic pacing model replaces the instant helper/ACK loop:
        # USB full sweeps take 8/12s, preferred subsets 3s, native status 2s,
        # native control acknowledgements 4s, optionally delayed 8s during the
        # first 48s or continuously. Internal evidence briefly becomes
        # unverified twice, despite a constant physical inventory.
        for elapsed in range(501 if persistent else 181):
            system.clock.now = beginning + elapsed
            host.now = system.clock()
            for link in tuple(system.manager.links.values()):
                waiting = delayed.setdefault(link, [])
                while link._outbox:
                    command = link._outbox.popleft()
                    plan_commands += command.startswith(b"#PLAN,")
                    waiting.append((elapsed + (ack_delay if persistent or elapsed < 48 else 4), command))
                ready = [item for item in waiting if item[0] <= elapsed]
                delayed[link] = [item for item in waiting if item[0] > elapsed]
                link._outbox.extend(command for _, command in ready)
            system.wire.service(status=elapsed % 2 == 0)
            for identity, (source, request, finish, duration) in tuple(in_flight.items()):
                if elapsed >= finish:
                    complete(host, source, request, duration=duration)
                    del in_flight[identity]
            for source in host.sources():
                if source.get("external") is False:
                    if elapsed % 4 == 0:
                        source["scan_observer"](source, "unverified" if elapsed in (12, 32) else "completed", 4.)
                    continue
                identity = source["radio_id"]
                if identity in in_flight or "scan_plan" not in source:
                    continue
                try:
                    request = source["scan_plan"].prepare(source, host.halt)
                except shared_scan._Transition:
                    continue
                if request.get("scan_policy") == "selected-bands":
                    duration = 3 if request["shared_request_kind"] == "priority" else (
                        8 if source["interface"] == "wlan1" else 12)
                    in_flight[identity] = (source, request, elapsed + duration, duration)
            subject._tick()
            if subject.retired and subject.reason_code == "node-expired":
                prior = tuple(subject.node_prior.values()) + tuple(subject.node_transition.values())
                expired_ages.extend(host.now - row["status_at"] for row in prior)
            timeline.append((elapsed, subject.state, subject.phase, subject.generation,
                             len(subject.fixed), subject.recovery_attempts, system.manager.version, plan_commands))
        assert subject.generation > initial_generation
        assert any(row[4] == 0 for row in timeline)
        assert any(row[4] == 1 and row[0] > 32 for row in timeline)
        if ack_delay == 4:
            assert subject.recovery_attempts == 0, (subject.status, timeline[-25:])
        elif subject.recovery_attempts:
            # 8s command delay plus the status period can exceed the 10s
            # confirmation window. That must cause recovery, not stale credit.
            assert expired_ages and max(expired_ages) >= 10
            assert subject.recovery_attempts <= shared_scan.RECOVERY_LIMIT
        if persistent and subject.retired:
            assert subject.recovery_attempts == shared_scan.RECOVERY_LIMIT
            assert subject.recovery_state == "exhausted" and subject.reason_code == "node-expired"
            assert fault_starts and all(phase == "settling" and age >= 10
                for _, phase, _, _, age in fault_starts)
            assert subject.ordinary_restored and subject.phase == "ordinary"
            assert all(row[1:3] == ("failed", "ordinary") for row in timeline[-30:]), timeline[-35:]
            assert len({(row[3], row[6], row[7]) for row in timeline[-30:]}) == 1
            assert subject.status["priority_usb_participant_count"] == 0
            assert subject.status["full_usb_participant_count"] == 0
            return
        assert not subject.retired, (subject.status, timeline[-25:])
        assert all(row[1:3] == ("active", "shared") for row in timeline[-10:]), timeline[-25:]
        assert len({(row[3], row[6], row[7]) for row in timeline[-10:]}) == 1, timeline[-25:]
        assert_partition(subject, ALL_WIFI)
        assert not subject.physical_failures
    finally:
        system.close()
