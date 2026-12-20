"""Managed-mode high-band scans keep one owner until kernel completion is proved."""

from collections import deque
import errno
import json
from pathlib import Path
import subprocess
import threading

import pytest

from tests.test_radiod import Radios, ask, radiod


class Events:
    def __init__(self):
        self.completed = True
        self.waiting = None
        self.closed = False
        self.calls = []

    def discard(self):
        self.calls.append("discard")

    def wait(self, ifindex, seconds):
        self.calls.append((ifindex, seconds))
        if self.waiting is not None:
            self.waiting[0].set()
            assert self.waiting[1].wait(5)
        if isinstance(self.completed, Exception):
            raise self.completed
        return self.completed

    def close(self):
        self.closed = True


class OwnedRadios(Radios):
    def __init__(self, root):
        super().__init__(root)
        self.unmanaged = True
        self.connected = False
        self.abort = deque()
        self.events = Events()
        self.ipv6 = self.root / "ipv6_route"
        self.ipv6.write_text("")
        for index, iface in enumerate(self.links, 1):
            (self.net / iface / "ifindex").write_text(str(index))
            (self.net / iface / "flags").write_text("0x0")

    def system(self):
        system = super().system()
        system.ipv6_route = str(self.ipv6)
        system.nm_unmanaged = lambda iface: self.unmanaged
        system.scan_events = lambda: self.events
        return system

    def run(self, args, **kwargs):
        words = [Path(args[0]).name] + args[1:]
        if len(words) >= 5 and words[:2] == ["iw", "dev"] and words[3:] == ["scan", "abort"]:
            self.calls.append(words)
            code, err = self.abort.popleft() if self.abort else (1, "command failed: No such file or directory (-2)")
            return subprocess.CompletedProcess(args, code, "", err)
        if len(words) == 5 and words[:3] == ["ip", "link", "set"]:
            self.calls.append(words)
            (self.net / words[3] / "flags").write_text("0x1" if words[4] == "up" else "0x0")
            return subprocess.CompletedProcess(args, 0, "", "")
        if words == ["iw", "dev", "wlan1", "link"] and self.connected:
            self.calls.append(words)
            return subprocess.CompletedProcess(args, 0, "Connected to 00:11:22:33:44:55\n", "")
        return super().run(args, **kwargs)


@pytest.fixture
def owned(tmp_path):
    radios = OwnedRadios(tmp_path)
    helper = radiod.Helper(radios.system(), str(tmp_path / "helper-state.json"))
    sess = helper.open_session(lambda _: None)
    return radios, helper, sess


def start_request(sess, **changes):
    expected = {"expected_phy": "phy1", "expected_ifindex": 2}
    expected.update(changes)
    return ask(sess, cmd="exclusive_start", iface="wlan1", **expected)


def start(owned):
    assert start_request(owned[2]) == {"settled": True, "ok": True}


def test_owned_scan_is_managed_type_triggers_then_matches_completion_then_dumps(owned):
    radios, helper, sess = owned
    assert "exclusive_scan_v1" in ask(sess, cmd="hello")["features"]
    start(owned)
    result = ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180, 5955])
    assert result["ok"] and "Harbor" in result["text"]
    assert ["iw", "dev", "wlan1", "scan", "trigger", "freq", "5180", "5955"] in radios.calls
    assert radios.calls[-1] == ["iw", "dev", "wlan1", "scan", "dump"]
    assert radios.events.calls[0] == "discard" and radios.events.calls[1][0] == 2
    assert radios.links["wlan1"] == "managed"
    assert ask(sess, cmd="exclusive_release", iface="wlan1")["settled"]
    assert radios.events.closed and not helper.exclusive
    assert (radios.net / "wlan1" / "flags").read_text() == "0x0"
    assert json.loads(Path(helper.state_path).read_text()) == []


def test_helper_discovery_reports_current_kernel_interface_index(owned):
    radios, _, sess = owned
    report = {a["interface"]: a for a in ask(sess, cmd="adapters")["adapters"]}
    assert report["wlan1"]["phy"] == "phy1" and report["wlan1"]["ifindex"] == 2
    (radios.net / "wlan1" / "ifindex").write_text("77")
    refreshed = {a["interface"]: a for a in ask(sess, cmd="adapters")["adapters"]}
    assert refreshed["wlan1"]["ifindex"] == 77


@pytest.mark.parametrize("changed", ["phy", "ifindex"])
def test_reused_interface_after_discovery_is_refused_before_helper_mutations(owned, changed):
    radios, helper, sess = owned
    selected = next(a for a in ask(sess, cmd="adapters")["adapters"] if a["interface"] == "wlan1")
    if changed == "phy":
        (radios.net / "wlan1" / "phy80211" / "name").write_text("phy9")
    else:
        (radios.net / "wlan1" / "ifindex").write_text("77")
    before = list(radios.calls)
    result = start_request(sess, expected_phy=selected["phy"], expected_ifindex=selected["ifindex"])
    assert not result["ok"] and "identity changed" in result["error"]
    assert radios.calls == before and not helper.exclusive
    assert (radios.net / "wlan1" / "flags").read_text() == "0x0"


@pytest.mark.parametrize("expected", [{"expected_phy": None}, {"expected_phy": "phy9"},
                                      {"expected_ifindex": None}, {"expected_ifindex": True},
                                      {"expected_ifindex": 0}, {"expected_ifindex": "2"}])
def test_exclusive_start_requires_valid_expected_kernel_identity(owned, expected):
    radios, helper, sess = owned
    assert not start_request(sess, **expected)["ok"]
    assert not helper.exclusive and not radios.calls


def test_exclusive_start_cannot_omit_expected_kernel_identity(owned):
    radios, _, sess = owned
    assert not ask(sess, cmd="exclusive_start", iface="wlan1")["ok"]
    assert not radios.calls


@pytest.mark.parametrize("case", ["managed", "connected", "route4", "route6", "routes-unknown", "ap"])
def test_start_refuses_unowned_connected_routed_unknown_or_nonstation_device(owned, case):
    radios, _, sess = owned
    if case == "managed":
        radios.unmanaged = False
    elif case == "connected":
        radios.connected = True
    elif case == "route4":
        radios.route.write_text("Iface Destination Gateway\nwlan1 00000000 01010101\n")
    elif case == "route6":
        radios.ipv6.write_text("%s 00 %s 00 %s 0 0 0 0 wlan1\n" % ("0" * 32, "0" * 32, "0" * 32))
    elif case == "routes-unknown":
        radios.ipv6.unlink()
    elif case == "ap":
        radios.links["wlan1"] = "AP"
    assert not start_request(sess)["ok"]
    assert ["ip", "link", "set", "wlan1", "up"] not in radios.calls
    assert not any("trigger" in row for row in radios.calls)


@pytest.mark.parametrize("code,err", [(1, "command failed (-95)"), (1, "command failed (-105)"),
                                      (1, "tool failed"), (1, "command failed (-12)")])
def test_unknown_or_unsupported_abort_never_claims_idle(owned, code, err):
    radios, helper, sess = owned
    radios.abort.append((code, err))
    assert not start_request(sess)["ok"]
    assert not helper.exclusive
    assert (radios.net / "wlan1" / "flags").read_text() == "0x0"
    assert not any("trigger" in row for row in radios.calls)
    # Release is an ordered same-session barrier after this failed attempt.
    assert ask(sess, cmd="exclusive_release", iface="wlan1")["settled"]
    other = helper.open_session(lambda _: None)
    assert not ask(other, cmd="exclusive_release", iface="wlan1")["ok"]


def test_abort_ack_is_pending_until_kernel_reports_no_scan(owned, monkeypatch):
    radios, _, _ = owned
    radios.abort.extend([(0, ""), (0, ""), (1, "command failed (-2)")])
    monkeypatch.setattr(radiod.time, "sleep", lambda _: None)
    start(owned)
    assert sum(row[-2:] == ["scan", "abort"] for row in radios.calls) == 3


def test_other_sessions_and_monitor_mode_cannot_use_reserved_phy(owned):
    radios, helper, sess = owned
    start(owned)
    second = helper.open_session(lambda _: None)
    for command in ("scan", "exclusive_start", "monitor_start"):
        result = start_request(second) if command == "exclusive_start" else ask(second, cmd=command, iface="wlan1")
        assert not result["ok"] and "busy" in result["error"]
    assert ask(second, cmd="scan", iface="wlan2")["ok"]
    assert not ask(second, cmd="exclusive_release", iface="wlan1")["ok"]
    assert not ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=None)["ok"]
    assert not ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[2467])["ok"]
    assert not any(row[-1:] == ["2467"] for row in radios.calls)


def test_release_waits_for_own_scan_before_its_idle_barrier(owned):
    radios, _, sess = owned
    start(owned)
    entered, finish = threading.Event(), threading.Event()
    radios.events.waiting = entered, finish
    scan_result, release_result = [], []
    scanner = threading.Thread(target=lambda: scan_result.append(ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])))
    scanner.start()
    assert entered.wait(2)
    releaser = threading.Thread(target=lambda: release_result.append(ask(sess, cmd="exclusive_release", iface="wlan1")))
    releaser.start()
    assert not release_result and not radios.events.closed
    assert not ask(sess, cmd="scan", iface="wlan1")["ok"]
    finish.set()
    scanner.join(3)
    releaser.join(3)
    assert scan_result[0]["ok"] and release_result[0]["settled"]
    dump = radios.calls.index(["iw", "dev", "wlan1", "scan", "dump"])
    assert ["iw", "dev", "wlan1", "scan", "abort"] in radios.calls[dump + 1:]


def test_start_reserves_phy_before_slow_ownership_preflight(owned):
    radios, helper, sess = owned
    entered, proceed = threading.Event(), threading.Event()
    original = helper.system.scan_safe
    def waiting(*args):
        entered.set()
        assert proceed.wait(5)
        return original(*args)
    helper.system.scan_safe = waiting
    result = []
    starter = threading.Thread(target=lambda: result.append(start_request(sess)))
    starter.start()
    assert entered.wait(2)
    second = helper.open_session(lambda _: None)
    assert not start_request(second)["ok"]
    assert not ask(second, cmd="exclusive_release", iface="wlan1")["ok"]
    assert not ask(second, cmd="scan", iface="wlan1")["ok"]
    assert ["ip", "link", "set", "wlan1", "up"] not in radios.calls
    proceed.set()
    starter.join(3)
    assert result[0]["settled"]


def test_timeout_does_not_prove_idle_and_failed_release_is_journaled(owned):
    radios, helper, sess = owned
    start(owned)
    radios.events.completed = OSError(errno.ETIMEDOUT, "scan completion timed out")
    assert not ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]
    assert not sess.exclusives["wlan1"]["settled"]
    radios.abort.extend([(1, "command failed (-95)"), (1, "command failed (-95)")])
    assert not ask(sess, cmd="exclusive_release", iface="wlan1")["ok"]
    helper.close_session(sess)
    saved = json.loads(Path(helper.state_path).read_text())
    assert saved[0]["kind"] == "exclusive" and saved[0]["up"] is False
    assert "phy1" in helper.exclusive
    later = helper.open_session(lambda _: None)
    assert start_request(later)["settled"]
    assert ask(later, cmd="exclusive_release", iface="wlan1")["settled"]


def test_successful_completion_allows_read_only_release_after_user_reclaims_nm(owned):
    radios, helper, sess = owned
    start(owned)
    assert ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]
    radios.unmanaged = False
    radios.connected = True
    before = list(radios.calls)
    assert ask(sess, cmd="exclusive_release", iface="wlan1")["settled"]
    assert radios.calls == before and not helper.exclusive
    assert (radios.net / "wlan1" / "flags").read_text() == "0x1"


def test_uncertain_scan_never_aborts_or_restores_link_after_user_reclaims_nm(owned):
    radios, helper, sess = owned
    start(owned)
    radios.events.completed = OSError(errno.ETIMEDOUT, "scan completion timed out")
    assert not ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]
    radios.unmanaged = False
    before = list(radios.calls)
    assert not ask(sess, cmd="exclusive_release", iface="wlan1")["ok"]
    assert radios.calls == before and helper.exclusive


def test_replaced_interface_never_gets_abort_or_link_changes(owned):
    radios, _, sess = owned
    start(owned)
    (radios.net / "wlan1" / "ifindex").write_text("99")
    before = list(radios.calls)
    assert not ask(sess, cmd="exclusive_release", iface="wlan1")["ok"]
    assert radios.calls == before


def test_restart_recovery_restores_original_link_and_retains_failed_recovery(owned):
    radios, helper, _ = owned
    start(owned)
    radios.abort.append((1, "command failed (-95)"))
    replacement = radiod.Helper(radios.system(), helper.state_path)
    replacement.recover()
    assert replacement.scan_recovery and json.loads(Path(helper.state_path).read_text())
    replacement.recover()
    assert not replacement.scan_recovery and json.loads(Path(helper.state_path).read_text()) == []
    assert (radios.net / "wlan1" / "flags").read_text() == "0x0"


def test_unwritable_recovery_journal_blocks_before_link_mutation(owned, monkeypatch):
    radios, helper, sess = owned
    def fail(*_):
        raise OSError("write refused")
    monkeypatch.setattr(radiod.os, "replace", fail)
    assert not start_request(sess)["ok"]
    assert not helper.exclusive
    assert ["ip", "link", "set", "wlan1", "up"] not in radios.calls


def integrated_lease(owned):
    """Use the real worker lease with the real helper session, replacing only OS calls."""
    from quartermaster.radio import managed_scan
    from quartermaster.radio.helper_client import HelperError
    from tests.test_managed_scan import Journal, System
    radios, helper, sess = owned
    order, journal = [], Journal()
    system = System(journal, order)
    system.ident[-1] = 2
    helper.system.nm_unmanaged = lambda iface: not system.props["Managed"] and system.props["State"] == 10

    class Client:
        features = {managed_scan.FEATURE}
        def __init__(self, session):
            self.session = session
        def request(self, command, **args):
            args.pop("timeout", None)
            order.append(command)
            result = ask(self.session, cmd=command, **args)
            if not result["ok"]:
                raise HelperError(result["error"])
            return result
        def close(self):
            helper.close_session(self.session)
            order.append("helper-close")

    client = Client(sess)
    lease = managed_scan.Lease(system, journal, connect=lambda: (client, "ready", ""), sleep=lambda _: None)
    return lease, system, journal, client, order, Client


def test_real_lease_and_helper_restore_after_clean_unsupported_start(owned):
    from quartermaster.radio.helper_client import HelperError
    radios, helper, _ = owned
    lease, system, journal, _, order, _ = integrated_lease(owned)
    radios.abort.append((1, "command failed (-95)"))
    with pytest.raises(HelperError):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=2)
    assert journal.rows[0]["start_sent"] and not system.props["Managed"]
    assert lease.close()
    assert not journal.rows and system.props["Managed"] and not helper.exclusive
    assert order.index("exclusive_release") < order.index("managed:True")
    assert not any("trigger" in call for call in radios.calls)


def test_real_lease_and_helper_complete_scan_before_restoring_nm(owned):
    lease, system, journal, _, order, _ = integrated_lease(owned)
    assert lease.open("wlan1", expected_phy="phy1", expected_ifindex=2)["state"] == "ready"
    assert "Harbor" in lease.scan([5180, 5955])["text"]
    assert lease.close()
    assert system.props["Managed"] and not journal.rows
    assert order.index("exclusive_scan") < order.index("exclusive_release") < order.index("managed:True")


def test_new_real_worker_recovers_old_helper_reservation_before_nm_restore(owned):
    from quartermaster.radio import managed_scan
    from quartermaster.radio.helper_client import HelperError
    radios, helper, _ = owned
    lease, system, journal, client, order, client_type = integrated_lease(owned)
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=2)
    radios.events.completed = OSError(errno.ETIMEDOUT, "scan completion timed out")
    with pytest.raises(HelperError):
        lease.scan([5180])
    radios.abort.append((1, "command failed (-95)"))
    client.close()  # EOF after worker death; its initial cleanup cannot yet prove idle.
    assert helper.exclusive and journal.rows and not system.props["Managed"]
    next_client = client_type(helper.open_session(lambda _: None))
    recovered = managed_scan.Lease(system, journal, connect=lambda: (next_client, "ready", ""))
    assert recovered.close()
    assert not journal.rows and not helper.exclusive and system.props["Managed"]
    assert order[-4:] == ["exclusive_start", "exclusive_release", "managed:True", "helper-close"]


def test_real_worker_honors_nm_override_after_matching_completion_without_link_changes(owned):
    radios, _, _ = owned
    lease, system, journal, _, _, _ = integrated_lease(owned)
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=2)
    lease.scan([5180, 5955])
    system.props.update(Managed=True, State=100, ActiveConnection="/connection/8")
    radios.connected = True
    before = list(radios.calls)
    assert lease.close()
    assert not journal.rows and system.changes[-1][-1] is False
    assert radios.calls == before
