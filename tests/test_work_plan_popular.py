"""Capability and coverage properties for USB-preferred popular frequencies."""

import itertools

import pytest

from quartermaster.radio import work_plan as w

LOW = (2412, 2437, 2462)
MID = (5180, 5200, 5220, 5240, 5500, 5520)
HIGH = (5955, 5975, 5995, 6015)
ALL = LOW + MID + HIGH
POPULAR = (2412, 2437, 2462, 5180, 5220, 5975)


def worker(name, frequencies, kind, **costs):
    return dict(radio_id=name, freqs=frequencies, kind=kind, **costs)


def proof(frequencies, *, stamp=100, ttl=10):
    return dict(freqs=frequencies, trusted=True, checked_at=stamp, ttl=ttl)


def owners(plan):
    return {frequency: identity for identity, share in plan.assignments.items() for frequency in share}


def check_partition(plan, radios, required):
    capabilities = {radio['radio_id']: set(radio['freqs']) for radio in radios}
    seen = set(plan.fixed)
    for identity, share in plan.assignments.items():
        assert set(share) <= capabilities[identity]
        assert seen.isdisjoint(share)
        seen.update(share)
    assert seen.isdisjoint(plan.uncovered)
    assert seen | set(plan.uncovered) == set(required)
    assert plan.complete == (not plan.uncovered)


@pytest.mark.parametrize('radios,required', [
    ([], LOW),
    ([worker('scout', LOW + MID, 'node')], LOW + MID),
    ([worker('dual', LOW + MID, 'usb')], LOW + MID),
    ([worker('tri', ALL, 'usb')], ALL),
    ([worker('dual', LOW + MID, 'usb'), worker('scout', LOW + MID, 'node')], LOW + MID),
    ([worker('tri', ALL, 'usb'), worker('scout', LOW + MID, 'node')], ALL),
    ([worker('tri-a', ALL, 'usb'), worker('tri-b', ALL, 'usb'), worker('scout', LOW + MID, 'node')], ALL),
    ([worker('dual', LOW + MID, 'usb'), worker('tri', ALL, 'usb'), worker('scout', LOW + MID, 'node')], ALL),
    ([worker('scout', LOW + MID, 'node'), worker('local', LOW + MID, 'node')], LOW + MID),
    ([worker('dual', LOW + MID, 'usb'), worker('scout', LOW + MID, 'node'),
      worker('local', LOW + MID, 'node')], LOW + MID),
])
def test_stock_and_accessory_combinations_retain_all_supported_work(radios, required):
    plan = w.allocate(radios, required=required, popular=POPULAR, fixed=[proof(LOW)], now=100)
    check_partition(plan, radios, required)
    assert plan.complete and plan.fixed == LOW
    owned = owners(plan)
    for frequency in set(POPULAR) & set(required) - set(LOW):
        usb = {radio['radio_id'] for radio in radios if radio['kind'] == 'usb' and frequency in radio['freqs']}
        if usb:
            assert owned[frequency] in usb
    assert all(not set(share) & set(LOW) for share in plan.assignments.values())


def test_usb_popular_ownership_overrides_faster_node_and_previous_node_share():
    radios = [worker('usb', MID, 'usb', channel_ms=60000, overhead_ms=60000),
              worker('scout', MID, 'node', channel_ms=.1)]
    plan = w.allocate(radios, required=MID, popular=MID[:2], previous={'scout': MID})
    assert set(MID[:2]) <= set(plan.assignments['usb'])
    assert set(MID[2:]) <= set(plan.assignments['scout'])
    check_partition(plan, radios, MID)


def test_selected_usb_bands_are_constraints_not_permission_to_steal_unsupported_work():
    radios = [worker('usb-selected-six', HIGH, 'usb'), worker('scout', LOW + MID, 'node')]
    plan = w.allocate(radios, required=ALL, popular=POPULAR)
    assert plan.assignments['usb-selected-six'] == HIGH
    assert plan.assignments['scout'] == LOW + MID
    check_partition(plan, radios, ALL)


def test_each_popular_frequency_uses_its_suitable_usb_not_any_usb():
    radios = [worker('usb-five', MID, 'usb'), worker('usb-six', HIGH, 'usb'),
              worker('scout', LOW + MID, 'node')]
    plan = w.allocate(radios, required=ALL, popular=POPULAR)
    own = owners(plan)
    assert own[2412] == 'scout'
    assert own[5180] == 'usb-five'
    assert own[5975] == 'usb-six'
    check_partition(plan, radios, ALL)


def test_invalid_usb_cannot_stop_scout_covering_popular_channels():
    radios = [worker('usb', MID, 'usb', channel_ms=0), worker('scout', MID, 'node')]
    plan = w.allocate(radios, required=MID, popular=MID)
    assert plan.assignments == {'scout': MID}
    assert plan.complete


def test_ambiguous_usb_identity_does_not_reserve_popular_work():
    radios = [worker('usb', MID, 'usb'), worker('usb', MID, 'usb'), worker('scout', MID, 'node')]
    plan = w.allocate(radios, required=MID, popular=MID)
    assert plan.assignments == {'scout': MID}


def test_unplug_and_return_transfer_popular_work_without_dropping_unique_band():
    scout = worker('scout', LOW + MID, 'node')
    usb = worker('usb', ALL, 'usb')
    first = w.allocate([scout, usb], required=ALL, popular=POPULAR)
    lost = w.allocate([scout], required=ALL, popular=POPULAR, previous=first)
    assert lost.assignments['scout'] == LOW + MID
    assert lost.uncovered == HIGH
    assert lost.reason == 'uncovered'
    assert not lost.complete
    check_partition(lost, [scout], ALL)
    returned = w.allocate([scout, usb], required=ALL, popular=POPULAR, previous=lost)
    assert set(POPULAR) <= set(returned.assignments['usb'])
    check_partition(returned, [scout, usb], ALL)


def test_expired_internal_evidence_restores_work_until_new_completion():
    radios = [worker('usb', ALL, 'usb'), worker('scout', LOW + MID, 'node')]
    first = w.allocate(radios, required=ALL, popular=POPULAR, fixed=[proof(LOW)], now=100)
    expired = w.allocate(radios, required=ALL, popular=POPULAR, fixed=[proof(LOW)], now=110, previous=first)
    assert not expired.fixed
    assert set(LOW) <= set(expired.assignments['usb'])
    fresh = w.allocate(radios, required=ALL, popular=POPULAR, fixed=[proof(LOW, stamp=110)], now=110,
                       previous=expired)
    assert fresh.fixed == LOW
    check_partition(fresh, radios, ALL)


def test_absent_internal_completion_cannot_claim_stock_coverage():
    present = w.allocate([], required=LOW, fixed=[proof(LOW)], popular=POPULAR, now=100)
    assert present.complete
    missing = w.allocate([], required=LOW, popular=POPULAR, previous=present, now=100)
    assert missing.uncovered == LOW
    assert not missing.complete


def test_explicit_policy_revision_drops_only_intentionally_removed_targets():
    initial = [worker('tri', ALL, 'usb'), worker('scout', LOW + MID, 'node')]
    old = w.allocate(initial, required=ALL, popular=POPULAR)
    limited = [worker('tri', MID + HIGH, 'usb'), worker('scout', MID, 'node')]
    retained = w.allocate(limited, required=ALL, popular=POPULAR, previous=old)
    assert retained.uncovered == LOW
    revised = w.allocate(limited, required=MID + HIGH, popular=POPULAR, previous=old)
    assert revised.complete
    check_partition(revised, limited, MID + HIGH)


def test_popularity_never_expands_target_or_manufactures_coverage():
    radios = [worker('usb', MID, 'usb')]
    plan = w.allocate(radios, required=MID[:2], popular=ALL)
    assert plan.assignments['usb'] == MID[:2]
    assert plan.fixed == ()
    missing = w.allocate(radios, required=ALL, popular=ALL)
    assert set(missing.uncovered) == set(LOW + HIGH)


def test_popular_usb_choices_balance_remaining_estimated_work():
    radios = [worker('usb-a', ALL, 'usb'), worker('usb-b', ALL, 'usb'), worker('scout', LOW + MID, 'node')]
    plan = w.allocate(radios, required=ALL, popular=POPULAR)
    assert set(POPULAR).isdisjoint(plan.assignments['scout'])
    assert abs(plan.estimated_ms['usb-a'] - plan.estimated_ms['usb-b']) <= 100
    assert plan.assignments['scout']
    check_partition(plan, radios, ALL)


def test_popular_assignment_is_order_invariant_and_deterministic():
    base = [worker('usb-a', ALL, 'usb'), worker('usb-b', MID + HIGH, 'usb'), worker('scout', LOW + MID, 'node')]
    previous = {'usb-a': HIGH, 'usb-b': MID, 'scout': LOW}
    expected = w.allocate(base, required=ALL, popular=POPULAR, previous=previous)
    for permutation in itertools.permutations(base):
        shuffled = [dict(radio, freqs=tuple(reversed(radio['freqs']))) for radio in permutation]
        result = w.allocate(shuffled, required=tuple(reversed(ALL)), popular=tuple(reversed(POPULAR)),
                            previous=dict(reversed(list(previous.items()))))
        assert result == expected
    assert w.allocate(base, required=ALL, popular=POPULAR, previous=expected) == expected


def test_no_popularity_evidence_keeps_legacy_deterministic_policy():
    base = [dict(radio_id='a', freqs=ALL), dict(radio_id='b', freqs=LOW + MID)]
    legacy = w.allocate(base, required=ALL)
    typed = [dict(base[0], kind='usb'), dict(base[1], kind='node')]
    assert w.allocate(typed, required=ALL, popular=()) == legacy


@pytest.mark.parametrize('kind', [None, True, 1, '', 'USB', 'scout', [], {}])
def test_invalid_participant_kind_is_not_treated_as_trusted_usb(kind):
    plan = w.allocate([worker('bad', MID, kind), worker('scout', MID, 'node')], required=MID, popular=MID)
    assert plan.assignments == {'scout': MID}


@pytest.mark.parametrize('popular', [None, iter(()), range(3), [True], [1000], [5180] * (w.MAX_FREQUENCIES + 1)])
def test_invalid_or_unbounded_popularity_input_requires_caller_fallback(popular):
    with pytest.raises(ValueError):
        w.allocate([worker('usb', ALL, 'usb')], required=ALL, popular=popular)


def test_all_bounded_popular_work_can_be_partitioned_without_unbounded_history():
    frequencies = tuple(range(6000, 6000 + w.MAX_FREQUENCIES))
    radios = [worker('usb-%02d' % index, frequencies, 'usb') for index in range(16)]
    radios += [worker('node-%02d' % index, frequencies, 'node') for index in range(16)]
    plan = w.allocate(radios, required=frequencies, popular=frequencies)
    assert all(not plan.assignments['node-%02d' % index] for index in range(16))
    assert all(plan.estimated_ms['usb-%02d' % index] == 3200 for index in range(16))
    check_partition(plan, radios, frequencies)


def test_mutating_popular_input_cannot_rewrite_immutable_completed_plan():
    popular = list(MID)
    radios = [worker('usb', MID, 'usb'), worker('scout', MID, 'node')]
    plan = w.allocate(radios, required=MID, popular=popular)
    popular.clear()
    assert plan.assignments == {'scout': (), 'usb': MID}
    with pytest.raises(TypeError):
        plan.assignments['usb'] = ()
