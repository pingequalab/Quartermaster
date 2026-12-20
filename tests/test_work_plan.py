"""Pure scheduling properties; no hardware, network, clock or kernel is touched."""

from dataclasses import FrozenInstanceError
import itertools
import math

import pytest

from quartermaster.radio import work_plan as w

LOW = (2412, 2437, 2462)
MID = (5180, 5200, 5220, 5240)
HIGH = (5955, 5975, 5995, 6015)
ALL = LOW + MID + HIGH


def radio(identity, freqs=ALL, **extra):
    return dict(radio_id=identity, freqs=freqs, **extra)


def assert_coverage(plan, radios, required):
    capabilities = {r['radio_id']: set(r['freqs']) for r in radios}
    seen = set(plan.fixed)
    for identity, frequencies in plan.assignments.items():
        assert set(frequencies) <= capabilities[identity]
        assert seen.isdisjoint(frequencies)
        seen.update(frequencies)
    assert seen.isdisjoint(plan.uncovered)
    assert seen | set(plan.uncovered) == set(required)
    assert plan.complete == (not plan.uncovered)


def test_singleton_keeps_every_enabled_frequency():
    radios = [radio('a')]
    plan = w.allocate(radios, required=ALL)
    assert plan.assignments == {'a': tuple(sorted(ALL))}
    assert plan.estimated_ms == {'a': len(ALL) * 100}
    assert_coverage(plan, radios, ALL)


def test_two_tri_band_radios_have_disjoint_balanced_work():
    radios = [radio('b'), radio('a')]
    plan = w.allocate(radios, required=ALL)
    assert abs(len(plan.assignments['a']) - len(plan.assignments['b'])) <= 1
    assert max(plan.estimated_ms.values()) == 600
    assert_coverage(plan, radios, ALL)


def test_scarce_six_ghz_channels_stay_on_capable_radio():
    radios = [radio('dual', LOW + MID), radio('tri')]
    plan = w.allocate(radios, required=ALL)
    assert set(HIGH) <= set(plan.assignments['tri'])
    assert len(plan.assignments['dual']) >= 5
    assert_coverage(plan, radios, ALL)


def test_fixed_scout_five_ghz_does_not_remove_two_or_six_ghz():
    radios = [radio('usb-a'), radio('usb-b')]
    fixed = [dict(freqs=MID, trusted=True, checked_at=95, ttl=10)]
    plan = w.allocate(radios, required=ALL, fixed=fixed, now=100)
    assert plan.fixed == MID
    assert all(not set(freqs).intersection(MID) for freqs in plan.assignments.values())
    assert_coverage(plan, radios, ALL)


@pytest.mark.parametrize('changes', [
    {'trusted': False}, {'trusted': 1}, {'checked_at': 101}, {'checked_at': math.nan},
    {'checked_at': math.inf}, {'checked_at': -1}, {'ttl': 0}, {'ttl': 61},
    {'ttl': math.nan}, {'checked_at': 90}, {'freqs': [False]}, {'freqs': [1000]},
])
def test_bad_expired_or_future_fixed_claim_never_removes_work(changes):
    claim = dict(freqs=MID, trusted=True, checked_at=95, ttl=10)
    claim.update(changes)
    plan = w.allocate([radio('a')], required=ALL, fixed=[claim], now=100)
    assert plan.fixed == ()
    assert set(plan.assignments['a']) == set(ALL)


def test_fixed_claim_cannot_expand_the_legal_target():
    plan = w.allocate([radio('a', LOW)], required=LOW,
                      fixed=[dict(freqs=ALL, trusted=True, checked_at=100, ttl=1)], now=100)
    assert plan.fixed == LOW
    assert plan.assignments['a'] == ()
    assert plan.estimated_ms['a'] == 0


def test_unplug_reassigns_work_but_reports_lost_unique_capability():
    initial = w.allocate([radio('dual', LOW + MID), radio('tri')], required=ALL)
    remaining = [radio('dual', LOW + MID)]
    plan = w.allocate(remaining, required=ALL, previous=initial)
    assert set(plan.assignments['dual']) == set(LOW + MID)
    assert plan.uncovered == HIGH
    assert not plan.complete and plan.reason == 'uncovered'
    assert_coverage(plan, remaining, ALL)


def test_plugging_in_peer_shares_work_and_unplugging_it_restores_full_share():
    one = [radio('a')]
    initial = w.allocate(one, required=ALL)
    two = one + [radio('b')]
    split = w.allocate(two, required=ALL, previous=initial)
    assert max(split.estimated_ms.values()) < max(initial.estimated_ms.values())
    assert_coverage(split, two, ALL)
    restored = w.allocate(one, required=ALL, previous=split)
    assert restored == initial


def test_new_tri_band_peer_restores_previously_uncovered_six_ghz():
    original = [radio('a', LOW + MID)]
    failed = w.allocate(original, required=ALL)
    assert failed.uncovered == HIGH
    both = original + [radio('b')]
    repaired = w.allocate(both, required=ALL, previous=failed)
    assert repaired.complete
    assert_coverage(repaired, both, ALL)


def test_expired_scout_proof_returns_its_channels_to_usb_workers():
    radios = [radio('a'), radio('b')]
    proof = [dict(freqs=MID, trusted=True, checked_at=100, ttl=5)]
    initial = w.allocate(radios, required=ALL, fixed=proof, now=101)
    recovered = w.allocate(radios, required=ALL, fixed=proof, now=105, previous=initial)
    assert recovered.fixed == ()
    assert_coverage(recovered, radios, ALL)


def test_identical_snapshot_preserves_the_existing_plan():
    radios = [radio('a'), radio('b', MID + HIGH), radio('c', LOW + MID)]
    plan = w.allocate(radios, required=ALL)
    assert w.allocate(radios, required=ALL, previous=plan) == plan


def test_no_workers_is_explicitly_uncovered_unless_fixed_coverage_is_fresh():
    assert w.allocate([], required=ALL).uncovered == tuple(sorted(ALL))
    assert not w.allocate([], required=ALL).complete
    assert w.allocate([], required=[]).reason == 'empty'
    fresh = [dict(freqs=ALL, checked_at=10, ttl=1, trusted=True)]
    assert w.allocate([], required=ALL, fixed=fresh, now=10).complete
    assert not w.allocate([], required=ALL, fixed=fresh, now=11).complete


def test_regulatory_change_never_resurrects_old_costs_or_previous_channels():
    old = w.allocate([radio('a')], required=ALL)
    allowed = LOW + MID[:-1]
    current = [radio('a', allowed, costs_ms={freq: 100 for freq in ALL})]
    plan = w.allocate(current, required=allowed, previous=old)
    assert set(plan.assignments['a']) == set(allowed)
    assert_coverage(plan, current, allowed)


def test_per_channel_costs_balance_estimated_time_not_channel_count():
    radios = [radio('fast', channel_ms=50), radio('slow', channel_ms=200)]
    plan = w.allocate(radios, required=ALL)
    assert len(plan.assignments['fast']) > len(plan.assignments['slow']) * 2
    assert max(plan.estimated_ms.values()) <= 450
    assert_coverage(plan, radios, ALL)


def test_scan_overhead_can_make_extra_radio_unhelpful():
    radios = [radio('a', LOW, channel_ms=50), radio('b', LOW, channel_ms=10, overhead_ms=1000)]
    plan = w.allocate(radios, required=LOW)
    assert plan.assignments['b'] == ()
    assert plan.estimated_ms['b'] == 0
    assert plan.assignments['a'] == LOW


def test_specific_channel_cost_overrides_are_used():
    radios = [radio('a', MID, costs_ms={5180: 1000}), radio('b', MID)]
    plan = w.allocate(radios, required=MID)
    assert 5180 in plan.assignments['b']
    assert_coverage(plan, radios, MID)


def test_discovery_frequency_and_previous_mapping_order_do_not_change_plan():
    base = [radio('a'), radio('b', LOW + MID), radio('c', MID + HIGH)]
    previous = {'a': HIGH, 'b': LOW, 'c': MID}
    wanted = w.allocate(base, required=ALL, previous=previous)
    for order in itertools.permutations(base):
        shuffled = [dict(r, freqs=tuple(reversed(r['freqs']))) for r in order]
        actual = w.allocate(shuffled, required=tuple(reversed(ALL)), previous=dict(reversed(list(previous.items()))))
        assert actual == wanted


def test_previous_tie_owner_stays_but_cannot_keep_unfair_share():
    radios = [radio('a', LOW), radio('b', LOW)]
    retained = w.allocate(radios, required=LOW[:1], previous={'b': LOW[:1]})
    assert retained.assignments['b'] == LOW[:1]
    balanced = w.allocate(radios, required=LOW, previous={'b': LOW})
    assert len(balanced.assignments['a']) == 1
    assert len(balanced.assignments['b']) == 2


def test_duplicate_identity_excludes_every_incarnation_even_if_one_is_invalid():
    for duplicate in [radio('a', MID), radio('a', [1000])]:
        plan = w.allocate([radio('a'), duplicate, radio('b', LOW)], required=ALL)
        assert 'a' not in plan.assignments
        assert set(plan.uncovered) == set(MID + HIGH)


@pytest.mark.parametrize('changes', [
    {'radio_id': ''}, {'radio_id': 'bad\nname'}, {'freqs': [True]}, {'freqs': [1000]},
    {'channel_ms': 0}, {'channel_ms': math.nan}, {'channel_ms': math.inf},
    {'channel_ms': True}, {'overhead_ms': -1}, {'overhead_ms': 60001},
    {'costs_ms': {5180: -2}}, {'costs_ms': {False: 5}}, {'costs_ms': []},
])
def test_invalid_radio_never_receives_work(changes):
    entry = radio('a')
    entry.update(changes)
    plan = w.allocate([entry], required=ALL)
    assert not plan.assignments
    assert plan.uncovered == tuple(sorted(ALL))


@pytest.mark.parametrize('kwargs', [
    {'radios': iter([])}, {'radios': [radio(str(i)) for i in range(33)]},
    {'required': [1000]}, {'required': [True]}, {'required': range(6000, 6100)},
    {'now': math.nan}, {'now': math.inf}, {'now': -1}, {'now': True},
    {'fixed': [None] * 33}, {'previous': []}, {'previous': {'a': [1000]}},
])
def test_invalid_or_unbounded_workload_raises_for_caller_fallback(kwargs):
    options = dict(radios=[radio('a')], required=ALL)
    options.update(kwargs)
    with pytest.raises(ValueError):
        w.allocate(**options)


def test_output_is_immutable_and_detached_from_mutable_inputs():
    freqs = list(LOW)
    costs = {2412: 50}
    inputs = [radio('a', freqs, costs_ms=costs)]
    result = w.allocate(inputs, required=freqs)
    freqs.clear()
    costs.clear()
    inputs.clear()
    assert result.assignments['a'] == LOW
    assert result.estimated_ms['a'] == 250
    with pytest.raises(TypeError):
        result.assignments['a'] = ()
    with pytest.raises(TypeError):
        result.estimated_ms['a'] = 0
    with pytest.raises(FrozenInstanceError):
        result.uncovered = ()


def test_bounded_maximum_workload_retains_full_coverage_and_balance():
    freqs = tuple(range(6000, 6000 + w.MAX_FREQUENCIES))
    radios = [radio('r%02d' % i, freqs) for i in range(w.MAX_RADIOS)]
    plan = w.allocate(radios, required=freqs)
    assert set(plan.estimated_ms.values()) == {1600}
    assert_coverage(plan, radios, freqs)
    with pytest.raises(ValueError):
        w.allocate(radios, required=freqs + (7000,))


def test_varied_capabilities_always_partition_every_requested_frequency():
    for count in range(1, 5):
        for availability in itertools.product((LOW, MID, HIGH, ALL), repeat=count):
            radios = [radio(str(i), freqs, channel_ms=40 + i * 35, overhead_ms=i * 10)
                      for i, freqs in enumerate(availability)]
            plan = w.allocate(radios, required=ALL)
            assert_coverage(plan, radios, ALL)
            assert set(plan.uncovered) == set(ALL) - set().union(*map(set, availability))
