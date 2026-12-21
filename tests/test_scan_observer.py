"""Scheduling evidence follows the completed request, never refreshed discovery."""

from types import SimpleNamespace

import pytest

from quartermaster.radio.wifi import AdapterScanner, ScanUnavailable
from quartermaster.system import performance


def scanner(adapter, clock=lambda: 10.0):
    return AdapterScanner(adapter, clock=clock, requester=SimpleNamespace(close=lambda: None),
                          health_reader=lambda *args: {"rfkill": "", "admin_up": True})


def test_observer_uses_original_callback_and_pinned_effective_request():
    seen, newer = [], []
    elapsed = [10.0]
    original = dict(interface="wlan1", radio_id="old", bands=["5"], freqs=[5180],
                    scan_observer=lambda *args: seen.append(args))

    class Plan:
        def prepare(self, source, halt):
            return dict(source, scan_freqs=[5180], scan_bands=["5"], scan_policy="popular-priority")

    original["scan_plan"] = Plan()
    subject = scanner(original, lambda: elapsed[0])
    results = [object()]

    def complete():
        # Simulate hotplug discovery replacing the fleet entry mid-sweep.
        subject.adapter = dict(interface="wlan1", radio_id="new", bands=["6"], freqs=[5955],
                               scan_observer=lambda *args: newer.append(args))
        elapsed[0] = 11.25
        subject._scan_outcome = "completed"
        return results

    subject._scan = complete
    assert subject.scan() is results
    observed, outcome, duration = seen.pop()
    assert not newer and not seen
    assert observed["radio_id"] == "old" and observed["scan_policy"] == "popular-priority"
    assert observed["freqs"] == observed["scan_freqs"] == (5180,)
    assert observed["bands"] == observed["scan_bands"] == ("5",)
    assert outcome == "completed" and duration == 1.25
    assert original["freqs"] == [5180] and original["bands"] == ["5"]
    assert subject.scan_adapter is subject.adapter


@pytest.mark.parametrize("outcome", ["completed", "aborted", "deadline", "polled", "unverified"])
def test_observer_does_not_promote_unverified_scan_outcomes(outcome):
    seen = []
    subject = scanner(dict(interface="wlan1", scan_observer=lambda *args: seen.append(args)))

    def run():
        subject._scan_outcome = outcome
        return []

    subject._scan = run
    subject.scan()
    assert seen[0][1] == outcome


@pytest.mark.parametrize("cancel_before", [True, False])
def test_cancelled_scan_cannot_supply_completed_evidence(cancel_before):
    seen = []
    subject = scanner(dict(interface="wlan1", scan_observer=lambda *args: seen.append(args)))

    def run():
        subject._scan_outcome = "completed"
        subject.halt.set()
        return []

    subject._scan = run
    if cancel_before:
        subject.halt.set()
    assert subject.scan() == []
    assert seen[0][1] == "cancelled"


def test_scan_failure_reaches_observer_without_losing_original_exception():
    seen = []
    subject = scanner(dict(interface="wlan1", scan_observer=lambda *args: seen.append(args)))
    error = ScanUnavailable("synthetic rejected scan")

    def fail():
        raise error

    subject._scan = fail
    with pytest.raises(ScanUnavailable) as caught:
        subject.scan()
    assert caught.value is error and seen[0][1] == "error"
    assert subject._scan_adapter is None


@pytest.mark.parametrize("failing", [False, True])
def test_observer_exception_cannot_change_scan_result_or_error(monkeypatch, failing):
    notes = []
    monkeypatch.setattr("quartermaster.radio.wifi.faults.note", notes.append)

    def broken(*args):
        raise ValueError("synthetic observer failure")

    subject = scanner(dict(interface="wlan1", scan_observer=broken))
    error, result = RuntimeError("scan failure"), [object()]

    def scan():
        if failing:
            raise error
        subject._scan_outcome = "completed"
        return result

    subject._scan = scan
    if failing:
        with pytest.raises(RuntimeError) as caught:
            subject.scan()
        assert caught.value is error
    else:
        assert subject.scan() is result
    assert notes == ["Reporting coordinated Wi-Fi scan completion"]
    assert subject._scan_adapter is None


def test_ordinary_auto_adds_no_observer_clock_work():
    calls = []
    subject = scanner(dict(interface="wlan1"), lambda: calls.append(1) or 10.0)
    subject._health_error = lambda: ""
    subject._scan = lambda: []
    assert subject.scan() == [] and not calls


def test_coordinated_evidence_survives_save_without_radio_identities(tmp_path):
    status = dict(state="active", policy="coordinated", anchor_age_seconds=2.27,
                  anchor_interface="private-radio", interface="private-booster", radio_id="private-id")
    expected = dict(state="active", policy="coordinated", anchor_age_seconds=2.3)
    assert performance.channel_priority_snapshot(status) == expected
    log = tmp_path / "synthetic.wigle.csv"
    performance.write(performance.path_for(log), dict(schema=1, channel_priority=performance.channel_priority_snapshot(status)))
    assert performance.read(log)["channel_priority"] == expected
    assert "private" not in performance.path_for(log).read_text()


@pytest.mark.parametrize("invalid", [True, -1, "1", [], {}, float("nan"), float("inf"), 10 ** 400])
def test_invalid_anchor_age_is_omitted(invalid):
    status = dict(state="active", policy="coordinated", anchor_age_seconds=invalid)
    assert performance.channel_priority_snapshot(status) == dict(state="active", policy="coordinated")


@pytest.mark.parametrize("policy", ["popular", "private", None, [], {}])
def test_unrecognized_policy_cannot_add_coordinated_evidence(policy):
    status = dict(state="active", policy=policy, anchor_age_seconds=2)
    assert performance.channel_priority_snapshot(status) == dict(state="active")
