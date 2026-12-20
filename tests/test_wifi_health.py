"""Disabled radios are errors, not successful empty sweeps; no host radios are used."""

from types import SimpleNamespace
import pytest

from quartermaster.radio import nm_scan, wifi
from quartermaster.system import wifi_health
from tests.test_core import SCAN
from tests.test_nm_scan import Bus, Reply, requester

FRESH_SCAN = SCAN.replace("90000 ms ago", "100 ms ago")


def sysfs(tmp_path, *, flags="0x1", name="phy1", soft="0", hard="0"):
    base = tmp_path / "net" / "wlan1"
    (base / "phy80211").mkdir(parents=True)
    (base / "phy80211" / "name").write_text("phy1")
    (base / "flags").write_text(flags)
    (base / "operstate").write_text("down")
    switch = tmp_path / "rfkill" / "rfkill4"
    switch.mkdir(parents=True)
    for field, value in dict(type="wlan", name=name, soft=soft, hard=hard).items():
        (switch / field).write_text(value)
    return base, switch


@pytest.mark.parametrize("soft,hard,block", [("0", "0", ""), ("1", "0", "soft"),
                                            ("0", "1", "hard"), ("1", "1", "hard")])
def test_rfkill_is_per_phy_and_hard_block_takes_priority(tmp_path, soft, hard, block):
    sysfs(tmp_path, soft=soft, hard=hard)
    state = wifi_health.read("wlan1", "phy1", sys_net=tmp_path / "net", sys_rfkill=tmp_path / "rfkill")
    assert state == {"rfkill": block, "admin_up": True}
    assert wifi_health.read("wlan1", "phy9", sys_net=tmp_path / "net",
                            sys_rfkill=tmp_path / "rfkill") == {"rfkill": "", "admin_up": None}


def test_other_wifi_and_bluetooth_blocks_cannot_block_this_radio(tmp_path):
    _, switch = sysfs(tmp_path, name="phy0", soft="1")
    read = lambda: wifi_health.read("wlan1", sys_net=tmp_path / "net", sys_rfkill=tmp_path / "rfkill")
    assert read()["rfkill"] == ""
    (switch / "type").write_text("bluetooth")
    (switch / "name").write_text("phy1")
    assert read()["rfkill"] == ""


def test_admin_down_is_not_confused_with_normal_disconnected_operstate(tmp_path):
    base, _ = sysfs(tmp_path)
    read = lambda: wifi_health.read("wlan1", sys_net=tmp_path / "net", sys_rfkill=tmp_path / "rfkill")
    assert wifi_health.words(read(), failed=True) == ""
    (base / "flags").write_text("0x0")
    assert wifi_health.words(read()) == "", "a new USB lease may bring the interface up"
    assert wifi_health.words(read(), failed=True) == wifi_health.DOWN


def test_unreadable_or_missing_state_does_not_invent_a_block(tmp_path):
    state = wifi_health.read("wlan1", sys_net=tmp_path / "absent", sys_rfkill=tmp_path / "absent")
    assert state == {"rfkill": "", "admin_up": None} and not wifi_health.words(state, failed=True)
    base, switch = sysfs(tmp_path, flags="not a flag", soft="unknown", hard="unknown")
    assert not wifi_health.words(wifi_health.read("wlan1", sys_net=tmp_path / "net", sys_rfkill=tmp_path / "rfkill"))
    assert wifi_health.read("../../bad", sys_net=base, sys_rfkill=switch) == state


class Requester:
    last_error = ""
    def __init__(self, accepted=True, disabled=False):
        self.accepted, self.disabled = accepted, disabled
        self.requests = self.queries = 0
    def request(self):
        self.requests += 1
        return self.accepted
    def wireless_disabled(self):
        self.queries += 1
        return self.disabled
    def close(self): pass


@pytest.mark.parametrize("block,disabled,expected", [("hard", True, wifi_health.HARD),
                                                     ("soft", False, wifi_health.SOFT),
                                                     ("soft", True, wifi_health.NM_OFF)])
def test_blocked_radio_never_issues_a_scan_or_counts_empty_success(block, disabled, expected):
    req = Requester(disabled=disabled)
    scanner = wifi.AdapterScanner({"interface": "wlan1", "phy": "phy1"}, requester=req,
        runner=lambda *a, **kw: pytest.fail("must not issue a blocked scan"),
        health_reader=lambda *a: {"rfkill": block, "admin_up": False})
    with pytest.raises(wifi.ScanUnavailable, match=expected):
        scanner.scan()
    assert scanner.sweeps == 0 and req.requests == 0
    if block == "hard": assert req.queries == 0


def test_cached_health_reads_are_bounded_and_clear_without_restarting(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda _: "/usr/bin/iw")
    now, reads, blocked = [0.0], [], [False]
    def read(*args):
        reads.append(now[0])
        return {"rfkill": "soft" if blocked[0] else "", "admin_up": True}
    req = Requester()
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, clock=lambda: now[0], requester=req,
        health_reader=read, runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""))
    for _ in range(10): assert scanner.scan() == []
    assert reads == [0.0] and req.queries == 0
    now[0], blocked[0] = 1.1, True
    with pytest.raises(wifi.ScanUnavailable): scanner.scan()
    now[0], blocked[0] = 2.2, False
    assert scanner.scan() == [] and scanner.sweeps == 11
    assert scanner.radio_health["rfkill"] == "" and reads == [0.0, 1.1, 2.2]


@pytest.mark.parametrize("error", [nm_scan.NM + ".Device.NotAllowed", nm_scan.NM + ".Device.Unavailable"])
def test_known_dbus_rejection_is_not_an_empty_sweep_or_cli_duplicate(monkeypatch, error):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    bus = Bus()
    bus.scan_reply = Reply(error=error)
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, requester=requester(bus),
        runner=lambda *a, **kw: pytest.fail("duplicate request or empty dump"),
        health_reader=lambda *a: {"rfkill": "", "admin_up": True})
    scanner.direct = False
    with pytest.raises(wifi.ScanUnavailable, match="NetworkManager rejected"):
        scanner.scan()
    assert scanner.sweeps == 0
    assert sum(call.method == "RequestScan" for call, _ in bus.calls) == 1


@pytest.mark.parametrize("code", [1, 4, 10])
def test_nonzero_nmcli_request_stops_before_scan_dump(monkeypatch, code):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    commands = []
    def run(args, **kwargs):
        commands.append(args)
        return SimpleNamespace(returncode=code, stdout="", stderr="private driver text")
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, requester=Requester(accepted=False), runner=run,
                                  health_reader=lambda *a: {"rfkill": "", "admin_up": True})
    scanner.direct = False
    with pytest.raises(wifi.ScanUnavailable, match="exit %d" % code): scanner.scan()
    assert scanner.sweeps == 0 and commands == [["nmcli", "device", "wifi", "rescan", "ifname", "wlan1"]]


def test_failed_request_on_admin_down_adapter_has_actionable_state(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda _: "nmcli")
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, requester=Requester(accepted=False),
        runner=lambda *a, **kw: SimpleNamespace(returncode=10),
        health_reader=lambda *a: {"rfkill": "", "admin_up": False})
    with pytest.raises(wifi.ScanUnavailable, match=wifi_health.DOWN): scanner._ask()


def test_accepted_empty_scan_with_no_networks_remains_a_valid_sweep(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    now = [0.0]
    req = Requester()
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, clock=lambda: now[0], requester=req,
        health_reader=lambda *a: {"rfkill": "", "admin_up": True},
        runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b"", stderr=b""))
    scanner.direct = False
    scanner.sleep = lambda delay: now.__setitem__(0, now[0] + delay)
    assert scanner.scan() == [] and scanner.sweeps == 1 and req.requests == 1 and req.queries == 0


@pytest.mark.parametrize("stopped", [False, True])
def test_rfkill_at_sweep_end_preserves_observations_without_counting_success(monkeypatch, stopped):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    now, batches = [0.0], []
    def run(*args, **kwargs):
        now[0] = 2.0
        if stopped:
            scanner.halt.set()
        return SimpleNamespace(returncode=0, stdout=FRESH_SCAN, stderr="")
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, clock=lambda: now[0], requester=Requester(),
        runner=run, health_reader=lambda *a: {"rfkill": "soft" if now[0] else "", "admin_up": True})
    scanner.handover = batches.extend
    with pytest.raises(wifi.ScanUnavailable, match=wifi_health.SOFT):
        scanner.scan()
    assert scanner.sweeps == 0 and scanner.last_error == wifi_health.SOFT
    assert scanner.radio_health["rfkill"] == "soft"
    assert len(batches) == (0 if stopped else 3)
    if not stopped:
        assert {net["band"] for net in batches} == {"2.4", "5", "6"}
        # A blocked retry cannot deliver the same batch again or issue another request.
        with pytest.raises(wifi.ScanUnavailable, match=wifi_health.SOFT):
            scanner.scan()
        assert len(batches) == 3


def test_admin_down_direct_permission_error_still_reaches_normal_nm_fallback(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    now, commands = [0.0], []
    req = Requester()
    def run(args, **kwargs):
        commands.append(args)
        if args[-1] != "dump":
            return SimpleNamespace(returncode=1, stdout="", stderr="Operation not permitted (-1)")
        return SimpleNamespace(returncode=0, stdout=FRESH_SCAN.encode(), stderr=b"")
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, clock=lambda: now[0], requester=req, runner=run,
        health_reader=lambda *a: {"rfkill": "", "admin_up": False})
    scanner.sleep = lambda delay: now.__setitem__(0, now[0] + delay)
    found = scanner.scan()
    assert len(found) == 3 and scanner.sweeps == 1 and scanner.direct is False
    assert req.requests == 1 and commands[0] == ["iw", "dev", "wlan1", "scan"]
    assert all(args == ["iw", "dev", "wlan1", "scan", "dump"] for args in commands[1:])


@pytest.mark.parametrize("blocked,disabled,expected", [("soft", False, wifi_health.SOFT),
                                                       ("hard", False, wifi_health.HARD),
                                                       ("", True, wifi_health.NM_OFF)])
def test_direct_permission_error_cannot_bypass_confirmed_radio_block(monkeypatch, blocked, disabled, expected):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: name)
    triggered = [False]
    req = Requester(disabled=disabled)
    def run(*args, **kwargs):
        triggered[0] = True
        return SimpleNamespace(returncode=1, stdout="", stderr="Operation not permitted (-1)")
    scanner = wifi.AdapterScanner({"interface": "wlan1"}, requester=req, runner=run,
        health_reader=lambda *a: {"rfkill": blocked if triggered[0] else "", "admin_up": False})
    with pytest.raises(wifi.ScanUnavailable, match=expected):
        scanner.scan()
    assert scanner.sweeps == 0 and req.requests == 0


def test_nm_wireless_policy_is_read_only_bounded_and_recovers():
    class HealthBus(Bus):
        enabled = False
        def send_message_with_reply_and_block(self, call, timeout, /):
            if call.method == "Get":
                self.calls.append((call, timeout))
                assert call.interface == nm_scan.BUS + ".Properties"
                assert call.args == (nm_scan.NM, "WirelessEnabled")
                return Reply(self.enabled)
            return super().send_message_with_reply_and_block(call, timeout)
    now, bus = [0.0], HealthBus()
    req = requester(bus, clock=lambda: now[0])
    assert req.wireless_disabled() is True
    for _ in range(10): assert req.wireless_disabled() is True
    assert len(bus.calls) == 2 and all(call.method != "RequestScan" for call, _ in bus.calls)
    now[0], bus.enabled = 5.0, True
    assert req.wireless_disabled() is False


def test_hardware_idle_blocks_display_and_clear_from_inventory(tmp_path):
    from tests.test_radio_assignments import USB
    from tests.test_ui import make_app
    from tests.fakes import Hardware
    from quartermaster.ui.screens.hardware import Hardware as Screen
    adapter = dict(USB, wifi_health={"rfkill": "hard", "admin_up": False})
    app = make_app(tmp_path, hw=Hardware(adapters=[adapter]))
    def card(): return next(c for c in Screen().cards(app) if c.get("radio") == adapter)
    assert str(card()["detail"]) == wifi_health.HARD and not card()["bands"]
    adapter["wifi_health"] = {"rfkill": "", "admin_up": True}
    assert "detail" not in card() and card()["bands"] == USB["bands"]
