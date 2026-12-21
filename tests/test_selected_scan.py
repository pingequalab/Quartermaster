"""Explicit selections never widen or share physical ownership."""

from copy import deepcopy
import threading
import pytest

from quartermaster.radio import helper_client, managed_scan, scan_roles, selected_scan, shared_scan, wifi
from tests.test_scan_roles import INTERNAL, USB, OTHER, Helper, Proxy as AutoProxy


class Proxy(AutoProxy):
    def open(self, *, cancelled=lambda: False):
        if cancelled():
            raise managed_scan.Pending("Wi-Fi scans are stopping")
        super().open()


class SelectedHelper(Helper):
    features = {managed_scan.FEATURE, managed_scan.SELECTED_FEATURE}


def selected(adapter=USB, bands=("5", "6")):
    return dict(adapter, scan_selection=list(bands), scan_selection_mode="+".join(bands))


def make(adapter=None, **options):
    adapter = selected() if adapter is None else adapter
    defaults = dict(connect=lambda: (SelectedHelper(), "ready", ""), proxy=Proxy, held=lambda _: True)
    defaults.update(options)
    return selected_scan.Selection(adapter, **defaults), adapter, threading.Event()


@pytest.mark.parametrize("bands,frequencies", [(["2.4"], [2412]), (["5"], [5180, 5260]),
                                              (["6"], [5955, 6115]), (["5", "6"], [5180, 5260, 5955, 6115]),
                                              (["2.4", "6"], [2412, 5955, 6115])])
def test_owned_request_matches_bands_without_mutating_capabilities(bands, frequencies):
    plan, adapter, halt = make(selected(bands=bands))
    before = deepcopy(adapter)
    result = plan.prepare(adapter, halt)
    assert result["scan_freqs"] == frequencies and result["scan_bands"] == bands
    assert result["scan_policy"] == "selected-bands"
    assert plan.proxy.expected == dict(expected_phy="phy1", expected_ifindex=4, journal_key="a" * 32)
    assert adapter == before
    assert plan.status["state"] == "active" and plan.status["bands"] == bands


@pytest.mark.parametrize("adapter", [dict(INTERNAL, radio_id="wifi:" + "c" * 32), USB])
def test_full_band_selection_preserves_connection_and_needs_no_helper(adapter):
    def forbidden(*a, **kw):
        raise AssertionError("full selection must preserve normal backend")
    plan, adapter, halt = make(selected(adapter, adapter["bands"]), connect=forbidden, proxy=forbidden)
    result = plan.prepare(adapter, halt)
    assert result["scan_policy"] == "selected-all" and "scan_freqs" not in result
    assert "helper" not in result and plan.attempts == 0


def test_capability_shrink_restores_existing_lease_before_ordinary_full_scan():
    plan, adapter, halt = make()
    plan.prepare(adapter, halt)
    proxy = plan.proxy
    changed = dict(adapter, bands=["5", "6"], freqs=[5180, 5260, 5955, 6115])
    result = plan.prepare(changed, halt)
    assert proxy.calls == ["open", "close"] and proxy.state == "restored"
    assert plan.proxy is None and plan.assignment is None
    assert result["scan_policy"] == "selected-all" and result["scan_bands"] == ["5", "6"]
    assert "helper" not in result and "scan_freqs" not in result


def test_capability_shrink_cannot_bypass_pending_lease_restoration():
    now = [0.0]
    plan, adapter, halt = make(clock=lambda: now[0])
    plan.prepare(adapter, halt)
    proxy = plan.proxy
    proxy.recovery_ok = False
    changed = dict(adapter, bands=["5", "6"], freqs=[5180, 5260, 5955, 6115])
    with pytest.raises(managed_scan.Pending, match="restoration pending"):
        plan.prepare(changed, halt)
    assert plan.proxy is proxy and plan.status["bands"] == []
    before = list(proxy.calls)
    now[0] = 1.0
    with pytest.raises(managed_scan.Pending):
        plan.prepare(changed, halt)
    assert proxy.calls == before  # Existing recovery backoff also governs the transition.
    proxy.recovery_ok = True
    now[0] = 5.0
    assert plan.prepare(changed, halt)["scan_policy"] == "selected-all"
    assert plan.proxy is None and proxy.state == "restored"


def test_stop_during_capability_transition_cannot_start_ordinary_scan():
    plan, adapter, halt = make()
    plan.prepare(adapter, halt)
    proxy = plan.proxy
    close = proxy.close
    def stopped(**options):
        halt.set()
        return close(**options)
    proxy.close = stopped
    changed = dict(adapter, bands=["5", "6"], freqs=[5180, 5260, 5955, 6115])
    with pytest.raises(managed_scan.Pending, match="stopping"):
        plan.prepare(changed, halt)
    assert proxy.state == "restored" and plan.proxy is None


def test_explicit_choices_are_not_auto_high_band_candidates():
    full, partial = selected(USB, USB["bands"]), selected(OTHER, ["5"])
    roles = scan_roles.Roles([INTERNAL, full, partial])
    assert roles.attach([INTERNAL, full, partial]) == [INTERNAL, full, partial]
    assert roles.adapters == [INTERNAL] and roles.prepare(full, threading.Event()) is full


@pytest.mark.parametrize("change", [{"identity_ambiguous": True}, {"radio_id": "bad"}, {"bands": ["2.4"]},
                                    {"scan_selection": []}, {"scan_selection": ["60"]}, {"type": "803"},
                                    {"external": False}])
def test_invalid_choices_never_lease_or_fallback(change):
    plan, adapter, halt = make(dict(selected(), **change))
    with pytest.raises(wifi.ScanUnavailable):
        plan.prepare(adapter, halt)
    assert plan.proxy is None


@pytest.mark.parametrize("change", [{"connected": True}, {"default_route": True}, {"phy": "phy9"},
                                    {"ifindex": None}, {"ifindex": True}, {"freqs": [5180]}])
def test_fresh_report_is_checked_before_ownership(change):
    class Changed(SelectedHelper):
        def request(self, *args, **kw):
            reply = super().request(*args, **kw)
            reply["adapters"][0].update(change)
            return reply
    plan, adapter, halt = make(connect=lambda: (Changed(), "ready", ""))
    with pytest.raises(wifi.ScanUnavailable):
        plan.prepare(adapter, halt)
    assert plan.proxy is None and plan.status["bands"] == []


def test_missing_helper_has_bounded_backoff_and_never_uses_ordinary_scans():
    now, calls = [0], []
    def unavailable():
        calls.append(now[0])
        return None, "", ""
    plan, adapter, halt = make(connect=unavailable, clock=lambda: now[0])
    for tick in (0, 1, 2, 5, 6, 10, 20, 100):
        now[0] = tick
        with pytest.raises(wifi.ScanUnavailable):
            plan.prepare(adapter, halt)
    assert calls == [0, 5, 10] and plan.status["state"] == "failed"


def test_waiting_for_autoconnect_guard_never_scans_or_burns_retry_budget():
    plan, adapter, halt = make(held=lambda _: False)
    for _ in range(5):
        with pytest.raises(wifi.ScanUnavailable, match="protection"):
            plan.prepare(adapter, halt)
    assert plan.attempts == 0 and plan.proxy is None


def test_two_selected_adapters_keep_distinct_persistent_leases():
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: (SelectedHelper(), "", ""), proxy=Proxy)
    adapters = plans.attach([INTERNAL, selected(), selected(OTHER, ["6"])])
    assert adapters[0] is INTERNAL
    one, two = [a["scan_plan"].prepare(a, threading.Event()) for a in adapters[1:]]
    assert one["helper"] is not two["helper"]
    assert one["helper"].expected["journal_key"] != two["helper"].expected["journal_key"]
    again = adapters[1]["scan_plan"].prepare(adapters[1], threading.Event())
    assert again["helper"] is one["helper"] and one["helper"].calls == ["open"]
    plans.close()
    for plan in plans.plans.values():
        plan.cleanup.join(2)
        assert plan.proxy.calls == ["open", "close"]


@pytest.mark.parametrize("error", ["device busy (-16)", "no buffer space (-105)", "helper socket lost"])
def test_scan_failure_restores_before_bounded_reacquisition_without_widening(error):
    now = [0]
    plan, adapter, halt = make(clock=lambda: now[0])
    chosen = plan.prepare(adapter, halt)
    proxy = plan.proxy
    plan.failed(chosen, RuntimeError(error))
    assert proxy.calls == ["open", "close"]
    with pytest.raises(wifi.ScanUnavailable):
        plan.prepare(adapter, halt)
    now[0] = 5
    assert plan.prepare(adapter, halt)["scan_bands"] == ["5", "6"]
    assert plan.proxy is not proxy and plan.attempts == 2


def test_unknown_cleanup_never_falls_back_or_acquires_another_lease():
    now = [0]
    plan, adapter, halt = make(clock=lambda: now[0])
    chosen = plan.prepare(adapter, halt)
    proxy = plan.proxy
    proxy.recovery_ok = False
    plan.failed(chosen, RuntimeError("timeout"))
    for tick in (1, 10, 20):
        now[0] = tick
        with pytest.raises(managed_scan.Pending):
            plan.prepare(adapter, halt)
    assert plan.proxy is proxy and plan.attempts == 1


def test_auto_sibling_on_owned_phy_waits_for_release_without_becoming_a_saved_selection():
    entered, release = threading.Event(), threading.Event()
    class WaitingProxy(Proxy):
        def close(self, **options):
            entered.set()
            assert release.wait(5)
            return super().close(**options)
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: (SelectedHelper(), "", ""),
                                    proxy=WaitingProxy)
    adapter = plans.attach([selected()])[0]
    plan = adapter["scan_plan"]
    plan.prepare(adapter, threading.Event())
    proxy = plan.proxy
    sibling = dict(USB, interface="wlan3")
    try:
        shielded = plans.attach([selected(), sibling, OTHER])
        assert entered.wait(2) and plan.closed
        assert shielded[2] is OTHER
        for item in shielded[:2]:
            assert item["scan_plan"] is plan and item["selection_retiring"]
            with pytest.raises(managed_scan.Pending):
                plan.prepare(item, threading.Event())
        ordinary, _ = selected_scan.split(shielded)
        assert ordinary == [OTHER]
        # Creating another selection must retain the pending old owner in bookkeeping.
        plans.attach([*shielded[:2], selected(OTHER, ["5"])])
        assert plan in plans.plans.values()
        plans.close()  # Stop must share the existing cleanup, not start another release.
    finally:
        release.set()
        if plan.cleanup is not None:
            plan.cleanup.join(2)
    assert proxy.calls == ["open", "close"] and proxy.state == "restored"


def test_restored_sibling_decoration_never_becomes_an_explicit_band_choice():
    plan, adapter, halt = make()
    plan.prepare(adapter, halt)
    sibling = dict(USB, interface="wlan3")
    plan.closed = True
    plan.proxy.state = "pending"
    plans = selected_scan.Selections(held=lambda _: True)
    plans.plans[(USB["radio_id"], USB["interface"], USB["phy"])] = plan
    shielded = plans.attach([sibling])[0]
    assert shielded["selection_retiring"] and "scan_selection" in shielded
    plan.proxy.state = "restored"
    restored = plans.attach([shielded])[0]
    assert restored is sibling and "scan_plan" not in restored and "scan_selection" not in restored
    plans.close()


def test_late_scanner_release_after_retirement_cannot_repeat_completed_cleanup():
    plan, adapter, halt = make()
    plan.prepare(adapter, halt)
    proxy = plan.proxy
    plan.close()
    cleanup = plan.cleanup
    cleanup.join(2)
    assert not cleanup.is_alive() and proxy.calls == ["open", "close"]
    # Retirement already finished, but a scanner/stop caller had observed the
    # old pending state before reaching close. Both paths must recheck it.
    plan.release(adapter["interface"])
    plan.close()
    assert plan.cleanup is cleanup and proxy.calls == ["open", "close"]
    assert plan.status["state"] == "stopped"


def test_reused_interface_cannot_reuse_previous_identity_plan():
    plan, adapter, halt = make()
    plan.prepare(adapter, halt)
    for changed in (dict(adapter, phy="phy9"), dict(adapter, radio_id=OTHER["radio_id"])):
        with pytest.raises(wifi.ScanUnavailable, match="changed"):
            plan.prepare(changed, halt)
    assert plan.proxy.calls == ["open"]


def test_close_during_discovery_cannot_start_a_lease():
    entered, released = threading.Event(), threading.Event()
    def connect():
        entered.set()
        assert released.wait(2)
        return SelectedHelper(), "", ""
    plan, adapter, halt = make(connect=connect)
    errors = []
    def run():
        try:
            plan.prepare(adapter, halt)
        except wifi.ScanUnavailable as exc:
            errors.append(str(exc))
    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(1)
    plan.close()
    released.set()
    thread.join(2)
    assert errors and plan.proxy is None


def test_scanner_does_not_try_direct_or_nm_after_selected_helper_failure():
    class Failed(Proxy):
        features = {"scan_freqs"}
        def request(self, *args, **kwargs):
            raise helper_client.HelperError("no buffer space (-105)")
    plan, adapter, _ = make(proxy=Failed)
    scanner = wifi.AdapterScanner(dict(adapter, scan_plan=plan), runner=lambda *a, **k: pytest.fail("ordinary fallback"))
    with pytest.raises(wifi.ScanUnavailable):
        scanner.scan()
    assert scanner.sweeps == 0 and scanner.active_bands == [] and scanner.active_policy == "selected-pending"


def test_duplicate_physical_adapters_fail_before_ownership():
    plans = selected_scan.Selections(held=lambda _: True, connect=lambda: pytest.fail("identity ambiguous"))
    for adapter in plans.attach([selected(), selected(dict(OTHER, phy=USB["phy"]))]):
        with pytest.raises(wifi.ScanUnavailable, match="unique"):
            adapter["scan_plan"].prepare(adapter, threading.Event())


def test_recovery_ignores_many_empty_historical_journals(tmp_path, monkeypatch):
    base = tmp_path / "managed"
    for i in range(40):
        base.with_name(base.name + "-%032x" % i).mkdir()
    monkeypatch.setattr(managed_scan, "recovery_rows", lambda _: [])
    class Empty:
        status = "clear"
        def __init__(self, **kw): pass
        def blocked(self, adapter): return False
    group = selected_scan.RecoveryGroup(directory=base, factory=Empty)
    assert not group.unknown and group.status == "clear" and len(group.items) == 1


def test_recovery_finds_each_outstanding_identity_and_matching_journal(tmp_path, monkeypatch):
    base = tmp_path / "managed"
    keys = ["a" * 32, "b" * 32]
    for key in keys:
        base.with_name(base.name + "-" + key).mkdir()
    monkeypatch.setattr(managed_scan, "recovery_rows", lambda _: [{"iface": "wlan1"}])
    seen = []
    class Pending:
        status = "pending"
        def __init__(self, **kw): seen.append(kw)
        def blocked(self, adapter): return adapter["external"]
    group = selected_scan.RecoveryGroup(directory=base, factory=Pending)
    assert group.status == "pending" and len(group.items) == 3
    assert sorted(row["proxy_factory"]("").journal_key for row in seen[1:]) == keys
    assert not group.blocked(INTERNAL) and group.blocked(USB)


def test_close_after_proxy_creation_prevents_post_cleanup_acquisition():
    entered, released = threading.Event(), threading.Event()
    starts = []
    class Paused(managed_scan.Proxy):
        def open(self, **kwargs):
            entered.set()
            assert released.wait(2)
            return super().open(**kwargs)
        def _start(self):
            starts.append(True)
            raise AssertionError("must not acquire after cleanup")
        def close(self, **kwargs):
            with self.lock:
                self.state = "restored"
                return True
    plan, adapter, halt = make(proxy=Paused)
    errors = []
    def run():
        try:
            plan.prepare(adapter, halt)
        except wifi.ScanUnavailable as exc:
            errors.append(str(exc))
    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(1)
    plan.close()
    plan.cleanup.join(1)
    assert not plan.cleanup.is_alive()
    released.set()
    thread.join(2)
    assert errors and not starts and plan.status["state"] == "stopped"


def test_explicit_proxy_failure_never_claims_it_is_scanning_all_bands(monkeypatch):
    proxy = managed_scan.Proxy("wlan1", journal_key="a" * 32)
    proxy.sock = object()
    monkeypatch.setattr(managed_scan, "_send", lambda *a: None)
    monkeypatch.setattr(managed_scan, "_receive", lambda *a: {"state": "fallback"})
    with pytest.raises(managed_scan.Declined) as error:
        proxy._call({"cmd": "scan", "freqs": [5180]})
    assert "Selected-band" in str(error.value)
    assert "all bands" not in str(error.value) and "Auto" not in str(error.value)


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_mode_lifecycle_preserves_scout_gps_recording_and_restores_selected_radios(tmp_path, monkeypatch, kind):
    from tests.test_startup_lifecycle import make as mode_make, Scout, FIX, recorded, check_released
    from quartermaster.modes import engine
    original = selected_scan.Selections
    calls = []
    class Guard:
        def __init__(self): self.status = {}
        def sync(self, adapters):
            self.status = {a["interface"]: "held" for a in adapters}
            calls.append(("reserve", list(self.status)))
        def close(self): calls.append(("restore",))
    def plans(**kwargs):
        return original(guard_factory=Guard, connect=lambda: (SelectedHelper(), "", ""), proxy=Proxy, **kwargs)
    class Shared(shared_scan.Shared):
        def __init__(self, cfg, logs, **options):
            super().__init__(cfg, logs, connect=lambda: (SelectedHelper(), "", ""), proxy=Proxy,
                             guard_factory=Guard, **options)
    monkeypatch.setattr(selected_scan, "Selections", plans)
    monkeypatch.setattr(engine.shared_scan, "Shared", Shared)
    monkeypatch.setattr(engine.autoconnect, "Guard", Guard)
    scout = Scout()
    mode = mode_make(kind, tmp_path, scout=scout)
    mode.adapters = [dict(USB), dict(OTHER)]
    mode.cfg["radio_assignments"] = {USB["radio_id"]: {"mode": "5+6", "band_schema": 1}}
    monkeypatch.setattr(mode, "_housekeeping", lambda *args: None)
    mode.start()
    adapter = mode.fleet.adapters[0]
    prepared = adapter["scan_plan"].prepare(adapter, threading.Event())
    assert prepared["scan_bands"] == ["5", "6"]
    adapter["scan_observer"](prepared, "completed", .1)
    assert all(row["scan_plan"].shared_scan_owner for row in mode.fleet.adapters)
    for _ in range(20):
        for row in mode.fleet.adapters:
            request = row["scan_plan"].prepare(row, threading.Event())
            if request.get("scan_policy") == "selected-bands":
                row["scan_observer"](request, "completed", .1)
        mode._popular_channels._tick()
        if mode._channel_priority_status()["state"] == "active":
            break
    assert mode._channel_priority_status()["state"] == "active"
    members = tuple(mode._popular_channels.members.values())
    shares = [set(member.current) for member in members]
    assert set.union(*shares) == set(USB["freqs"])
    assert sum(map(len, shares)) == len(USB["freqs"])
    chosen = mode._popular_channels.members[USB["radio_id"]]
    assert set(chosen.current) <= {5180, 5260, 5955, 6115}
    assert all(member.plan.proxy.calls == ["open"] for member in members)
    assert scout.owner is mode and mode.gps.snapshot() == FIX
    assert mode._selected_scan_status() == []  # Shared is the single owner of explicit and Auto radios.
    mode.stop()
    for member in members:
        plan = member.plan
        plan.cleanup.join(2)
        assert not plan.cleanup.is_alive() and plan.proxy.calls == ["open", "close"]
        assert plan.proxy.state == "restored"
    assert scout.owner is None and mode._channel_priority_status()["state"] == "stopped"
    assert mode.cfg["radio_assignments"] == {USB["radio_id"]: {"mode": "5+6", "band_schema": 1}}
    assert any(c[0] == "restore" for c in calls)
    assert recorded(mode, kind)
    check_released(mode, kind)


def test_recon_recovery_only_waits_on_actually_reserved_explicit_usb(tmp_path, monkeypatch):
    from tests.test_startup_lifecycle import make as mode_make, check_released
    seen = []
    class Recovery:
        def __init__(self, **kwargs): seen.append(kwargs["selected"])
        def blocked(self, adapter): return False
        def close(self): pass
    monkeypatch.setattr(selected_scan, "RecoveryGroup", Recovery)
    mode = mode_make("recon", tmp_path)
    monkeypatch.setattr(mode, "_housekeeping", lambda *args: None)
    mode.start()
    mode.stop()
    assert seen == [[]], "Auto Recon cannot wait for a reservation it never requested"
    check_released(mode, "recon")


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_monitor_hotplug_cannot_claim_sibling_before_selected_lease_restores(tmp_path, monkeypatch, kind):
    from types import SimpleNamespace
    from tests.fakes import QuietFleet
    from tests.test_startup_lifecycle import make as mode_make
    from quartermaster.modes import engine
    release = threading.Event()
    class WaitingProxy(Proxy):
        def close(self, **options):
            assert release.wait(5)
            return super().close(**options)
    original = selected_scan.Selections
    monkeypatch.setattr(selected_scan, "Selections", lambda **kwargs:
                        original(held=lambda _: True, connect=lambda: (SelectedHelper(), "", ""), proxy=WaitingProxy))
    mode = mode_make(kind, tmp_path, fleet=QuietFleet)
    mode.adapters = [USB, OTHER]
    # Monitor mode uses independent selections; Shared must not acquire these
    # radios before the monitor hotplug path exercises its restoration barrier.
    mode.cfg["deep_scan"] = True
    mode.cfg["radio_assignments"] = {USB["radio_id"]: {"mode": "5+6", "band_schema": 1}}
    monkeypatch.setattr(mode, "_housekeeping", lambda *args: None)
    mode.start()
    adapter = mode.fleet.adapters[0]
    plan = adapter["scan_plan"]
    plan.prepare(adapter, threading.Event())
    sibling = dict(USB, interface="wlan3", radio_id="wifi:" + "c" * 32)
    radios = [USB, sibling, OTHER]
    monkeypatch.setattr(engine.hardware, "wifi_adapters", lambda: radios)
    followed = []
    def follow(adapters, *args, **kwargs):
        followed.append(adapters)
        return adapters
    mode.deep = SimpleNamespace(follow=follow, stop=lambda: None, stats={}, radio_status=lambda: [])
    mode.cfg["deep_scan"] = True
    mode._hotplug = True
    try:
        mode._follow_adapters()
        assert followed == [[OTHER]]
        blocked = [a for a in mode.fleet.adapters if a["phy"] == USB["phy"]]
        assert len(blocked) == 2 and all(a["scan_plan"] is plan for a in blocked)
        assert all(a.get("selection_retiring") for a in blocked)
    finally:
        release.set()
        mode.stop()
        if plan.cleanup is not None:
            plan.cleanup.join(2)
    assert plan.proxy.calls == ["open", "close"]


def test_real_helper_runs_two_physical_leases_concurrently(tmp_path):
    from tests.test_exclusive_scans import OwnedRadios, Events
    from tests.test_radiod import radiod, ask
    radios = OwnedRadios(tmp_path)
    system = radios.system()
    barrier = threading.Barrier(2)
    events = []
    class Simultaneous(Events):
        def wait(self, ifindex, seconds):
            barrier.wait(timeout=3)
            return super().wait(ifindex, seconds)
    def new_events():
        event = Simultaneous()
        events.append(event)
        return event
    system.scan_events = new_events
    helper = radiod.Helper(system, str(tmp_path / "helper-state.json"))
    sessions = [helper.open_session(lambda _: None) for _ in range(2)]
    for index, session in enumerate(sessions, 1):
        assert ask(session, cmd="exclusive_start", iface="wlan%d" % index,
                   expected_phy="phy%d" % index, expected_ifindex=index + 1)["settled"]
    assert len(helper.exclusive) == 2
    results = []
    def scan(index):
        results.append(ask(sessions[index - 1], cmd="exclusive_scan", iface="wlan%d" % index,
                           freqs=[2412] if index == 1 else [5955]))
    threads = [threading.Thread(target=scan, args=(i,)) for i in (1, 2)]
    for thread in threads: thread.start()
    for thread in threads: thread.join(4)
    assert len(results) == 2 and all(result["ok"] for result in results)
    assert events[0].calls[-1][0] == 2 and events[1].calls[-1][0] == 3
    for index, session in enumerate(sessions, 1):
        assert ask(session, cmd="exclusive_release", iface="wlan%d" % index)["settled"]
        helper.close_session(session)
    assert not helper.exclusive and all(event.closed for event in events)


def test_successful_sweeps_reset_transient_failure_budget_on_long_drives():
    now = [0]
    plan, adapter, halt = make(clock=lambda: now[0])
    for _ in range(8):
        chosen = plan.prepare(adapter, halt)
        plan.succeeded(chosen)
        assert plan.attempts == 0
        plan.failed(chosen, RuntimeError("transient transport loss"))
        now[0] += 6
    assert plan.prepare(adapter, halt)["scan_bands"] == ["5", "6"]


def test_consecutive_scan_failures_stop_after_three_acquisitions():
    now = [0]
    plan, adapter, halt = make(clock=lambda: now[0])
    for _ in range(3):
        chosen = plan.prepare(adapter, halt)
        plan.failed(chosen, RuntimeError("no buffer space (-105)"))
        now[0] += 6
    with pytest.raises(wifi.ScanUnavailable):
        plan.prepare(adapter, halt)
    assert plan.attempts == 3 and plan.status["state"] == "failed"


def test_completed_scan_callback_resets_retry_budget_only_after_actual_results():
    class Successful(Proxy):
        features = {"scan_freqs"}
        def request(self, *args, **kwargs):
            return {"text": ""}
    plan, adapter, _ = make(proxy=Successful)
    scanner = wifi.AdapterScanner(dict(adapter, scan_plan=plan), runner=lambda *a, **k: pytest.fail("fallback"))
    assert scanner.scan() == []
    assert scanner.sweeps == 1 and plan.attempts == 0


def test_permanent_invalid_selection_is_unavailable_not_waiting():
    plan, adapter, halt = make(selected(bands=[]))
    with pytest.raises(wifi.ScanUnavailable):
        plan.prepare(adapter, halt)
    assert plan.status["state"] == "failed" and plan.status["bands"] == []
