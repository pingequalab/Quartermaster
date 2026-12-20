"""Exact optional node shares need current control and status receipts."""

from copy import deepcopy

import pytest

from quartermaster.nodes import esp32
from quartermaster.nodes.shared_channels import LEASE_SECONDS, STATUS_SECONDS, frequency
from quartermaster.radio import planner
from tests.fakes import Clock
from tests.test_nodes import ONE, TWO, node_cfg


def rig(*node_ids):
    clock = Clock()
    manager = esp32.NodeManager(node_cfg(*node_ids), allow_scout=True, threads=False, clock=clock)
    for node_id in node_ids:
        link = esp32.NodeLink("synthetic-" + node_id, None, manager, clock)
        link.hello = esp32.hello_record(["H", "1", node_id, "1.3.2", "1.2", "4", "0", "c5",
                                        "wifi24+wifi5+ble+espnow", "US", "0", "idle"])
        link.identity = {"factory": node_id, "legacy": "112233445566"}
        link.ready = True
        manager.links[node_id] = link
    owner = object()
    manager.attach(owner, lambda records, adapter: None)
    return manager, owner, clock


def receipt(manager, node_id, *, status=True, ack=True, start=True):
    link, plan = manager.links[node_id], manager.plans[node_id]
    seq = 0 if link.seq is None else link.seq
    now = manager.clock()
    if ack:
        seq += 1
        link._fields(["A", str(seq), "PLAN", "ok", str(plan.version)], now)
    if start:
        seq += 1
        link._fields(["A", str(seq), "START", "ok", ""], now)
    if status:
        seq += 1
        link._fields(["S", str(seq), "1000", "1", "500", "0", "0", "0", str(plan.version),
                      "100000", "run"], now)


def test_claim_requires_plan_start_and_fresh_validated_status_not_live_or_sweeps():
    manager, owner, clock = rig(TWO)
    assert not manager.channel_participants(owner)[0]["operational_claim"]
    receipt(manager, TWO, status=False)
    assert not manager.channel_participants(owner)[0]["operational_claim"]
    receipt(manager, TWO)
    row = manager.channel_participants(owner)[0]
    assert row["operational_claim"] and row["acknowledged"]
    assert row["frequencies"] == row["legal_frequencies"]
    clock.now += STATUS_SECONDS + .1
    manager.links[TWO].heard = clock()  # Other records cannot refresh @S evidence.
    assert not manager.channel_participants(owner)[0]["operational_claim"]


@pytest.mark.parametrize("problem", ["plan-ack", "start-ack", "plan-version", "idle", "negative", "old-generation"])
def test_incomplete_or_wrong_receipts_never_replace_host_coverage(problem):
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    link = manager.links[TWO]
    if problem == "plan-ack":
        link._control_evidence.pop("PLAN")
    elif problem == "start-ack":
        link._control_evidence.pop("START")
    elif problem == "plan-version":
        link.status["plan"] += 1
    elif problem == "idle":
        link.status["state"] = "idle"
    elif problem == "negative":
        link.status["sweeps"] = -1
    else:
        stamp = link._status_evidence
        link._status_evidence = (stamp[0], stamp[1], stamp[2] - 1)
    assert not manager.channel_participants(owner)[0]["operational_claim"]


def test_stage_preserves_old_share_commit_needs_replacement_receipts_and_new_plan_receipt():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    original = manager.plans[TWO]
    row = manager.channel_participants(owner)[0]
    participant, full = row["participant_id"], row["frequencies"]
    target = (5180, 5200)
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {participant: target}, 1)
    staged = manager.channel_participants(owner)[0]
    assert staged["frequencies"] == full and staged["share_phase"] == "expanded"
    assert manager.plans[TWO] == original  # An unchanged expansion needs no new wire plan.
    assert not manager.commit_channel_shares(ticket, 1)
    assert manager.commit_channel_shares(ticket, 1, set(full) - set(target))
    reduced = manager.channel_participants(owner)[0]
    assert reduced["frequencies"] == target and reduced["share_phase"] == "committed"
    assert not reduced["operational_claim"]  # Sending a replacement PLAN is not acceptance.
    receipt(manager, TWO, start=False)
    assert manager.channel_participants(owner)[0]["operational_claim"]
    assert manager.release_channel_shares(ticket)
    assert set(frequency(item) for item in planner.share_of(manager.plans[TWO])) == set(full)


def test_additions_are_acknowledged_before_old_channels_can_be_removed():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    row = manager.channel_participants(owner)[0]
    key, full = row["participant_id"], row["frequencies"]
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {key: (5180,)}, 1)
    assert manager.commit_channel_shares(ticket, 1, set(full) - {5180})
    receipt(manager, TWO, start=False)
    assert manager.stage_channel_shares(ticket, {key: (5200,)}, 2)
    assert manager.channel_participants(owner)[0]["frequencies"] == (5180, 5200)
    assert not manager.commit_channel_shares(ticket, 2, (5180,))
    receipt(manager, TWO, start=False)
    assert manager.commit_channel_shares(ticket, 2, (5180,))
    assert manager.channel_participants(owner)[0]["frequencies"] == (5200,)


@pytest.mark.parametrize("action", ["stop", "country", "band", "identity", "disconnect", "expiry"])
def test_override_is_fenced_by_activity_configuration_identity_and_expiry(action):
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    row = manager.channel_participants(owner)[0]
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {row["participant_id"]: (5180,)}, 1)
    assert manager.commit_channel_shares(ticket, 1, set(row["frequencies"]) - {5180})
    if action == "stop":
        manager.detach(owner)
    elif action == "country":
        manager.country = "JP"
    elif action == "band":
        manager.configured[0]["wifi_band"] = "2.4"
    elif action == "identity":
        manager.links[TWO].identity = {"factory": ONE}
    elif action == "disconnect":
        link = manager.links[TWO]
        link.closed = True
        manager.closed(link)
    else:
        clock.now += LEASE_SECONDS + .1
    with manager.lock:
        manager._replan()
    assert not manager.renew_channel_shares(ticket)
    assert not manager.stage_channel_shares(ticket, {row["participant_id"]: (5200,)}, 2)
    assert manager._shared_channels.ticket is None


def test_zero_scanning_changes_without_override_and_snapshot_is_defensive_copy():
    manager, owner, clock = rig(ONE, TWO)
    plans, outboxes, configured = dict(manager.plans), [tuple(link._outbox) for link in manager.links.values()], \
        deepcopy(manager.configured)
    rows = manager.channel_participants(owner)
    assert len(rows) == 2 and manager.channel_participants(object()) == ()
    rows[0]["frequencies"] = ()
    assert manager.channel_participants(owner)[0]["frequencies"]
    assert manager.plans == plans and manager.configured == configured
    assert [tuple(link._outbox) for link in manager.links.values()] == outboxes


@pytest.mark.parametrize("unsupported", ["hub", "air", "block", "identity", "board"])
def test_unsupported_or_non_scanning_nodes_are_not_participants(unsupported):
    manager, owner, clock = rig(TWO)
    link = manager.links[TWO]
    if unsupported == "hub":
        manager.configured[0]["hub"] = True
    elif unsupported == "air":
        manager.configured[0]["wireless"] = True
    elif unsupported == "block":
        link.hello["capabilities"] = (*link.hello["capabilities"], "block")
    elif unsupported == "identity":
        link.identity = None
    else:
        link.hello["board"] = "other"
    assert manager.channel_participants(owner) == ()


def test_user_band_limits_and_country_are_never_expanded_by_external_shares():
    manager, owner, clock = rig(TWO)
    manager.configured[0]["wifi_band"] = "5"
    manager.country = "JP"
    with manager.lock:
        manager._key = None
        manager._replan()
    row = manager.channel_participants(owner)[0]
    assert 2412 not in row["legal_frequencies"] and 5745 not in row["legal_frequencies"]
    ticket = manager.begin_channel_shares(owner)
    assert not manager.stage_channel_shares(ticket, {row["participant_id"]: (2412,)}, 1)
    assert not manager.stage_channel_shares(ticket, {row["participant_id"]: (5745,)}, 1)
    assert manager.stage_channel_shares(ticket, {row["participant_id"]: (5180,)}, 1)


def test_old_status_before_ack_sequence_and_hello_only_cannot_become_current_receipt():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    link = manager.links[TWO]
    before = link._status_evidence
    receipt(manager, TWO, status=False)
    assert not manager.channel_participants(owner)[0]["operational_claim"]
    link.heard = clock()
    link.hello["state"], link.hello["plan"] = "run", manager.plans[TWO].version
    assert link._status_evidence == before
    assert not manager.channel_participants(owner)[0]["operational_claim"]


def test_stage_epoch_replays_are_idempotent_but_changed_or_stale_targets_are_rejected():
    manager, owner, clock = rig(TWO)
    key = manager.channel_participants(owner)[0]["participant_id"]
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {key: (5180,)}, 2)
    revision, outbox = manager._shared_channels.revision, tuple(manager.links[TWO]._outbox)
    assert manager.stage_channel_shares(ticket, {key: (5180,)}, 2)
    assert manager._shared_channels.revision == revision and tuple(manager.links[TWO]._outbox) == outbox
    assert not manager.stage_channel_shares(ticket, {key: (5200,)}, 2)
    assert not manager.stage_channel_shares(ticket, {key: (5180,)}, 1)
    assert not manager.stage_channel_shares(ticket, {key: (True,)}, 3)
    assert not manager.stage_channel_shares(ticket, {key: (5180,)}, True)


def test_expanded_node_swaps_keep_coverage_before_exact_commit_without_external_receipt():
    manager, owner, clock = rig(ONE, TWO)
    for node_id in (ONE, TWO):
        receipt(manager, node_id)
    rows = manager.channel_participants(owner)
    ticket = manager.begin_channel_shares(owner)
    shares = {rows[0]["participant_id"]: rows[1]["frequencies"],
              rows[1]["participant_id"]: rows[0]["frequencies"]}
    assert manager.stage_channel_shares(ticket, shares, 1)
    assert not manager.commit_channel_shares(ticket, 1)
    for node_id in (ONE, TWO):
        receipt(manager, node_id, start=False)
    assert manager.commit_channel_shares(ticket, 1)
    for row in manager.channel_participants(owner):
        assert row["frequencies"] == shares[row["participant_id"]]


def test_duplicate_final_node_channels_are_rejected_but_temporary_expansion_can_overlap():
    manager, owner, clock = rig(ONE, TWO)
    rows = manager.channel_participants(owner)
    ticket = manager.begin_channel_shares(owner)
    assert not manager.stage_channel_shares(ticket, {row["participant_id"]: (5180,) for row in rows}, 1)


def test_link_replacement_or_firmware_change_invalidates_old_ticket_and_receipts():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    row = manager.channel_participants(owner)[0]
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {row["participant_id"]: (5180,)}, 1)
    manager.links[TWO].hello["firmware"] = "1.3.3"
    assert not manager.renew_channel_shares(ticket)
    with manager.lock:
        manager._replan()
    assert manager._shared_channels.ticket is None


def test_partial_native_status_crossing_stop_start_retains_its_original_generation():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    link, generation = manager.links[TWO], manager.recording_generation
    body = ("S,100,1000,1,500,0,0,0,%d,100000,run" % manager.plans[TWO].version).encode()
    wire = b"@" + body + b"*%02X\n" % esp32.xor(body)
    link._input_generation = generation
    link._take(wire[:15], clock())
    manager.detach(owner)
    replacement = object()
    manager.attach(replacement, lambda records, adapter: None)
    link._input_generation = manager.recording_generation
    link._take(wire[15:], clock())
    assert link._status_evidence[2] == generation
    assert not manager.channel_participants(replacement)[0]["operational_claim"]


def test_new_stop_ack_and_counter_restart_revoke_cached_operational_claims():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    link = manager.links[TWO]
    link._fields(["A", str(link.seq + 1), "STOP", "ok", ""], clock())
    assert not manager.channel_participants(owner)[0]["operational_claim"]
    receipt(manager, TWO)
    assert manager.channel_participants(owner)[0]["operational_claim"]
    manager.restarted(link)
    assert not manager.channel_participants(owner)[0]["operational_claim"]


def test_independent_count_only_includes_fresh_running_nonparticipating_wifi_nodes():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    assert manager.channel_independent_count(owner) == 0
    manager.links[TWO].hello["board"] = "other"
    assert manager.channel_independent_count(owner) == 1
    clock.now += STATUS_SECONDS + .1
    assert manager.channel_independent_count(owner) == 0
    receipt(manager, TWO)
    assert manager.channel_independent_count(owner) == 1
    manager.detach(owner)
    assert manager.channel_independent_count(owner) == 0


def test_new_node_can_extend_ticket_but_old_identity_removal_cannot():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    old = manager.channel_participants(owner)[0]
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {old["participant_id"]: (5180,)}, 1)
    other, other_owner, other_clock = rig(ONE)
    link = other.links[ONE]
    link.listener, link.clock = manager, clock
    link._shared_participant = None
    manager.links[ONE] = link
    manager.configured.append(node_cfg(ONE)["nodes"][0])
    with manager.lock:
        manager._key = None
        manager._replan()
    assert manager.renew_channel_shares(ticket)
    new = next(row for row in manager.channel_participants(owner) if row["participant_id"] != old["participant_id"])
    assert manager.stage_channel_shares(ticket, {old["participant_id"]: (5180,), new["participant_id"]: (5200,)}, 2)
    manager.links.pop(TWO)
    assert not manager.renew_channel_shares(ticket)


def test_new_ticket_after_release_cannot_inherit_restoration_or_clear_another_epoch():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    original = manager.channel_participants(owner)[0]
    key, full = original["participant_id"], original["frequencies"]
    old = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(old, {key: (5180,)}, 1)
    assert manager.commit_channel_shares(old, 1, set(full) - {5180})
    receipt(manager, TWO, start=False)
    assert manager.release_channel_shares(old)
    restoring = manager.channel_participants(owner)[0]
    assert restoring["frequencies"] == full
    assert restoring["share_phase"] == "" and restoring["share_generation"] is None
    assert not restoring["operational_claim"]
    fresh = manager.begin_channel_shares(owner)
    assert fresh is not None and fresh is not old
    assert not manager.release_channel_shares(old)
    assert not manager.renew_channel_shares(old)
    assert not manager.commit_channel_shares(old, 1, full)
    assert manager.stage_channel_shares(fresh, {key: (5200,)}, 1)
    assert not manager.commit_channel_shares(fresh, 1, set(full) - {5200})
    receipt(manager, TWO, start=False)
    assert manager.commit_channel_shares(fresh, 1, set(full) - {5200})
    assert manager._shared_channels.ticket is fresh


def test_removed_participant_requires_new_ticket_and_fresh_survivor_expansion_receipt():
    manager, owner, clock = rig(ONE, TWO)
    for entry in manager.configured:
        entry["wifi_band"] = "5"
    with manager.lock:
        manager._key = None
        manager._replan()
    for node_id in (ONE, TWO):
        receipt(manager, node_id)
    rows = {link.node_id: next(row for row in manager.channel_participants(owner)
                             if row["participant_id"] == link._shared_participant)
            for link in manager.links.values()}
    before = deepcopy(manager.configured)
    old = manager.begin_channel_shares(owner)
    targets = {rows[ONE]["participant_id"]: (5180,), rows[TWO]["participant_id"]: (5200,)}
    full = set().union(*(set(row["legal_frequencies"]) for row in rows.values()))
    assert manager.stage_channel_shares(old, targets, 1)
    for node_id in (ONE, TWO):
        receipt(manager, node_id, start=False)
    assert manager.commit_channel_shares(old, 1, full - {5180, 5200})
    for node_id in (ONE, TWO):
        receipt(manager, node_id, start=False)
    removed = manager.links[ONE]
    removed.closed = True
    manager.closed(removed)
    assert manager._shared_channels.ticket is None
    assert not manager.renew_channel_shares(old)
    survivor = manager.channel_participants(owner)[0]
    assert survivor["participant_id"] == rows[TWO]["participant_id"]
    assert set(survivor["frequencies"]) == full and not survivor["operational_claim"]
    fresh = manager.begin_channel_shares(owner)
    assert fresh is not old
    assert not manager.stage_channel_shares(fresh, targets, 1)
    assert manager.stage_channel_shares(fresh, {survivor["participant_id"]: (5220,)}, 1)
    assert not manager.commit_channel_shares(fresh, 1, full - {5220})
    receipt(manager, TWO, start=False)
    assert manager.commit_channel_shares(fresh, 1, full - {5220})
    assert manager.configured == before


@pytest.mark.parametrize("ble", [False, True])
@pytest.mark.parametrize("wifi_band", ["2.4", "5", "auto"])
def test_idle_wifi_share_and_new_ticket_preserve_user_band_and_ble_fields(ble, wifi_band):
    manager, owner, clock = rig(TWO)
    manager.configured[0].update(wifi_band=wifi_band, ble=ble)
    with manager.lock:
        manager._key = None
        manager._replan()
    configured = deepcopy(manager.configured)
    original = manager.plans[TWO]
    assert original.ble == ble
    receipt(manager, TWO)
    row = manager.channel_participants(owner)[0]
    key, full = row["participant_id"], row["frequencies"]
    allowed = tuple(frequency(item) for item in planner.channels("US") if wifi_band in ("auto", item[0]))
    assert full == allowed
    target = 2412 if wifi_band == "2.4" else 5180
    forbidden = 5180 if wifi_band == "2.4" else 2412 if wifi_band == "5" else 5955
    old = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(old, {key: ()}, 1)
    assert manager.commit_channel_shares(old, 1, full)
    idle = manager.plans[TWO]
    assert planner.share_of(idle) == []
    assert idle._replace(version=original.version, ghz2=original.ghz2, ghz5=original.ghz5) == original
    receipt(manager, TWO, start=False)
    assert manager.release_channel_shares(old)
    fresh = manager.begin_channel_shares(owner)
    assert fresh is not None and fresh is not old
    assert not manager.stage_channel_shares(fresh, {key: (forbidden,)}, 1)
    assert manager.stage_channel_shares(fresh, {key: (target,)}, 1)
    receipt(manager, TWO, start=False)
    assert manager.commit_channel_shares(fresh, 1, set(full) - {target})
    final = manager.plans[TWO]
    assert final._replace(version=original.version, ghz2=original.ghz2, ghz5=original.ghz5) == original
    assert manager.configured == configured


def test_late_departed_link_reply_cannot_refuse_replacement_plan_or_refresh_its_receipt():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    old = manager.links[TWO]
    old.closed = True
    manager.closed(old)
    replacement = esp32.NodeLink("replacement-" + TWO, None, manager, clock)
    replacement.hello, replacement.identity = deepcopy(old.hello), deepcopy(old.identity)
    replacement.ready = True
    manager.links[TWO] = replacement
    with manager.lock:
        manager._replan()
    receipt(manager, TWO)
    before = manager.channel_participants(owner)[0]
    assert before["operational_claim"]
    ticket = manager.begin_channel_shares(owner)
    assert manager.stage_channel_shares(ticket, {before["participant_id"]: (5180,)}, 1)
    assert manager.commit_channel_shares(ticket, 1, set(before["frequencies"]) - {5180})
    receipt(manager, TWO, start=False)
    current = manager.channel_participants(owner)[0]
    clock.now += 1
    # A serial operation may have crossed a close/replacement boundary.
    # Its late negative reply must not veto the replacement's new plan.
    seq = old.seq + 1
    old._fields(["A", str(seq), "PLAN", "no", "bitmap"], clock())
    old._fields(["S", str(seq + 1), "1000", "1", "500", "0", "0", "0",
                 str(manager.plans[TWO].version), "100000", "run"], clock())
    after = manager.channel_participants(owner)[0]
    assert TWO not in manager.refused
    assert after == current and manager._shared_channels.ticket is ticket


def test_saved_source_key_survives_reconnect_and_band_change_without_preserving_receipts():
    manager, owner, clock = rig(TWO)
    receipt(manager, TWO)
    before = manager.channel_participants(owner)[0]
    assert before["source_id"].startswith("node-source-")
    assert TWO not in before["source_id"]
    old = manager.links[TWO]
    old.closed = True
    manager.closed(old)
    manager.set_wifi_band(TWO, "5")
    replacement = esp32.NodeLink("replacement-" + TWO, None, manager, clock)
    replacement.hello, replacement.identity = deepcopy(old.hello), deepcopy(old.identity)
    replacement.ready = True
    manager.links[TWO] = replacement
    with manager.lock:
        manager._replan()
    after = manager.channel_participants(owner)[0]
    assert after["source_id"] == before["source_id"]
    assert after["participant_id"] != before["participant_id"]
    assert after["legal_frequencies"] and all(value > 5000 for value in after["legal_frequencies"])
    assert not after["operational_claim"] and after["status_at"] is None
    receipt(manager, TWO)
    assert manager.channel_participants(owner)[0]["operational_claim"]


def test_source_keys_are_distinct_and_do_not_keep_removed_settings_in_memory():
    manager, owner, clock = rig(ONE, TWO)
    rows = manager.channel_participants(owner)
    assert len({row["source_id"] for row in rows}) == 2
    assert all(node_id not in row["source_id"] for node_id in (ONE, TWO) for row in rows)
    manager.remove(ONE)
    assert len(manager.channel_participants(owner)) == 1
    assert set(manager._shared_channels._sources) == {TWO}


@pytest.mark.parametrize("kind", ["W", "B"])
def test_partial_observation_cannot_enter_new_recording_but_complete_records_survive(kind):
    manager, old_owner, clock = rig(TWO)
    old, new = [], []
    manager.attach(old_owner, lambda records, adapter: old.extend(records), old.extend)
    link = manager.links[TWO]

    def wire(sequence, suffix):
        address = "02:00:00:00:00:%02d" % suffix
        body = ("W,%d,0,%s,-61,36,5180,3,4,4,1c,54657374" % (sequence, address)
                if kind == "W" else "B,%d,0,%s,0,-61,01,,54657374" % (sequence, address)).encode()
        return b"@" + body + b"*%02X\n" % esp32.xor(body)

    link._take(wire(10, 1), clock())
    link._flush()
    assert len(old) == 1
    partial = wire(11, 2)
    link._take(partial[:20], clock())
    assert link._buffer
    manager.detach(old_owner)
    manager.attach(object(), lambda records, adapter: new.extend(records), new.extend)
    link._take(partial[20:] + wire(12, 3), clock())
    link._flush()
    key = "bssid" if kind == "W" else "address"
    assert [record[key] for record in old] == ["02:00:00:00:00:01"]
    assert [record[key] for record in new] == ["02:00:00:00:00:03"]


@pytest.mark.parametrize("kind", ["W", "B"])
def test_partial_relayed_observation_keeps_hub_read_generation(kind):
    manager, owner, clock = rig(ONE)
    manager.configured[0]["hub"] = True
    with manager.lock:
        manager._key = None
        manager._replan()
    hub = manager.links[ONE]
    air = esp32.AirLink(TWO, hub, manager, clock)
    air.hello = dict(hub.hello, id=TWO)
    air.ready, manager.hub_ok = True, True
    manager.air[TWO] = air
    manager.configured.append(dict(node_cfg(TWO)["nodes"][0], wireless=True))
    with manager.lock:
        manager._key = None
        manager._replan()
    body = ("R,%s,@W,10,0,02:00:00:00:00:02,-61,36,5180,3,4,4,1c,54657374" % TWO
            if kind == "W" else "R,%s,@B,10,0,02:00:00:00:00:02,0,-61,01,,54657374" % TWO).encode()
    wire = b"@" + body + b"*%02X\n" % esp32.xor(body)
    hub._take(wire[:30], clock())
    manager.detach(owner)
    seen = []
    manager.attach(object(), lambda records, adapter: seen.extend(records), seen.extend)
    hub._take(wire[30:], clock())
    air._flush()
    assert seen == [] and air._wifi == [] and air._ble == []
