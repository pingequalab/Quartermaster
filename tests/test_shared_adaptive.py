"""Hotplug epochs preserve constraints, fresh receipts, and one scan owner."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.radio import channel_priority, selected_scan, shared_scan
from tests.test_shared_scan import FREQUENCIES, INTERNAL, assert_partition, radio
from tests import test_shared_scan as shared_helpers

# Reuse the fixture without an imported name shadowed by test parameters.
make = shared_helpers.make


def test_explicit_saved_usb_bands_participate_without_widening(make):
    first = dict(radio(1), scan_selection=["5", "6"], scan_selection_mode="5+6")
    second = dict(radio(2), scan_selection=["2.4"], scan_selection_mode="2.4")
    original = deepcopy([first, second])
    test = make(original)
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    for source in test.cycle():
        assert set(source["scan_bands"]) <= set(source["scan_selection"])
    assert all(f >= 4900 for f in test.subject.members[first["radio_id"]].current)
    assert all(f < 2500 for f in test.subject.members[second["radio_id"]].current)
    assert test.adapters == original


def test_selected_member_never_falls_back_unrestricted_while_waiting(make):
    test = make([dict(radio(1), scan_selection=["5"])], held=lambda _: False)
    source = test.sources()[0]
    with pytest.raises(shared_scan._Transition):
        source["scan_plan"].prepare(source, test.halt)
    assert not test.requests
    test.subject._retire_locked("test fatal ownership fence")
    with pytest.raises(shared_scan._Transition):
        source["scan_plan"].prepare(source, test.halt)


def test_shared_selected_member_has_exactly_one_selection_owner(make):
    test = make([dict(radio(1), scan_selection=["5", "6"])])
    selection = selected_scan.Selections(held=lambda _: True)
    source = test.sources()[0]
    attached = selection.attach([source])[0]
    assert attached["scan_plan"] is source["scan_plan"]
    assert selection.plans == {}
    selection.close()
    assert not source["scan_plan"].closed


def test_previous_selected_owner_blocks_shared_acquisition_until_restored(make):
    test = make([dict(radio(1), scan_selection=["5"])])
    source = test.sources()[0]
    previous = SimpleNamespace(adapter=radio(1), proxy=SimpleNamespace(state="pending"), closed=False)
    previous.close = lambda: setattr(previous, "closed", True)
    selection = selected_scan.Selections(held=lambda _: True)
    selection.plans["old"] = previous
    attached = selection.attach([source])[0]
    assert previous.closed
    with pytest.raises(shared_scan._Transition, match="Previous selected"):
        attached["scan_plan"].prepare(attached, test.halt)
    assert not test.requests
    previous.proxy.state = "restored"
    result = attached["scan_plan"].prepare(attached, test.halt)
    assert result["scan_bands"] == ["5"]
    selection.close()


def test_fatal_shared_cleanup_returns_selected_adapter_only_after_restoration(make):
    test = make([dict(radio(1), scan_selection=["5"])])
    test.settle()
    source = test.sources()[0]
    member = test.subject.members[source["radio_id"]]
    member.plan.proxy.recovery_ok = False
    test.subject._retire_locked("test ownership fence")
    pending = test.sources()[0]
    assert selected_scan.shared_owned(pending)
    assert not test.subject.status["ordinary_restored"]
    member.plan.proxy.recovery_ok = True
    member.plan.cleanup.join(2)
    released = test.sources()[0]
    assert test.subject.status["ordinary_restored"]
    assert not selected_scan.shared_owned(released)
    assert released["scan_selection"] == ["5"]
    selection = selected_scan.Selections(held=lambda _: True)
    try:
        fresh = selection.attach([released])[0]
        assert fresh["scan_plan"] is not member.plan
        assert len(selection.plans) == 1
        with pytest.raises(shared_scan._Transition):
            member.plan.prepare(source, test.halt)
    finally:
        selection.close()


def test_unplug_replug_preserves_healthy_lease_and_fences_departed_callbacks(make):
    test = make([radio(1), radio(2)])
    test.settle()
    healthy = test.subject.members[radio(1)["radio_id"]]
    proxy = healthy.plan.proxy
    source = test.sources()[1]
    late = source["scan_plan"].prepare(source, test.halt)
    test.adapters.pop()
    test.settle()
    assert healthy.plan.proxy is proxy and proxy.calls == ["open"]
    assert_partition(test.subject, FREQUENCIES)
    test.adapters.append(dict(radio(2), ifindex=800))
    test.settle()
    epoch = test.subject.generation
    source["scan_observer"](late, "error", .1)
    source["scan_plan"].release(source["interface"])
    assert test.subject.generation == epoch and not test.subject.retired
    assert_partition(test.subject, FREQUENCIES)


def test_retry_backoff_and_physical_failure_budget_survive_epochs(make):
    test = make([radio(1), radio(2)])
    for attempt in range(1, 4):
        test.settle()
        member = test.subject.members[radio(1)["radio_id"]]
        source = test.sources()[0]
        result = member.plan.prepare(source, test.halt)
        source["scan_observer"](result, "error", .1)
        test.settle()
        assert test.subject.physical_failures[member.identity] == attempt
        assert member.identity not in test.subject.members
        assert_partition(test.subject, FREQUENCIES)
        test.now += shared_scan.RETRY_SECONDS * attempt - .01
        test.sources()
        assert member.identity not in test.subject.members
        test.now += .02
        test.sources()
        if attempt < 3:
            assert test.subject.members[member.identity] is not member
        else:
            test.adapters[0]["ifindex"] += 100
            test.sources()
            assert member.identity not in test.subject.members
            assert test.subject.status["quarantined_participant_count"] == 1


def test_known_scope_revision_removes_disabled_target_but_unplug_preserves_it(make):
    test = make([radio(1)])
    test.settle()
    test.adapters[0]["scan_selection"] = ["5"]
    test.settle()
    assert_partition(test.subject, FREQUENCIES[3:9])
    test.adapters.clear()
    test.sources()
    test.subject._tick()
    assert set(test.subject.required) == set(FREQUENCIES[3:9])
    assert set(test.subject.uncovered) == set(FREQUENCIES[3:9])


def test_dual_band_internal_is_credited_as_indivisible_full_ordinary_work(make):
    internal = dict(INTERNAL, bands=["2.4", "5"], freqs=FREQUENCIES[:9])
    test = make([internal, radio(1)])
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert test.subject.members[radio(1)["radio_id"]].current == tuple(FREQUENCIES[9:])
    assert test.adapters[0] == internal


def test_stock_internal_only_confirms_existing_ordinary_scan_without_usb_owner(make):
    test = make([INTERNAL])
    test.settle()
    assert_partition(test.subject, INTERNAL["freqs"])
    assert test.subject.status["usb_participant_count"] == 0
    assert not test.requests


def test_only_unready_usb_is_paused_after_preparation_deadline(make):
    test = make([radio(1), radio(2)], held=lambda interface: interface == "wlan1")
    for _ in range(5):
        test.cycle()
    test.now += shared_scan.TRANSITION_SECONDS
    test.cycle()
    test.settle()
    assert not test.subject.retired
    assert set(test.subject.members) == {radio(1)["radio_id"]}
    assert_partition(test.subject, FREQUENCIES)


def test_fresh_learned_popular_channels_stay_with_capable_usb(make):
    class History:
        def start(self):
            pass
        def snapshot(self):
            return channel_priority.Profile(((5180, 40), (5955, 30)), 1000., 1000.)
        def close(self):
            self.closed = True
    history = History()
    from tests.test_shared_scan import Nodes
    nodes = Nodes()
    test = make([radio(1)], nodes=nodes, owner=object(), history_factory=lambda *a, **k: history,
                wall_clock=lambda: 1000.)
    # Harness has no log directory; attach the injected, already cached profile.
    test.subject.history = history
    test.settle()
    assert 5180 in test.subject.members[radio(1)["radio_id"]].current
    assert 5180 not in nodes.targets["node-1"]
    assert test.subject.status["popular_history_ready"]


def test_late_background_history_triggers_fresh_receipts_without_reopening_usb(make):
    history = SimpleNamespace(profile=None, close=lambda: None)
    history.snapshot = lambda: history.profile
    test = make([radio(1), radio(2)], wall_clock=lambda: 1000.)
    test.subject.history = history
    test.settle()
    before = {k: m.plan.proxy for k, m in test.subject.members.items()}
    generation = test.subject.generation
    history.profile = channel_priority.Profile(((5180, 40),), 1000., 1000.)
    test.subject._tick()
    assert test.subject.generation > generation
    assert test.subject.status["state"] == "pending"
    test.settle()
    assert test.subject.status["popular_history_ready"]
    assert all(m.plan.proxy is before[k] and before[k].calls == ["open"]
               for k, m in test.subject.members.items())
