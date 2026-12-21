"""Tuning follows the existing scan owner, including Power guard and teardown."""
from copy import deepcopy
from types import SimpleNamespace
import socket
import threading

import pytest

from quartermaster.modes import engine, recon_engine
from quartermaster.radio import deepscan, managed_scan as ms, shared_scan
from quartermaster.radio.helper_client import HelperError
from tests.test_managed_scan import setup
from tests.test_shared_scan import Harness, Proxy, INTERNAL, FREQUENCIES, radio, assert_partition


class TunedProxy(Proxy):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tuning_desired = self.tuning_applied = None
        self.tuning_status = {}

    def set_tuning(self, enabled):
        self.tuning_desired = enabled

    def sweep(self):
        self.tuning_applied = self.tuning_desired
        self.tuning_status = ({"state": "applied", "power_save": "off", "txpower": 20.0}
                              if self.tuning_applied else {"state": "eased"})

    def apply_tuning_undo(self):
        if self.state == "ready" and self.tuning_desired is False:
            self.sweep()


@pytest.mark.parametrize("mode", ["auto", "popular", "coordinated"])
@pytest.mark.parametrize("selected", [False, True])
def test_all_modes_keep_partition_and_settings_with_owned_tuning(mode, selected):
    cfg = dict(wifi_channel_priority=mode, radio_tuning=True, deep_scan=False, direct_scan=False,
               scout_scan_band="5", gps_source="auto")
    before = deepcopy(cfg)
    first = dict(radio(1), scan_selection=["5", "6"]) if selected else radio(1)
    test = Harness([INTERNAL, first, radio(2)], cfg=cfg)
    test.subject.proxy_class = TunedProxy
    try:
        test.settle()
        assert_partition(test.subject, FREQUENCIES)
        assert cfg == before and not test.subject.incompatible
        if selected:
            assert all(f >= 4900 for f in test.subject.members[first["radio_id"]].current)
        assert test.subject.tuning_status()["wlan1"]["state"] == "pending"
        for member in test.subject.members.values():
            assert member.plan.proxy.tuning_desired is True
            member.plan.proxy.sweep()
        assert set(test.subject.tuning_status()) == {"wlan1", "wlan2"}
        assert all(s["state"] == "applied" for s in test.subject.tuning_status().values())
        assert test.adapters[0] == INTERNAL
    finally:
        test.finish()


def test_ease_waits_for_owner_and_replug_does_not_inherit_old_intent():
    test = Harness([INTERNAL, radio(1), radio(2)], cfg={"radio_tuning": True})
    test.subject.proxy_class = TunedProxy
    deep = deepscan.DeepScan({"radio_tuning": True}, connect=lambda: pytest.fail("No second helper owner"))
    deep.delegate_tuning(test.subject)
    try:
        assert deep.open() is False
        deep.tune(test.adapters)  # Startup cannot accidentally use the legacy helper.
        test.settle()
        old = test.subject.members[radio(1)["radio_id"]].plan.proxy
        old.sweep()
        assert deep.tuned_names() == ["wlan1"]
        assert deep.ease("wlan1") and not deep.ease("wlan1")
        assert old.tuning_desired is False and old.tuning_applied is True
        assert deep.status()["tuning"]["wlan1"]["state"] == "pending"
        assert deep.tuned_names() == []
        old.sweep()
        assert deep.status()["tuning"]["wlan1"]["eased"] is True
        deep.forget("wlan1")  # A name-only notification must not reset a live physical radio.
        test.cycle()
        assert old.tuning_desired is False
        test.adapters[1]["connected"] = True
        test.sources()
        assert test.subject.tuning_eased  # Ineligibility is not a physical unplug.
        test.adapters[1]["connected"] = False
        test.settle()
        assert test.subject.members[radio(1)["radio_id"]].plan.proxy.tuning_desired is False
        test.adapters = [INTERNAL, radio(2)]
        test.settle()
        test.adapters.append(radio(1))
        test.settle()
        replacement = test.subject.members[radio(1)["radio_id"]].plan.proxy
        assert replacement is not old and replacement.tuning_desired is True
        deep.stop()  # DeepScan never sends an early legacy untune.
        assert replacement.state == "ready" and deep.tuned == []
    finally:
        test.finish()


@pytest.mark.parametrize("owner", [engine.Wardrive, recon_engine.Recon])
def test_engine_delegates_before_open_even_without_adapter_markers(owner):
    cfg = {"radio_tuning": True, "deep_scan": False, "direct_scan": False}
    before = dict(cfg)
    shared = shared_scan.Shared(cfg)
    seen = []

    class Deep(deepscan.DeepScan):
        def __init__(self, settings):
            super().__init__(settings, connect=lambda: pytest.fail("Legacy owner opened"))

        def open(self):
            seen.append(self.tuning_owner)
            return super().open()

    mode = SimpleNamespace(cfg=cfg, deep_class=Deep, deep=None, _popular_channels=shared)
    rows = [deepcopy(INTERNAL), radio(1)]
    assert owner._deep_scan(mode, rows) == rows
    assert seen == [shared] and cfg == before
    mode.deep.stop()
    shared.close()


@pytest.mark.parametrize("feature", [True, False])
def test_managed_lease_tunes_same_session_after_reservation_and_keeps_old_helper_coverage(feature):
    lease, system, journal, helper, order = setup()
    helper.features = {ms.FEATURE} | ({ms.TUNING_FEATURE} if feature else set())
    request = helper.request

    def tuned(command, **args):
        result = request(command, **args)
        return {"state": "applied", "power_save": "off"} if command == "exclusive_tune" else result
    helper.request = tuned
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    assert lease.tune(True)["state"] == ("applied" if feature else "unsupported")
    lease.scan([5180])
    lease.close()
    assert order == ["managed:False", "exclusive_start"] + (["exclusive_tune"] if feature else []) + [
        "exclusive_scan", "exclusive_release", "managed:True", "helper-close"]
    assert not journal.rows and system.props["Managed"]


def test_replaced_adapter_never_receives_queued_tuning():
    lease, system, _, helper, _ = setup()
    helper.features = {ms.FEATURE, ms.TUNING_FEATURE}
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    system.ident[2] += 1
    with pytest.raises(ms.Pending, match="identity"):
        lease.tune(True)
    assert not any(command == "exclusive_tune" for command, _ in helper.calls)
    lease.close()


@pytest.mark.parametrize("restore_ok", [True, False])
def test_lost_tuning_reply_restores_exclusive_before_nm_or_stays_pending(restore_ok):
    lease, system, journal, helper, order = setup()
    helper.features = {ms.FEATURE, ms.TUNING_FEATURE}
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    helper.fail["exclusive_tune"] = HelperError("reply lost after mutation")
    if not restore_ok:
        helper.fail["exclusive_release"] = HelperError("restore unconfirmed")
    parent, child = socket.socketpair()
    parent.settimeout(2)
    worker = threading.Thread(target=ms.serve, args=(child, lease))
    proxy = ms.Proxy("wlan1")
    proxy.sock, proxy.state = parent, "ready"
    proxy.set_tuning(True)
    worker.start()
    try:
        with pytest.raises(HelperError):
            proxy.request("scan", iface="wlan1", freqs=[5180])
        worker.join(2)
        assert not worker.is_alive()
        assert "exclusive_scan" not in order
        assert system.props["Managed"] is restore_ok
        assert bool(journal.rows) is not restore_ok
        assert proxy.state == ("fallback" if restore_ok else "pending")
    finally:
        parent.close()
        child.close()
        worker.join(2)


def test_power_guard_intent_does_not_interrupt_inflight_scan_or_write_from_ui():
    proxy = ms.Proxy("wlan1")
    proxy.state = "ready"
    entered, release = threading.Event(), threading.Event()
    calls, failures = [], []

    def call(value):
        calls.append(dict(value))
        if value["cmd"] == "tune":
            return {"tuning": {"state": "applied" if value["enabled"] else "eased"}}
        entered.set()
        assert release.wait(2)
        return {"text": ""}
    proxy._call = call
    proxy.set_tuning(True)

    def scan():
        try:
            proxy.request("scan", iface="wlan1", freqs=[5180])
        except BaseException as exc:
            failures.append(exc)
    thread = threading.Thread(target=scan)
    thread.start()
    try:
        assert entered.wait(2)
        proxy.set_tuning(False)
        assert calls == [{"cmd": "tune", "enabled": True}, {"cmd": "scan", "freqs": [5180]}]
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive() and not failures
    scan()
    assert calls[-2:] == [{"cmd": "tune", "enabled": False}, {"cmd": "scan", "freqs": [5180]}]
    assert proxy.tuning_status == {"state": "eased"}


def controller_with_proxy(proxy):
    subject = shared_scan.Shared({"radio_tuning": True})
    adapter = radio(1)
    member = shared_scan._Member(adapter["radio_id"], shared_scan._fingerprint(adapter), adapter)
    member.plan = SimpleNamespace(proxy=proxy, closed=False)
    subject.members[member.identity] = member
    return subject


def test_false_intent_during_true_rpc_stays_pending_until_next_sweep():
    proxy = ms.Proxy("wlan1")
    proxy.state = "ready"
    subject = controller_with_proxy(proxy)
    entered, release = threading.Event(), threading.Event()
    calls, failures = [], []

    def call(value):
        calls.append(dict(value))
        if value == {"cmd": "tune", "enabled": True}:
            entered.set()
            assert release.wait(2)
            return {"tuning": {"state": "applied", "power_save": "off"}}
        if value["cmd"] == "tune":
            return {"tuning": {"state": "eased"}}
        return {"text": ""}
    proxy._call = call
    proxy.set_tuning(True)

    def scan():
        try:
            proxy.request("scan", iface="wlan1", freqs=[5180])
        except BaseException as exc:
            failures.append(exc)
    worker = threading.Thread(target=scan)
    worker.start()
    try:
        assert entered.wait(2)
        assert subject.ease_tuning("wlan1")
        assert subject.tuning_status()["wlan1"]["state"] == "pending"
        assert calls == [{"cmd": "tune", "enabled": True}]
    finally:
        release.set()
        worker.join(2)
    assert not worker.is_alive() and not failures
    assert proxy.tuning_applied is True and proxy.tuning_desired is False
    assert subject.tuning_status()["wlan1"]["state"] == "pending"
    scan()
    assert calls[-2:] == [{"cmd": "tune", "enabled": False}, {"cmd": "scan", "freqs": [5180]}]
    assert subject.tuning_status()["wlan1"]["eased"] is True


def test_old_helper_reports_unavailable_without_preventing_owned_scan():
    lease, _, _, helper, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    parent, child = socket.socketpair()
    parent.settimeout(2)
    worker = threading.Thread(target=ms.serve, args=(child, lease))
    proxy = ms.Proxy("wlan1")
    proxy.sock, proxy.state = parent, "ready"
    proxy.set_tuning(True)
    subject = controller_with_proxy(proxy)
    deep = deepscan.DeepScan({"radio_tuning": True})
    deep.delegate_tuning(subject)
    worker.start()
    try:
        assert proxy.request("scan", iface="wlan1", freqs=[5180])["text"] == "BSS test"
        assert proxy.state == "ready"
        assert subject.tuning_status()["wlan1"] == {"state": "unsupported", "error": "unsupported"}
        assert deep.tuned_names() == []
        assert not any(command == "exclusive_tune" for command, _ in helper.calls)
        assert proxy.close()
    finally:
        parent.close()
        worker.join(2)
        child.close()
    assert not worker.is_alive()


def test_emptied_share_applies_power_guard_undo_without_another_scan():
    test = Harness([INTERNAL, radio(1, FREQUENCIES[:3])], cfg={"radio_tuning": True})
    test.subject.proxy_class = TunedProxy
    try:
        test.settle(internal=False)
        member = next(iter(test.subject.members.values()))
        proxy = member.plan.proxy
        proxy.sweep()
        assert proxy.tuning_applied is True
        test.settle(internal=True)
        assert member.current == ()
        calls = list(proxy.calls)
        executed = len(test.executed)
        assert test.subject.ease_tuning("wlan1")
        prepared = test.cycle()
        assert any(row.get("scan_policy") == "shared-idle" for row in prepared)
        assert proxy.calls == calls and len(test.executed) == executed
        assert proxy.tuning_applied is False
        assert test.subject.tuning_status()["wlan1"]["eased"] is True
    finally:
        test.finish()


@pytest.mark.parametrize("state,desired", [("new", False), ("restored", False), ("pending", False),
                                           ("ready", True), ("ready", None)])
def test_idle_undo_does_not_acquire_or_enable_tuning(state, desired):
    proxy = ms.Proxy("wlan1")
    proxy.state, proxy.tuning_desired = state, desired
    proxy._start = lambda: pytest.fail("Idle undo must not acquire a lease")
    proxy._call = lambda _: pytest.fail("No request is permitted in this state")
    proxy.apply_tuning_undo()


def test_close_wins_before_idle_undo_lock_without_mutating_restored_radio():
    proxy = ms.Proxy("wlan1")
    proxy.state, proxy.tuning_desired, proxy.tuning_applied = "ready", False, True
    proxy._call = lambda _: pytest.fail("Close already restored the radio")
    entered = threading.Event()
    failures = []

    def undo():
        entered.set()
        try:
            proxy.apply_tuning_undo()
        except BaseException as exc:
            failures.append(exc)
    proxy.lock.acquire()
    worker = threading.Thread(target=undo)
    worker.start()
    try:
        assert entered.wait(2)
        proxy.state = "restored"
    finally:
        proxy.lock.release()
        worker.join(2)
    assert not worker.is_alive() and not failures


@pytest.mark.parametrize("outcome,expected", [(None, True), ("busy", False), ("the adapter is working", False),
                                           ("unknown command", None)])
def test_delegated_power_guard_uses_control_only_reset_and_always_closes(outcome, expected):
    calls = []

    class Control:
        def request(self, command, **args):
            calls.append((command, args))
            if outcome:
                raise HelperError(outcome)

        def close(self):
            calls.append("close")
    control = Control()
    cfg = {"radio_tuning": True}
    deep = deepscan.DeepScan(cfg, connect=lambda: (control, "ready", ""))
    deep.delegate_tuning(shared_scan.Shared(cfg))
    assert deep.open() is False and calls == []
    mode = SimpleNamespace(deep=deep)
    assert engine.Wardrive._reset_port(mode, "1-1.2") is expected
    assert calls == [("usb_reset", {"port": "1-1.2"}), "close"]
    assert deep.client is None and deep.tuned == [] and cfg == {"radio_tuning": True}


@pytest.mark.parametrize("state,expected", [("error", False), ("missing", None), ("no_group", None)])
def test_busy_control_helper_is_retryable_without_disabling_power_guard(state, expected):
    deep = deepscan.DeepScan({"radio_tuning": True}, connect=lambda: (None, state, "busy"))
    deep.delegate_tuning(shared_scan.Shared({"radio_tuning": True}))
    assert deep.reset_port("1-1") is expected


def test_stop_during_control_connection_closes_without_reset():
    calls = []
    control = SimpleNamespace(request=lambda *a, **kw: pytest.fail("Reset after stop"),
                              close=lambda: calls.append("close"))
    deep = deepscan.DeepScan({"radio_tuning": True})
    deep.delegate_tuning(shared_scan.Shared({"radio_tuning": True}))

    def connect():
        deep._stop.set()
        return control, "ready", ""
    deep._connect = connect
    assert deep.reset_port("1-1") is False and calls == ["close"]
    deep._connect = lambda: pytest.fail("New helper after stop")
    assert deep.reset_port("1-1") is False


def test_legacy_reset_reuses_its_existing_session():
    calls = []
    deep = deepscan.DeepScan({"direct_scan": True})
    deep.client = SimpleNamespace(request=lambda *a, **kw: calls.append((a, kw)),
                                  close=lambda: pytest.fail("Legacy session must remain open"))
    assert deep.reset_port("1-1") is True
    assert calls == [(("usb_reset",), {"port": "1-1"})]
