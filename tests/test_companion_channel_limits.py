"""Companion fallback and shared ownership use one verified firmware channel scope."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from quartermaster.nodes import companion_channels, esp32, scout_companion
from quartermaster.nodes.shared_channels import frequency
from quartermaster.radio import planner
from tests import test_scout_companion_integration
from tests.test_node_channel_shares import rig
from tests.test_nodes import ONE, TWO, node_cfg
from tests.test_scout_companion_integration import pump
from tests.test_shared_node_integration import ALL_WIFI, adapter
from tests.test_shared_scan import Harness, INTERNAL, assert_partition


companion = test_scout_companion_integration.companion
FIRMWARE_MASKS = json.loads((Path(__file__).parent / "fixtures" / "companion_6ba_country_masks.json").read_text())["country_masks"]


def strict_firmware(device):
    """The real firmware rejects any specific PLAN bit outside its country mask."""
    original, requests = device._plan, []

    def plan(args):
        requests.append(tuple(args))
        limits = FIRMWARE_MASKS.get(args[1])
        if limits is None or (int(args[2], 16) & ~1 & ~limits[0]) or (int(args[3], 16) & ~1 & ~limits[1]):
            return "country"
        return original(args)

    device._plan = plan
    return requests


def connected(companion, *, country="US", band="auto", ble=False):
    clock, device, _, _, connector = companion
    cfg = node_cfg(TWO, ble=ble)
    cfg["country"] = country
    cfg["nodes"][0]["wifi_band"] = band
    manager = esp32.NodeManager(cfg, allow_scout=True, threads=False, clock=clock)
    manager.connect_scout(connector)
    return manager, clock, device


@pytest.mark.parametrize("country", planner.COUNTRIES)
@pytest.mark.parametrize("band", ("auto", "2.4", "5"))
def test_initial_plan_and_shared_eligibility_use_same_country_scope(companion, country, band):
    manager, clock, device = connected(companion, country=country, band=band, ble=True)
    strict_firmware(device)
    before = deepcopy(manager.configured)
    owner = object()
    manager.attach(owner, lambda *_: None)
    pump(manager, clock)
    expected = {item for item in companion_channels.channels(country) if band == "auto" or item[0] == band}
    assert set(planner.share_of(manager.plans[TWO])) == expected
    assert manager.plans[TWO].ble
    row = manager.channel_participants(owner)[0]
    assert set(row["legal_frequencies"]) == {frequency(item) for item in expected}
    assert row["operational_claim"]
    assert set(row["frequencies"]) == set(row["legal_frequencies"])
    assert manager.configured == before
    manager.detach(owner)
    manager.disconnect_scout()


def test_us_first_plan_is_accepted_and_does_not_churn_on_replanning(companion):
    manager, clock, device = connected(companion, band="5")
    requests = strict_firmware(device)
    owner = object()
    manager.attach(owner, lambda *_: None)
    pump(manager, clock)
    assert requests and requests[0][2:4] == ("0001", "3fffffe")
    assert manager.active_count(owner) == 1 and TWO not in manager.refused
    previous, count = manager.plans[TWO], len(requests)
    for _ in range(3):
        manager._key = None
        manager._replan()
        pump(manager, clock, 2)
    assert manager.plans[TWO] is previous
    assert len(requests) == count
    manager.detach(owner)
    manager.disconnect_scout()


def test_shared_plan_cannot_reintroduce_unsupported_channels_and_expiry_stays_safe(companion):
    manager, clock, device = connected(companion, band="5")
    strict_firmware(device)
    owner = object()
    manager.attach(owner, lambda *_: None)
    pump(manager, clock)
    row = manager.channel_participants(owner)[0]
    key, full = row["participant_id"], set(row["frequencies"])
    ticket = manager.begin_channel_shares(owner)
    assert not manager.stage_channel_shares(ticket, {key: (5865,)}, 1)
    assert not manager.stage_channel_shares(ticket, {key: (5885,)}, 1)
    assert manager.stage_channel_shares(ticket, {key: (5180,)}, 1)
    assert manager.commit_channel_shares(ticket, 1, full - {5180})
    pump(manager, clock)
    assert manager.channel_participants(owner)[0]["operational_claim"]
    assert manager.release_channel_shares(ticket)
    pump(manager, clock)
    assert set(manager.channel_participants(owner)[0]["frequencies"]) == full
    assert manager.active_count(owner) == 1 and TWO not in manager.refused
    manager.detach(owner)
    manager.disconnect_scout()


@pytest.mark.parametrize("fault", ("missing", "source", "factory", "firmware", "approval", "identity"))
def test_unknown_or_changed_companion_contract_never_inherits_generic_c5_channels(companion, fault):
    manager, clock, _ = connected(companion)
    owner = object()
    manager.attach(owner, lambda *_: None)
    pump(manager, clock)
    ticket = manager.begin_channel_shares(owner)
    link = manager.links[TWO]
    if fault == "missing":
        del link.companion_profile
    elif fault == "source":
        link.companion_profile = replace(link.companion_profile, source_commit="0" * 40)
    elif fault == "factory":
        link.companion_profile = replace(link.companion_profile, expected_factory_id=ONE)
    elif fault == "firmware":
        link.hello["firmware"] = "0.4.0"
    elif fault == "approval":
        link.companion_profile = replace(link.companion_profile, accepted=False)
    else:
        link.identity["factory"] = ONE
    manager._replan()
    assert not manager.supported(TWO)
    assert manager._error(TWO) == esp32.IDENTITY_REVIEW
    assert TWO not in manager.plans
    assert manager.channel_participants(owner) == ()
    assert not manager.renew_channel_shares(ticket)
    assert companion_channels.scope(link, "US") == frozenset()
    manager.detach(owner)
    manager.disconnect_scout()


@pytest.mark.parametrize("transport,air", (("", False), ("scout-gpio-poll-v2", False),
                                         (scout_companion.TRANSPORT, True)))
def test_regular_native_flow_and_relayed_children_do_not_get_hub_firmware_limits(transport, air):
    manager, owner, _ = rig(TWO)
    link = manager.links[TWO]
    before = manager.plans[TWO]
    link.transport, link.AIR = transport, air
    assert companion_channels.scope(link, "US") is None
    assert ("5", 173) in planner.share_of(before) and ("5", 177) in planner.share_of(before)
    assert {5865, 5885} <= manager._shared_channels.legal(link).keys()
    manager._key = None
    manager._replan()
    assert manager.plans[TWO] == before
    manager.detach(owner)


def test_two_usb_adapters_keep_upper_channels_when_companion_is_constrained(companion):
    manager, clock, device = connected(companion, band="5")
    strict_firmware(device)
    before, gps = deepcopy(manager.configured), (manager.gps_source, manager.top_real, manager.top_reserved)
    owner = object()
    manager.attach(owner, lambda *_: None)
    internal = dict(INTERNAL, freqs=[value for value in ALL_WIFI if value < 2500])
    host = Harness([internal, adapter(1), adapter(2)], nodes=manager, owner=owner)
    try:
        for _ in range(100):
            pump(manager, clock, 10)
            host.now = clock()
            host.cycle()
            host.subject._tick()
            if host.subject.status["state"] == "active":
                break
        assert_partition(host.subject, ALL_WIFI)
        row = manager.channel_participants(owner)[0]
        assert row["operational_claim"] and row["share_phase"] == "committed"
        assert not {5865, 5885} & set(row["legal_frequencies"])
        assert {5865, 5885} <= {value for member in host.subject.members.values() for value in member.current}
        assert TWO not in manager.refused
        assert manager.configured == before
        assert (manager.gps_source, manager.top_real, manager.top_reserved) == gps
    finally:
        host.finish()
        manager.detach(owner)
        manager.disconnect_scout()
