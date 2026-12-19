"""Automatic high-band roles must not remove coverage or claim unowned radios."""

from copy import deepcopy

import pytest

from quartermaster.radio import allocation
from quartermaster.system import radio_choices


INTERNAL = dict(interface="wlan7", phy="phy0", external=False, bands=["2.4"], freqs=[2412, 2462],
                radio_id="wifi:" + "0" * 32)
USB = dict(interface="wlan1", phy="phy1", external=True, bands=["2.4", "5", "6"],
           freqs=[2412, 5180, 5745, 5955, 6115], radio_id="wifi:" + "1" * 32)
OTHER = dict(USB, interface="wlan2", phy="phy2", radio_id="wifi:" + "2" * 32)


def report(adapter, **changes):
    return dict(interface=adapter["interface"], phy=adapter["phy"], usb=True,
                ifindex=100 + int(adapter["phy"].removeprefix("phy")),
                connected=False, default_route=False, freqs=list(adapter["freqs"]), **changes)


def test_one_usb_uses_high_bands_and_other_keeps_its_complete_capabilities():
    radios = deepcopy([USB, OTHER, INTERNAL])
    saved = deepcopy(radios)
    role = allocation.candidate(radios, [report(USB), report(OTHER)], enabled=True)
    helper = object()
    selected = [allocation.restricted(a, role, lease_ready=True, helper=helper) for a in radios]
    assert role["interface"] == "wlan1" and role["freqs"] == [5180, 5745, 5955, 6115]
    assert role["phy"] == "phy1" and role["ifindex"] == 101
    assert selected[0]["scan_bands"] == ["5", "6"] and selected[0]["helper"] is helper
    assert selected[0]["bands"] == USB["bands"] and selected[0]["freqs"] == USB["freqs"]
    assert selected[1] is radios[1] and selected[2] is radios[2]
    assert radios == saved


@pytest.mark.parametrize("radios", [[USB], [OTHER], [dict(INTERNAL, bands=[]), USB]])
def test_no_internal_24_keeper_leaves_usb_all_bands(radios):
    assert allocation.candidate(radios, [report(USB), report(OTHER)], enabled=True) is None


def test_one_usb_case_retains_internal_24_and_all_enabled_high_channels():
    role = allocation.candidate([USB, INTERNAL], [report(USB)], enabled=True)
    assert role["freqs"] == [5180, 5745, 5955, 6115]
    assert allocation.restricted(INTERNAL, role, lease_ready=True, helper=object()) is INTERNAL


def test_disabled_or_unselected_internal_is_not_a_keeper():
    radios = radio_choices.wifi_adapters([USB, INTERNAL], {"radio_assignments": {
        INTERNAL["radio_id"]: {"mode": "off"}}})
    assert allocation.candidate(radios, [report(USB)], enabled=True) is None


@pytest.mark.parametrize("change", [{"connected": True}, {"default_route": True}, {"connected": None},
                                    {"phy": "phy9"}, {"usb": False}, {"freqs": [5180, 5745]},
                                    {"freqs": [5955, 6115]}, {"freqs": []}, {"ifindex": None},
                                    {"ifindex": 0}, {"ifindex": -1}, {"ifindex": "101"}, {"ifindex": True}])
def test_fresh_report_must_allow_both_high_bands_on_same_unconnected_radio(change):
    fresh = report(USB)
    fresh.update(change)
    assert allocation.candidate([USB, INTERNAL], [fresh], enabled=True) is None


@pytest.mark.parametrize("change", [{"identity_ambiguous": True}, {"type": "803"}, {"external": False},
                                    {"bands": ["2.4", "5"]}, {"radio_id": ""}, {"phy": ""}])
def test_unsuitable_usb_does_not_get_restricted(change):
    radio = dict(USB, **change)
    assert allocation.candidate([radio, INTERNAL], [report(USB)], enabled=True) is None


def test_fresh_regulatory_limits_are_intersected_with_cached_capabilities():
    fresh = report(USB)
    fresh["freqs"] = [5180, 5955, 5975, True, "6115"]
    role = allocation.candidate([USB, INTERNAL], [fresh], enabled=True)
    assert role["freqs"] == [5180, 5955]


def test_policy_disabled_or_helper_missing_keeps_auto():
    assert allocation.candidate([USB, INTERNAL], [report(USB)], enabled=False) is None
    assert allocation.candidate([USB, INTERNAL], [], enabled=True) is None


def test_stable_previous_choice_survives_reordering_and_interface_renumbering():
    old = allocation.candidate([OTHER, INTERNAL], [report(OTHER)], enabled=True)
    renamed = dict(OTHER, interface="wlan9", phy="phy8")
    role = allocation.candidate([USB, INTERNAL, renamed], [report(renamed), report(USB)],
                                enabled=True, previous=old)
    assert role["radio_id"] == OTHER["radio_id"] and role["interface"] == "wlan9"
    role = allocation.candidate([OTHER, USB, INTERNAL], [report(OTHER), report(USB)], enabled=True,
                                blocked=[OTHER["radio_id"]])
    assert role["radio_id"] == USB["radio_id"]


def test_failed_radio_can_be_blocked_without_losing_ordinary_auto_selection():
    assert allocation.candidate([USB, INTERNAL], [report(USB)], enabled=True, blocked=["wlan1"]) is None
    assert radio_choices.wifi_adapters([USB, INTERNAL], {}) == [USB, INTERNAL]


@pytest.mark.parametrize("duplicate", [dict(USB, interface="wlan8"),
                                      dict(OTHER, phy=USB["phy"])])
def test_two_interfaces_on_one_radio_cannot_hold_conflicting_roles(duplicate):
    assert allocation.candidate([USB, duplicate, INTERNAL], [report(USB), report(duplicate)], enabled=True) is None


@pytest.mark.parametrize("ready,helper", [(False, object()), (True, None)])
def test_proposal_is_not_active_without_lease_and_helper(ready, helper):
    role = allocation.candidate([USB, INTERNAL], [report(USB)], enabled=True)
    assert allocation.restricted(USB, role, lease_ready=ready, helper=helper) is USB


@pytest.mark.parametrize("changed", [{"interface": "wlan9"}, {"phy": "phy9"}, {"radio_id": OTHER["radio_id"]},
                                    {"freqs": [2412, 5180, 5955]}, {"freqs": [5180]}, {"freqs": None},
                                    {"ifindex": None}, {"ifindex": 0}, {"ifindex": True}])
def test_stale_or_invalid_proposal_never_activates(changed):
    role = allocation.candidate([USB, INTERNAL], [report(USB)], enabled=True)
    role.update(changed)
    assert allocation.restricted(USB, role, lease_ready=True, helper=object()) is USB
