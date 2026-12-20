"""Explicit band intent is versioned, capability bounded and independent of other settings."""

from copy import deepcopy

import pytest

from quartermaster.system import config, radio_choices


ID = "wifi:" + "1" * 32
USB = dict(radio_id=ID, interface="wlan1", external=True, label="Tri-band USB",
           bands=["2.4", "5", "6"], freqs=[2412, 5180, 5955])


@pytest.mark.parametrize("mode", radio_choices.BAND_MODES)
def test_new_choices_persist_only_with_explicit_schema_and_leave_other_settings(tmp_path, mode):
    cfg = config.load(tmp_path / "config.json")
    cfg.update(deep_scan=False, scout_scan_band="5", ble_source="internal", wifi_bands="all")
    old = deepcopy(cfg)
    cfg["radio_assignments"] = radio_choices.changed(cfg, USB, mode)
    config.save(cfg, tmp_path / "config.json")
    loaded = config.load(tmp_path / "config.json")
    assert loaded["radio_assignments"][ID] == {
        "mode": mode, "label": USB["label"], "band_schema": 1}
    assert {k: v for k, v in loaded.items() if k != "radio_assignments"} == {
        k: v for k, v in old.items() if k != "radio_assignments"}
    assert radio_choices.choice(loaded, USB) == mode
    loaded["radio_assignments"] = radio_choices.changed(loaded, USB, "auto")
    assert ID not in loaded["radio_assignments"]


@pytest.mark.parametrize("schema", [None, 0, 2, True, "1", 1.0])
def test_retired_or_invalid_version_never_reenables_manual_bands(schema):
    raw = {ID: {"mode": "5+6", "label": "USB", "band_schema": schema}}
    assert radio_choices.entries(raw) == {}


def test_intent_survives_hotplug_and_capability_changes_without_mutating_hardware():
    cfg = {"radio_assignments": radio_choices.changed({}, USB, "5+6")}
    changed = dict(USB, interface="wlan8", bands=["2.4", "5"], freqs=[2412, 5180])
    before = deepcopy(changed)
    picked = radio_choices.wifi_adapters([changed], cfg)[0]
    assert picked["scan_selection"] == ["5", "6"]  # The scan owner must report unavailable 6 GHz.
    assert picked["scan_selection_mode"] == "5+6"
    assert picked["bands"] == ["2.4", "5"] and picked["freqs"] == [2412, 5180]
    assert changed == before and picked is not changed


def test_all_means_current_enabled_capabilities_and_auto_is_untouched():
    cfg = {"radio_assignments": radio_choices.changed({}, USB, "all")}
    changed = dict(USB, freqs=[2412, 5180])
    assert radio_choices.wifi_adapters([changed], cfg)[0]["scan_selection"] == ["2.4", "5"]
    assert radio_choices.wifi_adapters([dict(changed, freqs=[])], cfg)[0]["scan_selection"] == []
    assert radio_choices.wifi_adapters([USB], {})[0] is USB


@pytest.mark.parametrize("radio", [dict(USB, bands=[]), dict(USB, freqs=[]),
                                  dict(USB, bands=["2.4"], freqs=[5955]),
                                  dict(USB, freqs=[True, "5180", -1])])
def test_missing_or_inconsistent_capabilities_do_not_offer_band_controls(radio):
    assert [item[0] for item in radio_choices.wifi_options(radio)] == ["auto", "off"]


def test_connected_internal_radio_never_offers_a_restricted_subset():
    internal = dict(USB, external=False, connected=True)
    assert [item[0] for item in radio_choices.wifi_options(internal)] == ["auto", "all", "off"]
    with pytest.raises(ValueError, match="supported by this adapter"):
        radio_choices.changed({}, internal, "5+6")


def test_a_saved_choice_cannot_follow_an_interface_name_to_another_adapter():
    cfg = {"radio_assignments": radio_choices.changed({}, USB, "5+6")}
    replacement = dict(USB, radio_id="wifi:" + "2" * 32)
    assert radio_choices.choice(cfg, replacement) == "auto"
    assert radio_choices.wifi_adapters([replacement], cfg)[0] is replacement
