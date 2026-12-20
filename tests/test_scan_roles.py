"""Sweep-boundary role changes preserve coverage and cannot bypass lease receipts."""

from copy import deepcopy
import threading

import pytest

from quartermaster.radio import managed_scan, scan_roles


INTERNAL = {"interface": "wlan0", "phy": "phy0", "external": False, "bands": ["2.4"], "freqs": [2412]}
USB = {"interface": "wlan1", "phy": "phy1", "external": True, "bands": ["2.4", "5", "6"],
       "freqs": [2412, 5180, 5260, 5955, 6115], "radio_id": "wifi:" + "a" * 32}
OTHER = dict(USB, interface="wlan2", phy="phy2", radio_id="wifi:" + "b" * 32)


class Helper:
    features = {managed_scan.FEATURE}

    def request(self, command, **args):
        assert command == "adapters"
        return {"adapters": [dict(a, usb=True, connected=False, default_route=False, ifindex=i)
                             for i, a in enumerate((USB, OTHER), 4)]}

    def close(self, **kwargs):
        pass


class Proxy:
    def __init__(self, iface, **expected):
        self.iface, self.state, self.calls = iface, "new", []
        self.expected = expected
        self.recovery_ok = True

    def open(self):
        self.calls.append("open")
        self.state = "ready"

    def close(self, **kwargs):
        self.calls.append("close")
        self.state = "restored" if self.recovery_ok else "pending"
        return self.recovery_ok

    def restore(self, **kwargs):
        self.calls.append("restore")
        return self.recovery_ok


def roles(adapters=None, **kwargs):
    return scan_roles.Roles(adapters or [INTERNAL, USB, OTHER], connect=lambda: (Helper(), "ready", ""),
                           proxy=Proxy, **dict({"held": lambda iface: True}, **kwargs))


def test_exactly_one_usb_gets_restricted_backend_only_after_lease_ack():
    plan, halt = roles(), threading.Event()
    before = deepcopy([INTERNAL, USB, OTHER])
    assert plan.prepare(OTHER, halt) is OTHER
    selected = plan.prepare(USB, halt)
    assert plan.proxy.calls == ["open"]
    assert plan.proxy.expected == {"expected_phy": "phy1", "expected_ifindex": 4}
    assert selected["scan_freqs"] == [5180, 5260, 5955, 6115]
    assert selected["scan_bands"] == ["5", "6"] and selected["bands"] == USB["bands"]
    assert plan.prepare(OTHER, halt) is OTHER
    assert plan.prepare(INTERNAL, halt) is INTERNAL
    assert [INTERNAL, USB, OTHER] == before


def test_reservation_is_required_before_managed_lease():
    state = {"held": False}
    plan, halt = roles(held=lambda iface: state["held"]), threading.Event()
    assert plan.prepare(USB, halt) is USB and plan.proxy.calls == []
    state["held"] = True
    assert plan.prepare(USB, halt)["scan_policy"] == "auto-highband"


def test_missing_internal_or_parked_internal_never_restricts_a_usb():
    for devices in ([USB], [USB, OTHER]):
        plan = roles(devices)
        assert plan.attach(devices) == devices
        assert plan.prepare(USB, threading.Event()) is USB
    plan = roles()
    assert plan.attach([INTERNAL, USB], available=[USB]) == [INTERNAL, USB]
    assert plan.prepare(USB, threading.Event()) is USB


def test_loss_of_internal_returns_selected_radio_to_full_bands_after_restore():
    plan, halt = roles(), threading.Event()
    plan.prepare(USB, halt)
    plan.attach([USB, OTHER])
    assert plan.prepare(USB, halt) is USB
    assert plan.proxy.calls == ["open", "close"]


def test_failed_restricted_scan_stays_pending_until_restoration_then_full_band():
    now = [0.0]
    plan, halt = roles(clock=lambda: now[0]), threading.Event()
    selected = plan.prepare(USB, halt)
    plan.proxy.recovery_ok = False
    plan.failed(selected, RuntimeError("busy"))
    with pytest.raises(managed_scan.Pending):
        plan.prepare(USB, halt)
    assert plan.prepare(OTHER, halt) is OTHER
    plan.proxy.recovery_ok = True
    now[0] = 6
    assert plan.prepare(USB, halt) is USB
    assert plan.proxy.calls.count("open") == 1


def test_helper_discovery_does_not_block_hotplug_or_the_other_scanner():
    entered, release = threading.Event(), threading.Event()
    now, calls = [0.0], []

    def connect():
        calls.append(now[0])
        entered.set()
        assert release.wait(2)
        return Helper(), "ready", ""

    plan = scan_roles.Roles([INTERNAL, USB, OTHER], connect=connect, proxy=Proxy, held=lambda iface: True,
                            clock=lambda: now[0])
    thread = threading.Thread(target=plan.prepare, args=(USB, threading.Event()))
    thread.start()
    assert entered.wait(1)
    now[0] = 100.0
    plan.attach([INTERNAL, USB, OTHER])
    assert plan.prepare(OTHER, threading.Event()) is OTHER
    assert calls == [0.0], "a slow in-flight discovery must not create a concurrent retry"
    release.set()
    thread.join(2)
    assert not thread.is_alive()


def test_stop_prevents_new_acquisition_and_keeps_cleanup_off_save_thread():
    plan, halt = roles(), threading.Event()
    plan.prepare(USB, halt)
    entered, release = threading.Event(), threading.Event()

    def close(**kwargs):
        entered.set()
        assert release.wait(2)
        return True

    plan.proxy.close = close
    plan.close()
    assert entered.wait(1)
    with pytest.raises(managed_scan.Pending, match="stopping"):
        plan.prepare(USB, halt)
    release.set()
    plan.cleanup.join(2)


def test_helper_missing_leaves_all_radios_on_auto_without_mutating_settings():
    plan = scan_roles.Roles([INTERNAL, USB], connect=lambda: (None, "missing", ""))
    assert plan.prepare(USB, threading.Event()) is USB
    assert plan.status["state"] == "helper-unavailable"


def test_final_stop_ignores_recording_recovery_throttle():
    plan, halt = roles(clock=lambda: 0), threading.Event()
    selected = plan.prepare(USB, halt)
    plan.proxy.recovery_ok = False
    plan.failed(selected, RuntimeError("timeout"))
    assert plan.next_recovery == 5
    plan.proxy.recovery_ok = True
    plan.close()
    plan.cleanup.join(2)
    assert not plan.cleanup.is_alive()
    assert plan.status["state"] == "restored"


def test_an_ordinary_scan_error_before_lease_does_not_trigger_managed_recovery():
    plan = roles(held=lambda iface: False)
    assert plan.prepare(USB, threading.Event()) is USB
    plan.failed(USB, RuntimeError("ordinary scan busy"))
    assert plan.proxy.calls == [] and not plan.blocked


def test_transient_startup_discovery_failure_retries_after_backoff_without_stopping_other_scans():
    now, calls = [0.0], []

    def connect():
        calls.append(now[0])
        return (None, "error", "") if len(calls) == 1 else (Helper(), "ready", "")

    plan = scan_roles.Roles([INTERNAL, USB, OTHER], connect=connect, proxy=Proxy,
                            held=lambda _: True, clock=lambda: now[0])
    halt = threading.Event()
    assert plan.prepare(USB, halt) is USB
    assert plan.status["state"] == "helper-unavailable" and plan.proxy is None
    for tick in (0.0, 1.0, 2.99):
        now[0] = tick
        assert plan.prepare(OTHER, halt) is OTHER
        assert plan.prepare(USB, halt) is USB
    assert calls == [0.0]
    now[0] = 3.0
    assert plan.prepare(USB, halt)["scan_policy"] == "auto-highband"
    assert calls == [0.0, 3.0] and plan.proxy.calls == ["open"]


def test_incomplete_startup_inventory_can_be_rechecked_before_any_lease():
    now, calls = [0.0], []

    class WarmingHelper(Helper):
        def request(self, command, **args):
            calls.append(now[0])
            return {"adapters": []} if len(calls) == 1 else super().request(command, **args)

    plan = scan_roles.Roles([INTERNAL, USB], connect=lambda: (WarmingHelper(), "ready", ""),
                            proxy=Proxy, held=lambda _: True, clock=lambda: now[0])
    assert plan.prepare(USB, threading.Event()) is USB
    assert plan.status["state"] == "all-bands" and plan.proxy is None
    now[0] = 3.0
    assert plan.prepare(USB, threading.Event())["scan_policy"] == "auto-highband"
    assert calls == [0.0, 3.0]


def test_read_only_discovery_retry_budget_is_bounded_for_an_entire_eligible_period():
    now, calls = [0.0], []

    def connect():
        calls.append(now[0])
        return None, "missing", ""

    plan = scan_roles.Roles([INTERNAL, USB], connect=connect, clock=lambda: now[0])
    for tick in (0.0, 3.0, 6.0, 30.0, 300.0):
        now[0] = tick
        assert plan.prepare(USB, threading.Event()) is USB
    assert calls == [0.0, 3.0, 6.0] and plan.proxy is None
    assert plan.status["state"] == "helper-unavailable"


def test_failed_acquired_role_never_spends_the_discovery_retry_budget_again():
    now, calls = [0.0], []

    def connect():
        calls.append(now[0])
        return Helper(), "ready", ""

    plan = scan_roles.Roles([INTERNAL, USB, OTHER], connect=connect, proxy=Proxy,
                            held=lambda _: True, clock=lambda: now[0])
    selected = plan.prepare(USB, threading.Event())
    plan.failed(selected, RuntimeError("scan failed"))
    for tick in (3.0, 6.0, 300.0):
        now[0] = tick
        assert plan.prepare(USB, threading.Event()) is USB
        assert plan.prepare(OTHER, threading.Event()) is OTHER
    assert calls == [0.0] and USB["radio_id"] in plan.blocked
    assert plan.proxy.calls.count("open") == 1
