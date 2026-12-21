"""Empty shared work never turns into a full scan or a fake completed sweep."""

from types import SimpleNamespace
import threading

import pytest

from quartermaster.radio.wifi import AdapterScanner, WifiFleet, ScanUnavailable


def make_scanner(source):
    return AdapterScanner(source, clock=lambda: 10.0,
        requester=SimpleNamespace(close=lambda: None),
        health_reader=lambda *args: {"rfkill": "", "admin_up": True})


@pytest.mark.parametrize("marked", [False, True])
def test_only_an_explicit_shared_idle_plan_can_skip_the_radio(marked):
    calls, seen = [], []

    class Plan:
        def prepare(self, source, halt):
            return dict(source, scan_policy="shared-idle", scan_freqs=(), scan_bands=[])

    source = dict(interface="wlan1", bands=["2.4", "5", "6"], scan_plan=Plan(),
                  scan_observer=lambda *args: seen.append(args))
    if marked:
        source["shared_scan"] = True
    subject = make_scanner(source)

    def run():
        calls.append(True)
        subject._scan_outcome = "completed"
        return []

    subject._scan = run
    assert subject.scan() == []
    assert calls == ([] if marked else [True])
    assert seen[0][1] == ("unverified" if marked else "completed")
    assert subject.active_bands == []


def test_failed_shared_request_clears_the_previous_active_bands():
    errors = []

    class Plan:
        def prepare(self, source, halt):
            raise ScanUnavailable("Synthetic acquisition pending")

        def failed(self, adapter, error):
            errors.append(error)

    subject = make_scanner(dict(interface="wlan1", shared_scan=True, scan_plan=Plan()))
    subject.active_policy, subject.active_bands = "selected-bands", ["5", "6"]
    with pytest.raises(ScanUnavailable):
        subject.scan()
    assert len(errors) == 1
    assert subject.active_policy == "shared-pending" and subject.active_bands == []


def test_expected_handoff_wait_is_not_reported_as_a_failed_request():
    class Waiting(RuntimeError):
        shared_scan_pending = True

    class Plan:
        def prepare(self, source, halt):
            raise Waiting("Synthetic handoff")

        def failed(self, *args):
            pytest.fail("A handoff wait is not a failed scan")

    subject = make_scanner(dict(interface="wlan1", shared_scan=True, scan_plan=Plan()))
    subject.active_bands = ["5"]
    assert subject.scan() == []
    assert subject.active_policy == "shared-waiting" and subject.active_bands == []
    assert subject.last_scan_outcome == "unverified"


@pytest.mark.parametrize("policy", ["auto", "selected-bands", "shared-idle", "shared-waiting"])
def test_fleet_does_not_count_idle_as_a_success_or_deliver_an_empty_batch(policy):
    measured, delivered = [], []
    gone = threading.Event()

    class Once:
        def is_set(self):
            return gone.is_set()

        def wait(self, _):
            gone.set()
            return True

    subject = object.__new__(WifiFleet)
    subject.clock = lambda: 1.0
    subject.stopped = threading.Event()
    subject.interval, subject.spacing = 0.0, {}
    subject.performance = SimpleNamespace(sweep=lambda *args, **kwargs: measured.append((args, kwargs)))
    subject.sink = lambda *args: delivered.append(args)
    scanner = SimpleNamespace(scan=lambda: [], interface="wlan1", adapter={"interface": "wlan1"},
                              active_policy=policy, last_scan_outcome="unverified", last_error="")
    subject._loop(scanner, Once())
    assert len(measured) == len(delivered) == (0 if policy in ("shared-idle", "shared-waiting") else 1)
    assert scanner.last_error == ""
