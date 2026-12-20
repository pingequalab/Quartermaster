"""Scan returns stay useful without being mislabeled as kernel completions."""

import json
import threading
from types import SimpleNamespace

import pytest

from quartermaster.radio import wifi
from quartermaster.system import performance
from quartermaster.system.scan_status import SCAN_OUTCOMES
from quartermaster.ui import gfx, screens
from quartermaster.ui.screens.performance import drive_rows, priority_rows
from tests.fakes import Display, Hardware
from tests.test_radio_assignments import USB
from tests.test_sweeps import IFACE, Radio, Told, names, scanner
from tests.test_ui import make_app


@pytest.fixture
def radio(monkeypatch):
    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    return Radio()


@pytest.mark.parametrize("aborted", [False, True])
def test_finish_and_abort_are_distinct_but_both_keep_fresh_networks(radio, aborted):
    held = scanner(radio)
    held.events = Told(radio)
    if aborted:
        radio.begin(100.0, lasts=1.0, aborted=True)
    assert names(held.scan()) == (["01"] if aborted else ["01", "03"])
    assert held.last_scan_outcome == ("aborted" if aborted else "completed")
    assert len(radio.asked) == (0 if aborted else 1) and held.sweeps == 1


def test_deadline_preserves_partial_handover_and_later_completion(radio):
    radio.sweep, radio.hears = 18.0, ((0.5, "01"), (9.0, "02"), (17.5, "03"))
    delivered = []
    held = scanner(radio)
    held.events, held.handover = Told(radio), lambda rows: delivered.extend(names(rows))
    delivered.extend(names(held.scan()))
    assert set(delivered) == {"01", "02"}
    assert held.last_scan_outcome == "deadline" and radio.asked == [100.0]
    delivered.extend(names(held.scan()))
    assert set(delivered) == {"01", "02", "03"}
    assert held.last_scan_outcome == "completed" and radio.asked == [100.0]


def test_polled_cache_stability_does_not_claim_a_physical_finish(radio):
    held = scanner(radio, events=False)
    assert names(held.scan()) == ["01"]
    assert held.last_scan_outcome == "polled" and radio.under_way()


def test_finish_arriving_during_hold_off_is_not_the_new_requests_completion(radio):
    class DuringRest(Told):
        def ready_in(self, interface):
            return max(0.0, 101.0 - radio.clock())

        def observe(self, interface):
            if radio.clock() >= 100.5 and not self.endings:
                self.note(interface, "finished")
            return super().observe(interface)

    held, events = scanner(radio), DuringRest(radio)
    held.events = events
    radio.deaf = True
    # A delayed end notification arrives during the pre-request hold-off.
    held.scan()
    assert held.last_scan_outcome == "deadline"
    assert radio.asked[0] == 101.0


def test_terminal_after_atomic_final_snapshot_does_not_relabel_deadline(radio):
    class LateFinish(Told):
        def observe(self, interface):
            result = super().observe(interface)
            if radio.clock() >= 112:
                self.note(interface, "finished")
            return result
    radio.deaf = True
    held = scanner(radio)
    held.events = LateFinish(radio)
    assert held.scan() == []
    assert held.last_scan_outcome == "deadline"


def test_other_radio_and_retired_reader_cannot_supply_current_completion():
    events = wifi.ScanEvents(clock=lambda: 100)
    retired, current = object(), object()
    events.child = current
    before = events.observe(IFACE)
    events.note("wlan2", "finished", _child=current)
    events.note(IFACE, "finished", _child=retired)
    assert events.observe(IFACE) == before
    events.note(IFACE, "finished", _child=current)
    assert events.observe(IFACE) == ((0, 1, False), (0, 1, 0))


def test_reader_generation_change_is_not_a_finish(radio):
    class Replaced(Told):
        def observe(self, interface):
            state, evidence = super().observe(interface)
            if radio.clock() > 100:
                evidence = (evidence[0] + 1, *evidence[1:])
            return state, evidence
    held = scanner(radio)
    held.events = Replaced(radio)
    assert names(held.scan()) == ["01", "03"]
    assert held.last_scan_outcome == "unverified"


def test_stop_is_cancelled_without_new_requests(radio):
    held = scanner(radio)
    held.halt.set()
    assert held.scan() == [] and radio.asked == []
    assert held.last_scan_outcome == "cancelled"


def test_last_return_outcome_remains_visible_during_next_attempt(radio):
    held = scanner(radio)
    held.events = Told(radio)
    radio.begin(100, lasts=1.0, aborted=True)
    held.scan()
    assert held.last_scan_outcome == "aborted"
    prepare = held._scan
    observed = []

    def next_attempt():
        observed.append(held.last_scan_outcome)
        return prepare()
    held._scan = next_attempt
    held.scan()
    assert observed == ["aborted"]
    assert held.last_scan_outcome == "completed"


def test_fleet_records_abort_but_delivers_the_batch_and_counts_no_scan_exception():
    stats = performance.DrivePerformance(clock=lambda: 100.0)
    gone = threading.Event()
    found = [{"bssid": "aa:bb:cc:dd:ee:01"}]
    held = SimpleNamespace(adapter=USB, interface=USB["interface"], last_scan_outcome="aborted",
                           last_error="", scan=lambda: found)
    delivered = []

    def sink(rows, adapter):
        delivered.extend(rows)
        stats.batch(adapter, {"observations": len(rows)}, 0)
        gone.set()
    fleet = wifi.WifiFleet([], sink)
    fleet.performance = stats
    fleet._loop(held, gone)
    row = stats.snapshot()["radios"][0]
    assert delivered == found
    assert row["observations"] == row["sweeps"] == row["scan_outcomes"]["aborted"] == 1
    assert row["scan_errors"] == row["scan_outcomes"]["completed"] == 0


@pytest.mark.parametrize("outcome", ["aborted", "deadline"])
def test_blocked_next_scan_keeps_last_outcome_visible_in_fleet_and_hardware(radio, tmp_path, outcome):
    held = scanner(radio)
    held.adapter = dict(USB, interface=IFACE)
    held.events = Told(radio)
    if outcome == "aborted":
        radio.begin(100, lasts=1.0, aborted=True)
    else:
        radio.sweep = 18.0
    held.scan()
    assert held.last_scan_outcome == outcome
    entered, release = threading.Event(), threading.Event()
    original = held._scan

    def paused():
        entered.set()
        assert release.wait(3)
        return original()
    held._scan = paused
    fleet = wifi.WifiFleet([], lambda *args: None)
    fleet.running[IFACE] = (held, held.halt, 0)
    app = make_app(tmp_path, hw=Hardware(adapters=[held.adapter]))
    app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": fleet.status()})
    thread = threading.Thread(target=held.scan)
    thread.start()
    try:
        assert entered.wait(1)
        assert fleet.status()[0]["scan_outcome"] == outcome
        card = next(card for card in screens.Hardware().cards(app) if card.get("radio") == held.adapter)
        assert card["detail"] == ("Last scan aborted; any results kept" if outcome == "aborted" else
                                  "Last scan wait expired; any results kept")
    finally:
        release.set()
        thread.join(3)
        app.drive = None
        app.shutdown()


def test_report_keeps_returns_and_confirmed_outcomes_separate_and_copies_snapshot(tmp_path):
    stats = performance.DrivePerformance(clock=lambda: 100.0)
    for outcome in SCAN_OUTCOMES:
        stats.sweep(USB, 2.0, True, outcome=outcome)
    stats.sweep(USB, 1.0, False)
    found = stats.snapshot()
    row = found["radios"][0]
    assert row["sweeps"] == 6 and row["scan_errors"] == 1 and row["sweep_seconds"] == 12
    assert row["scan_outcomes"] == dict.fromkeys(SCAN_OUTCOMES, 1)
    stats.sweep(USB, 3.0, True, outcome="completed")
    assert row["scan_outcomes"]["completed"] == 1
    log = tmp_path / "example.wigle.csv"
    performance.path_for(log).write_text(json.dumps(found))
    assert performance.read(log) == found
    rows = drive_rows(found)
    assert ("Scan returns", "6") in rows and ("Confirmed finishes", "1") in rows
    assert ("Mean scan wait", "2.00 s") in rows


@pytest.mark.parametrize("outcomes", [{"private": 2}, {"completed": True}, {"aborted": -1},
                                       {"deadline": 1.5}, {"polled": "1"}, []])
def test_invalid_outcome_values_are_not_imported(tmp_path, outcomes):
    log = tmp_path / "example.wigle.csv"
    performance.path_for(log).write_text(json.dumps({"schema": 1, "radios": [{"scan_outcomes": outcomes}]}))
    assert performance.read(log) is None


def test_old_reports_and_observation_only_nodes_are_not_claimed_zero_completed():
    old = {"schema": 1, "radios": [{"sweeps": 20}]}
    assert ("Scan outcomes", "Not measured") in drive_rows(old)
    assert not any(row[0] == "Confirmed finishes" for row in drive_rows(old))
    stats = performance.DrivePerformance()
    stats.batch({"interface": "node"}, {"observations": 10}, 0)
    assert "scan_outcomes" not in stats.snapshot()["radios"][0]


@pytest.mark.parametrize("profile, size", [("cardputer", 320), ("st7735-128", 128), ("st7789-240", 240)])
@pytest.mark.parametrize("outcome, phrase", [("aborted", "Last scan aborted; any results kept"),
                                            ("deadline", "Last scan wait expired; any results kept")])
def test_hardware_terminal_notice_has_room_on_cardputer_and_both_hats(tmp_path, monkeypatch, profile, size, outcome, phrase):
    monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", size, raising=False)
    monkeypatch.setattr(Display, "height", 170 if size == 320 else size, raising=False)
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]))
    row = dict(interface=USB["interface"], sweeps=1234, active_policy="auto", scan_outcome=outcome)
    app.drive = SimpleNamespace(state="running", watch=None, aircraft=None, active_log=lambda: None,
                                waiting=False, elapsed=lambda: 1,
                                status=lambda: {"adapters": [row]})
    written, put = [], gfx.Canvas.put

    def capture(canvas, xy, text, face, fill=gfx.TEXT, anchor="la", *, direction=None):
        if canvas.image.size[0] == size:
            written.append(str(text))
        return put(canvas, xy, text, face, fill, anchor, direction=direction)
    monkeypatch.setattr(gfx.Canvas, "put", capture)
    try:
        app.open("Hardware")
        card = next(card for card in app.screen.cards(app) if card.get("radio") == USB)
        assert not card["right"] and not card["bands"]
        image = app.compose()
        assert phrase in " ".join(written)
        assert image.size == (size, 170 if size == 320 else size)
        image.save(tmp_path / (profile + "-" + outcome + ".png"))
        row["scan_outcome"] = "completed"
        restored = next(card for card in app.screen.cards(app) if card.get("radio") == USB)
        assert restored["bands"] == USB["bands"] and str(restored["right"]) == "1234 scan returns"
    finally:
        app.drive = None
        app.shutdown()


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
@pytest.mark.parametrize("state, reason, expected", [
    ("pending", "Preparing popular channels; ordinary scans continue", "Preparing; ordinary scans continue"),
    ("failed", "Popular channels unavailable; ordinary scans restored", "Auto restored: scan / buffers"),
    ("pending", "Waiting for ownership cleanup", "Failure: scan / buffers")])
def test_hardware_shows_popular_preparation_and_failed_auto_fallback(tmp_path, monkeypatch, kind, state, reason, expected):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="popular")
    status = dict(state=state, reason=reason, interface=USB["interface"])
    if not reason.startswith("Preparing"):
        status.update(failure_phase="scan", failure_category="buffers")
    if kind == "wardrive":
        app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": []},
                                    _channel_priority_status=lambda: status)
    else:
        app.recon.state = "running"
        monkeypatch.setattr(app.recon, "radio_status", lambda: [])
        monkeypatch.setattr(app.recon, "_channel_priority_status", lambda: status)
    try:
        card = next(card for card in screens.Hardware().cards(app) if card["title"].startswith("Channel priority"))
        assert card["detail"] == expected
        if "failure_phase" in status:
            saved = performance.channel_priority_snapshot(status)
            assert any(expected == row[1] for row in priority_rows(saved))
            assert "reason" not in saved and "interface" not in saved
    finally:
        app.drive = None
        app.recon.state = "idle"
        app.shutdown()
