"""Tuning is owned, reversible and serialized with a managed scan lease."""

import json
from pathlib import Path
import subprocess
import threading

import pytest

from tests.test_exclusive_scans import OwnedRadios, start, start_request
from tests.test_radiod import ask, radiod


@pytest.fixture
def owned(tmp_path):
    radios = OwnedRadios(tmp_path)
    helper = radiod.Helper(radios.system(), str(tmp_path / "helper-state.json"))
    session = helper.open_session(lambda _: None)
    return radios, helper, session


def tune(session, enabled=True):
    return ask(session, cmd="exclusive_tune", iface="wlan1", enabled=enabled)


def writes(radios):
    return [row for row in radios.calls if row[:4] == ["iw", "dev", "wlan1", "set"]]


def journal(helper):
    return json.loads(Path(helper.state_path).read_text())


def test_feature_and_exact_boolean_arguments(owned):
    radios, _, session = owned
    assert "exclusive_tuning_v1" in ask(session, cmd="hello")["features"]
    assert not ask(session, cmd="exclusive_tune", iface="wlan1")["ok"]
    for value in (None, 0, 1, "true", [], {}):
        assert not tune(session, value)["ok"]
    assert not writes(radios)


def test_only_current_exclusive_owner_can_tune_and_false_is_harmless(owned):
    radios, helper, session = owned
    assert not tune(session)["ok"]
    start(owned)
    other = helper.open_session(lambda _: None)
    assert not tune(other)["ok"]
    assert tune(session, False) == {"ok": True, "state": "eased"}
    assert not writes(radios)


@pytest.mark.parametrize("original", ["on", "off"])
def test_apply_is_durable_before_writes_and_restores_before_link_release(owned, original):
    radios, helper, session = owned
    radios.power_save["wlan1"] = original
    start(owned)
    run = helper.system.run
    def recorded(*args, **kwargs):
        if args[:4] == ("iw", "dev", "wlan1", "set"):
            row = journal(helper)[0]
            assert row["tuning"] == {"power_save": original}
            assert (row["phy"], row["mac"], row["ifindex"]) == ("phy1", "00:c0:ca:00:00:01", 2)
        return run(*args, **kwargs)
    helper.system.run = recorded
    result = tune(session)
    assert result == {"ok": True, "state": "applied", "power_save": "off", "txpower": 20.0, "limit": 20.0}
    before = len(writes(radios))
    assert tune(session) == result and len(writes(radios)) == before
    assert ask(session, cmd="exclusive_release", iface="wlan1")["settled"]
    assert radios.power_save["wlan1"] == original and radios.txpower["wlan1"] == 3.0
    assert radios.calls.index(["iw", "dev", "wlan1", "set", "power_save", original], before) < \
        radios.calls.index(["ip", "link", "set", "wlan1", "down"])
    assert not helper.exclusive and journal(helper) == []


@pytest.mark.parametrize("unknown", ["power", "txpower", "limits", "journal"])
def test_unknown_snapshot_declines_without_tuning_writes(owned, unknown):
    radios, helper, session = owned
    start(owned)
    if unknown == "power":
        helper.system.scan_power_save = lambda _: None
    elif unknown == "txpower":
        info = helper.system.dev_info
        helper.system.dev_info = lambda name: dict(info(name), txpower=None)
    elif unknown == "limits":
        helper.system.phy_info = lambda _: {"freqs": {}}
    else:
        helper.state_path = None
    assert tune(session) == {"ok": True, "state": "declined"}
    assert not writes(radios) and "tuning" not in session.exclusives["wlan1"]


@pytest.mark.parametrize("output,code,expected", [("Power save: off\n", 0, "off"),
    ("Power save: on\n", 0, "on"), ("", 0, None), ("unsupported", 0, None),
    ("Power save: on\n", 1, None), ("Power save: off\ntrailing", 0, None)])
def test_snapshot_requires_explicit_power_save_readback(owned, output, code, expected):
    _, helper, _ = owned
    helper.system.run = lambda *a, **kw: (code, output, "")
    assert helper.system.scan_power_save("wlan1") == expected


@pytest.mark.parametrize("failed", [("power_save", "off"), ("txpower", "auto"), ("txpower", "limit", 2000)])
@pytest.mark.parametrize("timeout_after_apply", [False, True])
def test_partial_mutation_or_lost_reply_declines_only_after_verified_restore(owned, failed, timeout_after_apply):
    radios, helper, session = owned
    start(owned)
    run, pending = helper.system.run, [True]
    def failing(*args, **kwargs):
        if pending and args == ("iw", "dev", "wlan1", "set", *failed):
            pending.pop()
            if timeout_after_apply:
                run(*args, **kwargs)
                raise subprocess.TimeoutExpired("iw", 2)
            return (1, "", "rejected")
        return run(*args, **kwargs)
    helper.system.run = failing
    assert tune(session) == {"ok": True, "state": "declined"}
    assert radios.power_save["wlan1"] == "on"
    assert "tuning" not in session.exclusives["wlan1"] and "tuning" not in journal(helper)[0]
    assert ask(session, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]


def test_failed_restoration_retains_journal_and_blocks_new_scans_until_release(owned):
    radios, helper, session = owned
    start(owned)
    assert tune(session)["state"] == "applied"
    run = helper.system.run
    helper.system.run = lambda *a, **kw: (1, "", "rejected") if a == \
        ("iw", "dev", "wlan1", "set", "power_save", "on") else run(*a, **kw)
    assert not tune(session, False)["ok"]
    assert not ask(session, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]
    assert not ask(session, cmd="exclusive_release", iface="wlan1")["ok"]
    assert journal(helper)[0]["tuning"] == {"power_save": "on"}
    assert (radios.net / "wlan1" / "flags").read_text() == "0x1"
    helper.system.run = run
    assert ask(session, cmd="exclusive_release", iface="wlan1")["settled"]
    assert journal(helper) == []


def test_false_undo_is_idempotent_and_does_not_restore_the_link(owned):
    radios, helper, session = owned
    start(owned)
    tune(session)
    assert tune(session, False)["state"] == "eased"
    count = len(writes(radios))
    assert tune(session, False)["state"] == "eased" and len(writes(radios)) == count
    assert "tuning" not in journal(helper)[0]
    assert (radios.net / "wlan1" / "flags").read_text() == "0x1"


def test_ended_scan_thread_without_confirmed_kernel_completion_cannot_tune(owned):
    radios, _, session = owned
    start(owned)
    radios.events.completed = TimeoutError("no matching completion")
    assert not ask(session, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]
    assert session.exclusives["wlan1"]["done"].is_set()
    assert not session.exclusives["wlan1"]["settled"]
    assert not tune(session)["ok"] and not writes(radios)


@pytest.mark.parametrize("malformed", [None, {}, {"power_save": "maybe"}, {"power_save": "on", "extra": True}])
def test_malformed_tuning_recovery_is_retained_without_power_writes(owned, malformed):
    radios, helper, _ = owned
    start(owned)
    rows = journal(helper)
    rows[0]["tuning"] = malformed
    Path(helper.state_path).write_text(json.dumps(rows))
    restarted = radiod.Helper(radios.system(), helper.state_path)
    restarted.recover()
    assert not writes(radios) and restarted.scan_recovery
    assert journal(helper)[0]["tuning"] == malformed


@pytest.mark.parametrize("replacement", ["phy", "mac", "ifindex"])
def test_replacement_never_receives_old_tuning_restore(owned, replacement):
    radios, helper, session = owned
    start(owned)
    tune(session)
    changed = {"phy": ("phy80211/name", "phy9"), "mac": ("address", "00:c0:ca:99:99:99"),
               "ifindex": ("ifindex", "99")}[replacement]
    (radios.net / "wlan1" / changed[0]).write_text(changed[1])
    before = list(writes(radios))
    assert not tune(session, False)["ok"]
    assert not ask(session, cmd="exclusive_release", iface="wlan1")["ok"]
    restarted = radiod.Helper(radios.system(), helper.state_path)
    restarted.recover()
    assert writes(radios) == before and restarted.scan_recovery
    assert journal(helper)[0]["tuning"] == {"power_save": "on"}


def test_networkmanager_reclaim_is_not_overridden_to_undo_tuning(owned):
    radios, helper, session = owned
    start(owned)
    tune(session)
    radios.unmanaged = False
    before = list(writes(radios))
    assert not tune(session, False)["ok"]
    assert not ask(session, cmd="exclusive_release", iface="wlan1")["ok"]
    assert writes(radios) == before and journal(helper)[0]["tuning"]


def test_helper_restart_restores_same_identity_before_original_link_state(owned):
    radios, helper, session = owned
    start(owned)
    tune(session)
    restarted = radiod.Helper(radios.system(), helper.state_path)
    restarted.recover()
    assert radios.power_save["wlan1"] == "on" and radios.txpower["wlan1"] == 3.0
    assert (radios.net / "wlan1" / "flags").read_text() == "0x0"
    assert not restarted.scan_recovery and journal(helper) == []


def test_journal_failure_before_mutation_makes_no_tuning_write(owned):
    radios, helper, session = owned
    start(owned)
    def unavailable(strict=False):
        raise radiod.Refused("journal unavailable")
    helper.remember = unavailable
    assert not tune(session)["ok"]
    assert not writes(radios)


def test_journal_failure_after_restoration_retains_obligation(owned):
    _, helper, session = owned
    start(owned)
    tune(session)
    remember = helper.remember
    def unavailable(strict=False):
        if strict:
            raise radiod.Refused("journal unavailable")
        return remember(strict)
    helper.remember = unavailable
    assert not tune(session, False)["ok"]
    assert session.exclusives["wlan1"]["tuning"] == {"power_save": "on"}
    assert journal(helper)[0]["tuning"] == {"power_save": "on"}
    helper.remember = remember
    assert ask(session, cmd="exclusive_release", iface="wlan1")["settled"]


def test_tuning_cannot_overlap_a_scan_and_other_radio_can_continue(owned):
    radios, helper, session = owned
    start(owned)
    entered, finish = threading.Event(), threading.Event()
    radios.events.waiting = entered, finish
    answer = []
    thread = threading.Thread(target=lambda: answer.append(ask(session, cmd="exclusive_scan", iface="wlan1", freqs=[5180])))
    thread.start()
    try:
        assert entered.wait(2)
        assert not tune(session)["ok"] and not writes(radios)
        other = helper.open_session(lambda _: None)
        assert ask(other, cmd="scan", iface="wlan2")["ok"]
    finally:
        finish.set()
        thread.join(3)
    assert answer[0]["ok"]


def test_scan_and_legacy_tune_cannot_enter_during_tuning_and_release_waits(owned):
    radios, helper, session = owned
    start(owned)
    entered, finish = threading.Event(), threading.Event()
    run = helper.system.run
    def waiting(*args, **kwargs):
        if args == ("iw", "dev", "wlan1", "set", "power_save", "off"):
            entered.set()
            assert finish.wait(5)
        return run(*args, **kwargs)
    helper.system.run = waiting
    tuned, released = [], []
    tuner = threading.Thread(target=lambda: tuned.append(tune(session)))
    releaser = threading.Thread(target=lambda: released.append(ask(session, cmd="exclusive_release", iface="wlan1")))
    tuner.start()
    try:
        assert entered.wait(2)
        assert not ask(session, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]
        other = helper.open_session(lambda _: None)
        assert not ask(other, cmd="tune", iface="wlan1")["ok"]
        releaser.start()
        assert not released and not radios.events.closed
    finally:
        finish.set()
        tuner.join(3)
        if releaser.ident is not None:
            releaser.join(3)
    assert tuned[0]["state"] == "applied" and released[0]["settled"]


def test_legacy_tuning_record_must_be_released_before_exclusive_start(owned):
    radios, helper, session = owned
    other = helper.open_session(lambda _: None)
    assert ask(other, cmd="tune", iface="wlan1")["ok"]
    assert not start_request(session)["ok"] and not helper.exclusive
    assert ask(other, cmd="untune", iface="wlan1")["ok"]
    start(owned)
    assert not ask(other, cmd="tune", iface="wlan1")["ok"]
    assert radios.links["wlan1"] == "managed"


def test_session_close_drains_tuning_without_touching_internal_or_other_usb(owned):
    radios, helper, session = owned
    start(owned)
    tune(session)
    helper.close_session(session)
    assert radios.power_save["wlan1"] == "on" and journal(helper) == []
    assert not any(row[:2] == ["iw", "dev"] and row[2] != "wlan1" and row[3:4] == ["set"]
                   for row in radios.calls)


@pytest.mark.parametrize("same_session", [True, False])
def test_legacy_close_during_scan_retains_undo_and_restores_when_scan_settles(owned, same_session):
    radios, helper, tuned = owned
    assert ask(tuned, cmd="tune", iface="wlan1")["ok"]
    scanner = tuned if same_session else helper.open_session(lambda _: None)
    entered, finish = threading.Event(), threading.Event()
    run, results = helper.system.run, []
    def waiting(*args, **kwargs):
        if args[:4] == ("iw", "dev", "wlan1", "scan"):
            entered.set()
            assert finish.wait(5)
        return run(*args, **kwargs)
    helper.system.run = waiting
    worker = threading.Thread(target=lambda: results.append(ask(scanner, cmd="scan", iface="wlan1")))
    worker.start()
    try:
        assert entered.wait(2)
        before = len(writes(radios))
        helper.close_session(tuned)
        helper.close_session(tuned)  # Repeated close cannot discard or mutate pending undo.
        assert tuned.closed and tuned in helper.sessions
        assert len(writes(radios)) == before and radios.power_save["wlan1"] == "off"
        assert journal(helper)[0]["power_save"] == "on"
        assert journal(helper)[0]["identity"]["ifindex"] == 2
        other = helper.open_session(lambda _: None)
        assert other is not None  # Retained undo consumes no live-client capacity.
        assert ask(other, cmd="scan", iface="wlan2")["ok"]
        assert not ask(other, cmd="tune", iface="wlan1")["ok"]
        assert not start_request(other)["ok"]
    finally:
        finish.set()
        worker.join(3)
    assert not worker.is_alive() and results[0]["ok"]
    assert radios.power_save["wlan1"] == "on" and not tuned.tuned
    assert tuned not in helper.sessions and journal(helper) == []
    assert ask(other, cmd="scan", iface="wlan1")["ok"]


def test_legacy_failed_cleanup_stays_journaled_blocks_same_radio_and_recovers_on_restart(owned):
    radios, helper, session = owned
    assert ask(session, cmd="tune", iface="wlan1")["ok"]
    radios.fail.add(("iw", "dev", "wlan1", "set"))
    helper.close_session(session)
    assert session in helper.sessions and session.tuned
    assert journal(helper)[0]["power_save"] == "on"
    other = helper.open_session(lambda _: None)
    assert other is not None and ask(other, cmd="scan", iface="wlan2")["ok"]
    assert not ask(other, cmd="scan", iface="wlan1")["ok"]
    assert not ask(other, cmd="monitor_start", iface="wlan1")["ok"]
    assert not ask(other, cmd="tune", iface="wlan1")["ok"]
    assert not start_request(other)["ok"]
    restarted = radiod.Helper(radios.system(), helper.state_path)
    restarted.recover()
    assert journal(helper) and restarted.tuning_pending("phy1")
    radios.fail.clear()
    recovered_client = restarted.open_session(lambda _: None)
    assert recovered_client is not None
    assert radios.power_save["wlan1"] == "on" and journal(helper) == []
    assert not restarted.tuning_pending("phy1")


@pytest.mark.parametrize("field", ["phy", "mac", "ifindex"])
def test_legacy_pending_undo_does_not_write_a_replacement_device(owned, field):
    radios, helper, session = owned
    assert ask(session, cmd="tune", iface="wlan1")["ok"]
    radios.fail.add(("iw", "dev", "wlan1", "set"))
    helper.close_session(session)
    assert session.tuned
    path, value = {"phy": ("phy80211/name", "phy9"), "mac": ("address", "00:c0:ca:00:00:99"),
                   "ifindex": ("ifindex", "99")}[field]
    (radios.net / "wlan1" / path).write_text(value)
    radios.fail.clear()
    before = len(writes(radios))
    helper.close_session(session)
    assert len(writes(radios)) == before
    assert session not in helper.sessions and journal(helper) == []


def test_legacy_lost_restore_reply_retains_undo_until_one_later_retry(owned):
    radios, helper, session = owned
    assert ask(session, cmd="tune", iface="wlan1")["ok"]
    run, lost = helper.system.run, [True]
    def missing(*args, **kwargs):
        value = run(*args, **kwargs)
        if lost and args == ("iw", "dev", "wlan1", "set", "power_save", "on"):
            lost.pop()
            raise subprocess.TimeoutExpired("iw", 2)
        return value
    helper.system.run = missing
    helper.close_session(session)
    assert session.tuned and journal(helper) and radios.power_save["wlan1"] == "on"
    helper.close_session(session)
    assert not session.tuned and journal(helper) == []


def test_recovery_rejects_malformed_legacy_identity_without_writes(owned):
    radios, helper, _ = owned
    Path(helper.state_path).write_text(json.dumps([
        {"kind": "tune", "iface": "wlan1", "power_save": "on", "identity": ["phy1"]},
        {"kind": "tune", "iface": "wlan1", "power_save": "on", "identity": {
            "phy": "phy1", "mac": "00:c0:ca:00:00:01", "ifindex": True}}]))
    helper.recover()
    assert not writes(radios) and journal(helper) == []


def test_recovery_loads_all_undo_before_rewriting_journal(owned):
    radios, helper, session = owned
    assert ask(session, cmd="tune", iface="wlan1")["ok"]
    assert ask(session, cmd="tune", iface="wlan2")["ok"]
    restarted = radiod.Helper(radios.system(), helper.state_path)
    run = restarted.system.run
    def interrupted(*args, **kwargs):
        if args == ("iw", "dev", "wlan2", "set", "txpower", "auto"):
            assert any(e.get("iface") == "wlan2" for e in journal(restarted))
            raise KeyboardInterrupt("simulated termination during second restoration")
        return run(*args, **kwargs)
    restarted.system.run = interrupted
    with pytest.raises(KeyboardInterrupt):
        restarted.recover()
    assert radios.power_save["wlan1"] == "on" and radios.power_save["wlan2"] == "off"
    assert [e["iface"] for e in journal(restarted)] == ["wlan2"]
    final = radiod.Helper(radios.system(), helper.state_path)
    final.recover()
    assert radios.power_save["wlan2"] == "on" and journal(final) == []
