"""A companion policy must never replace its proven full-band USB anchor."""

from copy import deepcopy
import threading

import pytest

from quartermaster.radio import coordinated_scan, managed_scan, selected_scan
from tests.test_popular_scan_runtime import History
from tests.test_scan_roles import INTERNAL, USB, OTHER
from tests.test_selected_scan import Proxy, SelectedHelper


def controller(tmp_path, **options):
    defaults = dict(history_factory=History, connect=lambda: (SelectedHelper(), "", ""))
    defaults.update(options)
    return coordinated_scan.Coordinated({"wifi_channel_priority": "coordinated"}, tmp_path, **defaults)


def complete(adapters, outcome="completed", duration=10.0):
    for adapter in adapters:
        callback = adapter.get("scan_observer")
        if callback:
            callback(adapter, outcome, duration)


def ready(subject, radios=None):
    radios = [INTERNAL, USB, OTHER] if radios is None else radios
    complete(subject.attach(radios))
    subject.attach(radios)
    worker = subject.popular.worker
    if worker is not None:
        worker.join(2)
        assert not worker.is_alive()
    return subject.attach(radios)


def prepare(subject, result, **options):
    defaults = dict(held=lambda _: True, connect=lambda: (SelectedHelper(), "", ""), proxy=Proxy)
    defaults.update(options)
    selections = selected_scan.Selections(**defaults)
    attached = selections.attach(result)
    subject.observe(attached)
    adapter = next(a for a in attached if "scan_selection" in a)
    plan = adapter["scan_plan"]
    return selections, adapter, plan, plan.prepare(adapter, threading.Event())


def cleanup(subject, selections=None):
    subject.close()
    if selections is not None:
        selections.close()
        for plan in selections.plans.values():
            worker = getattr(plan, "cleanup", None)
            if worker is not None:
                worker.join(2)


@pytest.mark.parametrize("value", [None, "auto", "popular"])
def test_disabled_path_does_not_touch_sources_history_or_helper(tmp_path, value):
    def forbidden(*args, **kwargs):
        pytest.fail("disabled coordination must do no work")
    subject = coordinated_scan.Coordinated({"wifi_channel_priority": value}, tmp_path,
        history_factory=forbidden, connect=forbidden)
    radios = [INTERNAL, USB, OTHER]
    assert subject.attach(radios) is radios
    assert subject.status["state"] == "off"
    subject.close()


@pytest.mark.parametrize("key,value", [("deep_scan", True), ("deep_scan", "debug"),
                                      ("direct_scan", True), ("radio_tuning", True)])
def test_incompatible_modes_do_not_start_history_or_acquire(tmp_path, key, value):
    subject = coordinated_scan.Coordinated({"wifi_channel_priority": "coordinated", key: value}, tmp_path,
        history_factory=lambda *a, **k: pytest.fail("incompatible mode"))
    radios = [USB, OTHER]
    assert subject.attach(radios) is radios
    assert subject.status["state"] == "incompatible"


def test_single_usb_never_credits_internal_or_scout_as_full_anchor(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail("one USB cannot coordinate"))
    scout = dict(INTERNAL, interface="scout", external=False, bands=["5"], freqs=[5180, 5260])
    result = ready(subject, [INTERNAL, USB, scout])
    assert all("scan_selection" not in a for a in result)
    assert result[0] is INTERNAL and result[2] is scout
    assert subject.status["reason"] == subject.WAIT_RADIOS
    subject.close()


def test_two_usb_need_completed_scans_before_any_discovery(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail("no completed scan proof"))
    radios = [USB, OTHER]
    for outcome in ("unverified", "partial", "error", "cancelled"):
        complete(subject.attach(radios), outcome)
        assert all("scan_selection" not in a for a in subject.attach(radios))
    assert subject.status["reason"] == subject.WAIT_SCANS
    subject.close()


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), -1, True, "10"])
def test_invalid_scan_receipt_cannot_establish_anchor(tmp_path, duration):
    subject = controller(tmp_path, connect=lambda: pytest.fail("invalid scan proof"))
    complete(subject.attach([USB, OTHER]), duration=duration)
    assert not subject.assigned
    assert all("scan_selection" not in a for a in subject.attach([USB, OTHER]))
    subject.close()


def test_anchor_stays_ordinary_and_companion_keeps_periodic_full_scans(tmp_path):
    subject = controller(tmp_path)
    before = deepcopy([INTERNAL, USB, OTHER])
    result = ready(subject)
    assert result[0] is INTERNAL
    assert "scan_selection" not in result[1]
    assert result[2]["channel_priority"] == "popular"
    assert subject.status["anchor_interface"] == USB["interface"]
    assert [INTERNAL, USB, OTHER] == before
    selections, adapter, plan, full = prepare(subject, result)
    assert full["scan_freqs"] == OTHER["freqs"]
    assert full["scan_policy"] == "popular-full"
    plan.succeeded(full)
    for expected in ("popular-priority", "popular-priority", "popular-full"):
        sweep = plan.prepare(adapter, threading.Event())
        assert sweep["scan_policy"] == expected
        plan.succeeded(sweep)
    assert plan.proxy.calls == ["open"]
    cleanup(subject, selections)


def test_anchor_must_cover_every_companion_frequency_not_just_popular_ones(tmp_path):
    narrow = dict(USB, bands=["2.4", "5"], freqs=[2412, 5180, 5260])
    subject = controller(tmp_path)
    result = ready(subject, [narrow, OTHER])
    assert subject.status["anchor_interface"] == OTHER["interface"]
    assert result[0]["channel_priority"] == "popular"
    assert "scan_selection" not in result[1]
    assert subject.status["policy"] == "coordinated"
    subject.close()


def test_complementary_but_noncovering_radios_stay_ordinary(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail("no full-band anchor"))
    first = dict(USB, bands=["2.4", "5"], freqs=[2412, 5180, 5260])
    second = dict(OTHER, bands=["5", "6"], freqs=[5180, 5955, 6115])
    result = ready(subject, [first, second])
    assert all("scan_selection" not in a for a in result)
    assert subject.status["reason"] == subject.WAIT_RADIOS
    subject.close()


@pytest.mark.parametrize("changes", [{"scan_selection": ["5", "6"]}, {"identity_ambiguous": True},
    {"scan_error": "blocked"}, {"type": "803"}, {"connected": True}, {"default_route": True},
    {"scan_policy": "auto-highband"}, {"scan_freqs": [5180]}, {"scan_freqs": []}, {"radio_id": "invalid"}])
def test_explicit_or_ineligible_second_radio_never_gets_reassigned(tmp_path, changes):
    subject = controller(tmp_path, connect=lambda: pytest.fail("ineligible pair"))
    other = dict(OTHER, **changes)
    result = ready(subject, [USB, other])
    assert result[1] is other
    assert "channel_priority" not in result[0]
    subject.close()


@pytest.mark.parametrize("duplicate", [dict(OTHER, radio_id=USB["radio_id"]),
                                     dict(OTHER, phy=USB["phy"]), dict(OTHER, interface=USB["interface"])])
def test_duplicate_identity_phy_or_interface_cannot_be_two_participants(tmp_path, duplicate):
    subject = controller(tmp_path, connect=lambda: pytest.fail("ambiguous pair"))
    assert all("scan_selection" not in a for a in ready(subject, [USB, duplicate]))
    subject.close()


def test_hotplug_before_assignment_requires_fresh_generation_receipts(tmp_path):
    subject = controller(tmp_path)
    old = subject.attach([USB])
    current = subject.attach([USB, OTHER])
    complete(old)
    complete([current[1]])
    assert not subject.attach([USB, OTHER])[1].get("channel_priority")
    complete([current[0]])
    result = ready(subject, [USB, OTHER])
    assert result[1]["channel_priority"] == "popular"
    subject.close()


def test_reused_name_cannot_credit_old_worker_result(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail("late callback"))
    old = subject.attach([USB, OTHER])
    replacement = dict(USB, radio_id="wifi:" + "c" * 32, ifindex=9)
    new = subject.attach([replacement, OTHER])
    complete(old)
    complete([new[1]])
    assert all("scan_selection" not in a for a in subject.attach([replacement, OTHER]))
    subject.close()


def test_callback_uses_pinned_effective_adapter_and_ignores_replacement(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail("wrong identity"))
    attached = subject.attach([USB, OTHER])
    attached[0]["scan_observer"](OTHER, "completed", 10)
    complete([attached[1]])
    assert all("scan_selection" not in a for a in subject.attach([USB, OTHER]))
    subject.close()


def test_expired_anchor_is_checked_at_sweep_boundary_without_refresh(tmp_path):
    now = [0.0]
    subject = controller(tmp_path, clock=lambda: now[0])
    result = ready(subject)
    selections, adapter, plan, full = prepare(subject, result, clock=lambda: now[0])
    plan.succeeded(full)
    proxy = plan.proxy
    now[0] = subject.FRESH_SECONDS + 1
    fallback = plan.prepare(adapter, threading.Event())
    assert "scan_selection" not in fallback and "scan_freqs" not in fallback
    assert proxy.state == "restored" and proxy.calls == ["open", "close"]
    assert subject.retired
    complete(result)
    assert all("scan_selection" not in a for a in subject.attach([INTERNAL, USB, OTHER]))
    cleanup(subject, selections)


def test_failed_anchor_restoration_pending_never_falls_back_to_nm(tmp_path):
    subject = controller(tmp_path)
    result = ready(subject)
    selections, adapter, plan, full = prepare(subject, result)
    plan.succeeded(full)
    plan.proxy.recovery_ok = False
    complete([result[1]], "error")
    with pytest.raises(managed_scan.Pending, match="restoration pending"):
        plan.prepare(adapter, threading.Event())
    assert subject.retired and plan.proxy.state == "pending"
    shielded = subject.attach([USB, OTHER])
    assert "scan_selection" not in shielded[0]
    assert shielded[1]["priority_retiring"]
    assert shielded[1]["scan_error"]
    assert subject.status["state"] == "pending"
    assert subject.status["reason"] == "USB scan ownership restoration pending"
    assert subject.status["ordinary_restored"] is False
    plan.proxy.recovery_ok = True
    cleanup(subject, selections)


@pytest.mark.parametrize("change", ["remove", "capability", "identity", "ifindex", "explicit"])
def test_changed_active_anchor_retires_without_migrating_companion(tmp_path, change):
    subject = controller(tmp_path)
    result = ready(subject)
    selections, adapter, plan, _ = prepare(subject, result)
    anchor = {"capability": dict(USB, freqs=[2412, 5180]),
              "identity": dict(USB, radio_id="wifi:" + "c" * 32),
              "ifindex": dict(USB, ifindex=55),
              "explicit": dict(USB, scan_selection=["5"])}.get(change, USB)
    radios = [OTHER] if change == "remove" else [anchor, OTHER]
    subject.attach(radios)
    worker = getattr(plan, "cleanup", None)
    if worker:
        worker.join(2)
    restored = subject.attach(radios)
    assert subject.retired
    assert all(a.get("channel_priority") != "popular" for a in restored)
    assert all(a.get("channel_priority") != "popular" for a in subject.attach([USB, OTHER]))
    cleanup(subject, selections)


def test_third_radio_hotplug_keeps_pair_and_leaves_new_radio_ordinary(tmp_path):
    subject = controller(tmp_path)
    ready(subject)
    third = dict(OTHER, interface="wlan3", phy="phy3", radio_id="wifi:" + "c" * 32)
    result = subject.attach([third, OTHER, USB])
    assert "scan_selection" not in result[0]
    assert result[1]["channel_priority"] == "popular"
    assert "scan_selection" not in result[2]
    assert not subject.retired
    subject.close()


def test_failed_owned_sweep_latches_original_failure_and_does_not_retry_elsewhere(tmp_path):
    subject = controller(tmp_path)
    result = ready(subject)
    selections, adapter, plan, full = prepare(subject, result)
    plan.failed(full, RuntimeError("device busy"))
    subject.observe([adapter])
    result = subject.attach([USB, OTHER])
    assert subject.retired
    assert all("scan_selection" not in a for a in result)
    assert plan.proxy.calls == ["open", "close"]
    assert subject.status["state"] == "failed"
    assert subject.status["ordinary_restored"] is True
    cleanup(subject, selections)


def test_close_during_discovery_ignores_late_callback_and_cannot_assign(tmp_path):
    entered, released = threading.Event(), threading.Event()
    def connect():
        entered.set()
        assert released.wait(2)
        return SelectedHelper(), "", ""
    subject = controller(tmp_path, connect=connect)
    sources = subject.attach([USB, OTHER])
    complete(sources)
    subject.attach([USB, OTHER])
    assert entered.wait(1)
    subject.close()
    complete(sources)
    released.set()
    subject.popular.worker.join(2)
    assert subject.popular.chosen is None
    assert subject.attach([USB, OTHER]) == [USB, OTHER]
    assert subject.status["state"] == "stopped"


def test_concurrent_old_generation_callbacks_cannot_credit_new_pair(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail("stale parallel proof"))
    old = subject.attach([USB, OTHER])
    entered, released = threading.Event(), threading.Event()
    def delayed():
        entered.set()
        assert released.wait(2)
        complete(old)
    worker = threading.Thread(target=delayed)
    worker.start()
    assert entered.wait(1)
    subject.attach([USB])
    subject.attach([USB, OTHER])
    released.set()
    worker.join(2)
    assert not worker.is_alive()
    assert subject.proofs == {}
    assert all("scan_selection" not in a for a in subject.attach([USB, OTHER]))
    subject.close()


def test_large_inventory_cannot_expand_runtime_state(tmp_path):
    subject = controller(tmp_path, connect=lambda: pytest.fail("oversized inventory"))
    radios = [dict(USB, interface="wlan" + str(i), phy="phy" + str(i), radio_id="wifi:" + ("%032x" % i))
              for i in range(subject.MAX_RADIOS + 1)]
    assert subject.attach(radios) == radios
    assert subject.topology == () and subject.proofs == {}
    subject.close()


def test_late_observe_after_close_rejects_only_this_controllers_new_plan(tmp_path):
    subject = controller(tmp_path)
    decorated = ready(subject)
    subject.close()
    selections = selected_scan.Selections(held=lambda _: True,
        connect=lambda: (SelectedHelper(), "", ""), proxy=Proxy)
    attached = selections.attach(decorated)
    plan = attached[2]["scan_plan"]
    assert not plan.closed
    subject.observe(attached)
    assert plan.closed and subject.popular.plan is None
    cleanup(subject, selections)


def test_unfinished_preflight_is_not_reported_as_restored_merely_without_proxy(tmp_path):
    subject = controller(tmp_path)
    decorated = ready(subject)
    selections = selected_scan.Selections(held=lambda _: True,
        connect=lambda: (SelectedHelper(), "", ""), proxy=Proxy)
    attached = selections.attach(decorated)
    subject.observe(attached)
    plan = attached[2]["scan_plan"]
    assert plan.proxy is None
    complete([decorated[1]], "error")
    assert subject.status["ordinary_restored"] is False
    assert subject.status["state"] == "pending"
    subject.attach([INTERNAL, USB, OTHER])
    assert plan.closed
    assert subject.status["ordinary_restored"] is True
    assert subject.status["state"] == "failed"
    cleanup(subject, selections)
