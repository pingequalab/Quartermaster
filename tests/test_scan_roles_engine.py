"""The retired high-band experiment stays off while shared Auto preserves capabilities."""

from copy import deepcopy
from types import SimpleNamespace
import threading

import pytest

from quartermaster.modes import engine
from quartermaster.radio import scan_roles
from tests.test_scan_roles import INTERNAL, USB, OTHER


def mode(**changes):
    args = dict(display_profile="cardputer", lora_only=False, cfg={}, _scan_roles=None, guard=None,
                adapters=[INTERNAL, USB, OTHER], _unparked=lambda adapters: adapters,
                _scan_policy_lock=threading.Lock(), _stop=threading.Event(), _popular_channels=None,
                _usb_connection_status=lambda: {"wlan1": "held", "wlan2": "already-blocked"})
    args.update(changes)
    return SimpleNamespace(**args)


@pytest.mark.parametrize("changes", [
    {"display_profile": "waveshare-1.44"}, {"display_profile": "waveshare-1.3"},
    {"display_profile": "desktop"}, {"lora_only": True},
    {"cfg": {"deep_scan": True}}, {"cfg": {"deep_scan": "debug"}},
    {"cfg": {"direct_scan": True}}, {"cfg": {"radio_tuning": True}},
    {"cfg": {"wifi_bands": "5+6"}},
])
def test_other_profiles_explicit_modes_and_global_band_choices_are_untouched(changes, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("automatic role must not start here")
    monkeypatch.setattr(scan_roles, "Roles", never)
    subject = mode(**changes)
    before = deepcopy(subject.cfg)
    assert engine.Wardrive._automatic_roles(subject, subject.adapters) is subject.adapters
    assert subject.cfg == before and subject._scan_roles is None


def test_default_auto_never_acquires_a_high_band_role_or_changes_existing_settings(monkeypatch):
    cfg = {"deep_scan": False, "direct_scan": False, "radio_tuning": False, "wifi_bands": "all",
           "wifi_pause": 0.0, "scout_scan_band": "5", "scout_role": "scanner", "gps_source": "auto",
           "drive_alert_volume": "high", "ble_source": "auto"}
    before = deepcopy(cfg)
    def forbidden(*args, **kwargs):
        pytest.fail("Auto must not create an automatic restricted-band plan")
    monkeypatch.setattr(scan_roles, "Roles", forbidden)
    subject = mode(cfg=cfg)
    assert engine.Wardrive._automatic_roles(subject, subject.adapters) is subject.adapters
    assert cfg == before and subject._scan_roles is None


@pytest.mark.parametrize("selected", ["internal", "external", ["wlan1", "wlan2"]])
def test_explicit_radio_selection_is_respected_before_allocation(selected):
    subject = mode(cfg={"wifi_adapters": selected})
    chosen = engine.Wardrive._chosen_adapters(subject)
    result = engine.Wardrive._automatic_roles(subject, chosen)
    assert result == chosen
    assert not any("scan_freqs" in a or "helper" in a for a in result)
    if selected == "internal":
        assert chosen == [INTERNAL]
    else:
        assert chosen == [USB, OTHER]


def test_disabled_internal_never_supplies_an_assumed_24_ghz_keeper():
    internal = dict(INTERNAL, radio_id="wifi:" + "3" * 32)
    subject = mode(adapters=[internal, USB, OTHER], cfg={"radio_assignments": {
        internal["radio_id"]: {"mode": "off"}}})
    chosen = engine.Wardrive._chosen_adapters(subject)
    assert engine.Wardrive._automatic_roles(subject, chosen) == [USB, OTHER]


@pytest.mark.parametrize("initial_usb_count", [1, 2])
def test_auto_startup_and_hotplug_share_without_rewriting_capabilities(tmp_path, monkeypatch, initial_usb_count):
    from tests.fakes import QuietFleet

    attached = [INTERNAL, USB, OTHER][:1 + initial_usb_count]
    recoveries = []
    class Recovery:
        status = "clear"
        closed = False
        def __init__(self, **kwargs):
            recoveries.append(self)
        def blocked(self, adapter):
            return False
        def close(self):
            self.closed = True
    def forbidden(*args, **kwargs):
        pytest.fail("Auto must never discover or lease a high-band scanner")
    monkeypatch.setattr(scan_roles, "Roles", forbidden)
    monkeypatch.setattr(engine.selected_scan, "RecoveryGroup", Recovery)
    monkeypatch.setattr(engine.hardware, "wifi_adapters", lambda: deepcopy(attached))
    monkeypatch.setattr(engine.Wardrive, "_housekeeping", lambda self: None)
    cfg = {"ble": False, "adsb": False, "deep_scan": False, "direct_scan": False,
           "radio_tuning": False, "wifi_bands": "all", "scout_scan_band": "5", "gps_source": "auto"}
    saved = deepcopy(cfg)
    drive = engine.Wardrive(cfg, SimpleNamespace(snapshot=lambda: {}), root=tmp_path,
                           adapters=None, fleet=QuietFleet)

    def unchanged():
        # Scheduling metadata may change, but discovery capabilities and saved
        # choices must not be rewritten to make a restricted share look native.
        assert len(drive.fleet.adapters) == len(attached)
        for actual, discovered in zip(drive.fleet.adapters, attached):
            assert {key: actual[key] for key in discovered} == discovered
            if actual["external"]:
                assert actual["shared_scan"] is True
                assert actual["scan_plan"].shared_scan_owner is True
            else:
                assert callable(actual["scan_observer"])
        assert not any(any(key in radio for key in ("scan_freqs", "scan_bands", "helper"))
                       for radio in drive.fleet.adapters)
        assert all(radio["bands"] == ["2.4", "5", "6"] for radio in drive.fleet.adapters if radio["external"])
        assert drive._scan_roles is None and drive.cfg == saved

    try:
        drive.start()
        unchanged()
        coordinator = drive._popular_channels
        assert isinstance(coordinator, engine.shared_scan.Shared) and coordinator.visit_mode == "auto"
        assert recoveries and drive._usb_connections is not None
        for radios in ([INTERNAL, USB, OTHER], [INTERNAL, OTHER], [INTERNAL, USB, OTHER]):
            attached[:] = radios
            drive._follow_adapters()
            unchanged()
            assert drive._popular_channels is coordinator
    finally:
        drive.stop()
        drive.wifi_names.close(timeout=2.0)
    assert recoveries[0].closed, "legacy ownership recovery must still receive cleanup"
    assert coordinator.closed, "the activity's shared owner must also receive cleanup"


def test_auto_passthrough_does_not_rewrite_an_independently_selected_plan():
    plan = object()
    selected = dict(USB, scan_selection=["5", "6"], scan_selection_mode="5+6", scan_plan=plan)
    chosen = [INTERNAL, selected, OTHER]
    subject = mode()
    assert engine.Wardrive._automatic_roles(subject, chosen) is chosen
    assert chosen[1]["scan_plan"] is plan and chosen[1]["scan_selection"] == ["5", "6"]
    assert chosen[1]["bands"] == ["2.4", "5", "6"] and "scan_freqs" not in chosen[1]


@pytest.mark.parametrize("bands,frequencies", [(["5"], [5180, 5260]), (["6"], [5955, 6115]),
                                              (["5", "6"], [5180, 5260, 5955, 6115])])
def test_explicit_subset_keeps_its_own_dispatch_and_cleanup_after_auto_restore(monkeypatch, bands, frequencies):
    import threading
    from tests.test_selected_scan import SelectedHelper, Proxy, selected

    real_selections = engine.selected_scan.Selections
    monkeypatch.setattr(engine.selected_scan, "Selections", lambda held: real_selections(
        held=held, connect=lambda: (SelectedHelper(), "ready", ""), proxy=Proxy))
    chosen = [INTERNAL, selected(USB, bands), OTHER]
    saved = deepcopy(chosen)
    subject = mode(_selected_scans=None)
    ordinary = engine.Wardrive._automatic_roles(subject, chosen)
    assert ordinary is chosen and subject._scan_roles is None
    result = engine.Wardrive._selected_roles(subject, ordinary)
    plan = result[1]["scan_plan"]
    try:
        ready = plan.prepare(result[1], threading.Event())
        assert ready["scan_policy"] == "selected-bands" and ready["scan_bands"] == bands
        assert ready["scan_freqs"] == frequencies and plan.proxy.state == "ready"
        assert result[0] is INTERNAL and result[2] is OTHER and chosen == saved
        assert len(subject._selected_scans.plans) == 1
    finally:
        subject._selected_scans.close()
        if plan.cleanup is not None:
            plan.cleanup.join(timeout=2.0)
    assert plan.proxy.state == "restored", "explicit selection must retain ownership cleanup"
