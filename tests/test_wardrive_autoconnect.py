"""USB connection reservations follow Wardrive ownership, not individual scan calls."""

from copy import deepcopy

import pytest

from quartermaster.modes import engine
from quartermaster.system import ownership
from tests.test_startup_lifecycle import ADAPTERS, Fleet, Scout, check_released, make, recorded


@pytest.fixture
def guard_calls(monkeypatch):
    calls, made = [], []

    class Guard:
        def __init__(self):
            self.status = {}
            made.append(self)
            calls.append(("open",))

        def sync(self, adapters):
            calls.append(("sync", list(adapters)))
            self.status = {adapter["interface"]: "held" for adapter in adapters}

        def close(self):
            calls.append(("close",))
            self.status = {}

    monkeypatch.setattr(engine.autoconnect, "Guard", Guard)
    return calls, made


def quiet_mode(tmp_path, monkeypatch, **kwargs):
    mode = make("drive", tmp_path, **kwargs)
    monkeypatch.setattr(mode, "_housekeeping", lambda: None)
    return mode


def test_guard_precedes_scanning_and_closes_after_scanners_without_changing_auto(tmp_path, monkeypatch, guard_calls):
    calls, made = guard_calls

    class OrderedFleet(Fleet):
        def start(self):
            calls.append(("scan",))
            super().start()

        def stop(self):
            calls.append(("stop_scan",))
            super().stop()

        def status(self):
            return []

    mode = quiet_mode(tmp_path, monkeypatch, fleet=OrderedFleet)
    internal = {"interface": "wlan0", "external": False, "bands": ["2.4"], "phy": "phy0"}
    mode.adapters = [internal, *deepcopy(ADAPTERS)]
    before, settings = deepcopy(mode.adapters), deepcopy(mode.cfg)
    mode.start()
    assert [call[0] for call in calls] == ["open", "sync", "scan"]
    assert calls[1][1] == before[1:]
    assert all(actual is original for actual, original in zip(mode.fleet.adapters, mode.adapters))
    assert mode.adapters == before and mode.cfg == settings and mode.deep is None
    assert all("helper" not in adapter and "scan_freqs" not in adapter for adapter in mode.fleet.adapters)
    assert mode.status()["usb_autoconnect"] == {"wlan1": "held", "wlan2": "held"}
    mode.stop()
    assert [call[0] for call in calls][-2:] == ["stop_scan", "close"]
    assert mode.status()["usb_autoconnect"] == {}
    mode.stop()
    assert sum(call[0] == "close" for call in calls) == 1 and len(made) == 1
    assert recorded(mode, "drive")


def test_guard_is_not_opened_for_internal_only_or_unused_usb(tmp_path, monkeypatch, guard_calls):
    calls, _ = guard_calls
    mode = quiet_mode(tmp_path, monkeypatch)
    mode.adapters = [{"interface": "wlan0", "external": False, "bands": ["2.4"], "phy": "phy0"}, *ADAPTERS]
    mode.cfg["wifi_adapters"] = "internal"
    mode.start()
    mode.stop()
    assert calls == []


def test_guard_is_not_opened_when_another_mode_owns_radios(tmp_path, monkeypatch, guard_calls):
    calls, _ = guard_calls
    mode = quiet_mode(tmp_path, monkeypatch)
    ownership.claim("recon")
    try:
        with pytest.raises(ownership.Busy):
            mode.start()
        assert calls == []
    finally:
        ownership.release("recon")


def test_guard_hotplug_follows_selected_raw_devices_before_monitor_planning(tmp_path, monkeypatch, guard_calls):
    calls, _ = guard_calls
    mode = quiet_mode(tmp_path, monkeypatch)
    mode.start()
    mode._hotplug = True
    plugged = [dict(ADAPTERS[1], phy="phy7", radio_id="wifi:new")]

    class Deep:
        def follow(self, chosen, adapters, bands, held):
            calls.append(("deep_follow",))
            assert chosen is not calls[-2][1]
            assert chosen == calls[-2][1]
            return []

        def stop(self):
            calls.append(("deep_stop",))

    mode.deep = Deep()
    monkeypatch.setattr(engine.hardware, "wifi_adapters", lambda: plugged)
    monkeypatch.setattr(mode.fleet, "refresh", lambda adapters: calls.append(("refresh", adapters)), raising=False)
    mode._follow_adapters()
    assert calls[-3:] == [("sync", plugged), ("deep_follow",), ("refresh", [])]
    monkeypatch.setattr(engine.hardware, "wifi_adapters", lambda: [])
    mode._follow_adapters()
    assert calls[-3:] == [("sync", []), ("deep_follow",), ("refresh", [])]
    mode.deep = None
    mode.stop()
    before = list(calls)
    mode._follow_adapters()
    assert all(call[0] != "sync" for call in calls[len(before):])


def test_fleet_constructor_failure_restores_guard_and_restart_uses_a_fresh_lease(tmp_path, monkeypatch, guard_calls):
    calls, made = guard_calls

    def fail(*args):
        raise RuntimeError("fleet constructor failed")

    mode = quiet_mode(tmp_path, monkeypatch, fleet=fail)
    with pytest.raises(RuntimeError, match="fleet constructor failed"):
        mode.start()
    check_released(mode, "drive")
    assert [call[0] for call in calls] == ["open", "sync", "close"]
    mode.fleet_class = Fleet
    mode.start()
    mode.stop()
    assert len(made) == 2
    assert sum(call[0] == "close" for call in calls) == 2


@pytest.mark.parametrize("step", ["construct", "sync"])
def test_guard_failure_keeps_scanning_scout_gps_and_save_available(tmp_path, monkeypatch, guard_calls, step):
    _, made = guard_calls
    original = engine.autoconnect.Guard

    class FailedGuard(original):
        def __init__(self):
            if step == "construct":
                raise OSError("guard worker unavailable")
            super().__init__()

        def sync(self, adapters):
            raise OSError("guard worker unavailable")

    monkeypatch.setattr(engine.autoconnect, "Guard", FailedGuard)
    scout = Scout()
    mode = quiet_mode(tmp_path, monkeypatch, scout=scout)
    mode.start()
    assert mode._usb_connection_status() == {"wlan1": "error", "wlan2": "error"}
    assert mode.state == "running" and scout.owner is mode and mode.gps.snapshot()["valid"]
    mode.stop()
    check_released(mode, "drive")
    assert scout.owner is None and recorded(mode, "drive")
    assert len(made) == (0 if step == "construct" else 1)


def test_scan_stop_failure_still_restores_connections_and_preserves_saved_records(tmp_path, monkeypatch, guard_calls):
    calls, _ = guard_calls
    mode = quiet_mode(tmp_path, monkeypatch)
    mode.start()

    def fail():
        raise OSError("scan stop failed")

    monkeypatch.setattr(mode.fleet, "stop", fail)
    mode.stop()
    check_released(mode, "drive")
    assert calls[-1] == ("close",) and recorded(mode, "drive")


def test_restore_failure_does_not_skip_save_scout_or_gps(tmp_path, monkeypatch, guard_calls):
    _, made = guard_calls
    scout = Scout()
    mode = quiet_mode(tmp_path, monkeypatch, scout=scout)
    mode.start()

    def fail():
        raise OSError("restoration worker unavailable")

    monkeypatch.setattr(made[0], "close", fail)
    mode.stop()
    check_released(mode, "drive")
    assert scout.owner is None and recorded(mode, "drive")


def test_save_retains_restoration_status_until_a_new_drive(tmp_path, monkeypatch, guard_calls):
    _, made = guard_calls
    mode = quiet_mode(tmp_path, monkeypatch)
    mode.start()
    held = made[0]

    def restore_later():
        held.status = {"wlan1": "restore-pending", "wlan2": "restored"}

    monkeypatch.setattr(held, "close", restore_later)
    mode.stop()
    assert mode._usb_connections is None
    assert mode._usb_connection_status() == {"wlan1": "restore-pending", "wlan2": "restored"}
    held.status["wlan1"] = "restored"
    assert mode._usb_connection_status() == {"wlan1": "restored", "wlan2": "restored"}
    mode.adapters = [{"interface": "wlan0", "external": False, "bands": ["2.4"], "phy": "phy0"}]
    mode.start()
    assert mode._usb_connection_status() == {}
    mode.stop()


def test_recon_does_not_start_a_wardrive_connection_guard(tmp_path, guard_calls):
    calls, _ = guard_calls
    mode = make("recon", tmp_path)
    mode.start()
    mode.stop()
    assert calls == []
