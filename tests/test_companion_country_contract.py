"""Country limits checked against a pinned firmware table, not an accepting fake.

The fixture records the MIT-licensed Companion radio_core.cpp table at the
approved source revision. Refresh it from that exact source when reviewing a
firmware update; do not derive expected values from the host implementation.
Physical compatibility and protocol dispatch have separate integration checks.
"""

import json
from pathlib import Path

import pytest

from quartermaster.nodes import companion_channels, scout_companion
from quartermaster.radio import planner


FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "companion_6ba_country_masks.json").read_text())
MASKS = FIXTURE["country_masks"]


def firmware_channels(country):
    low, high = MASKS[country]
    return {(band, channel) for band, channel, bit in (
        *(("2.4", channel, channel) for channel in range(1, 15)),
        *(("5", channel, bit) for bit, channel in enumerate(FIXTURE["ghz5_bit_channels"], 1)),
    ) if (low if band == "2.4" else high) & (1 << bit)}


def test_fixture_is_pinned_to_the_approved_firmware_country_table():
    assert FIXTURE["source"]["commit"] == scout_companion.SOURCE_COMMIT
    assert FIXTURE["source"]["sha256"] == "3de55d4a05cc58b744e0833f2a98ebcb4642adc027ec85f9f8759c1540d6f0b8"
    assert len(MASKS) == 45
    assert set(MASKS) == set(planner.COUNTRIES)
    assert tuple(FIXTURE["ghz5_bit_channels"]) == planner.GHZ5


@pytest.mark.parametrize("country", sorted(MASKS))
def test_country_intersection_keeps_every_mutually_supported_channel(country):
    expected = set(planner.channels(country)) & firmware_channels(country)
    assert companion_channels.channels(country) == expected
    # The host does not offer channel 14, even where the firmware permits it.
    assert ("2.4", 14) not in companion_channels.channels(country)


@pytest.mark.parametrize("country", sorted(MASKS))
@pytest.mark.parametrize("bands", (frozenset(), frozenset({"2.4"}), frozenset({"5"}), frozenset({"2.4", "5"})))
def test_enabled_band_plan_never_requests_a_firmware_rejected_channel(country, bands):
    selected = {item for item in companion_channels.channels(country) if item[0] in bands}
    low, high = planner.bitmaps(selected)
    allowed_low, allowed_high = MASKS[country]
    # Explicit nonempty masks must survive firmware filtering unchanged.
    # Empty bands use bit zero, never zero's full-country wildcard semantics.
    assert low == 1 if not any(band == "2.4" for band, _ in selected) else low & allowed_low == low
    assert high == 1 if not any(band == "5" for band, _ in selected) else high & allowed_high == high
    plan = planner.Plan(7, country, low, high, *planner.TIMES, False)
    assert set(planner.share_of(plan)) == selected


def test_companion_limits_do_not_replace_the_generic_country_policy():
    assert {("5", 173), ("5", 177)} <= set(planner.channels("US"))
    assert not {("5", 173), ("5", 177)} & companion_channels.channels("US")
    assert {("2.4", 12), ("2.4", 13)} <= set(planner.channels("CA"))
    assert not {("2.4", 12), ("2.4", 13)} & companion_channels.channels("CA")
    assert ("5", 149) in planner.channels("GB")
    assert ("5", 149) not in companion_channels.channels("GB")
    assert ("5", 100) in planner.channels("IN")
    assert ("5", 100) not in companion_channels.channels("IN")


def test_unknown_country_uses_only_the_existing_world_fallback():
    assert companion_channels.channels("ZZ") == companion_channels.channels("01")
