"""Recovery diagnostics retain bounded causes without identities or exception text."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.system import diagnostics, performance
from quartermaster.ui import gfx, screens
from quartermaster.ui.channel_priority import hardware_detail, phase_words, recovery_badge, recovery_reason
from quartermaster.ui.screens.performance import Diagnostics, priority_rows
from tests.fakes import Hardware
from tests.test_radio_assignments import USB
from tests.test_shared_channels_ui import shared
from tests.test_ui import make_app
from tools import render_screens


def recovering(**changes):
    return shared(**dict(dict(state="failed", phase="ordinary", ordinary_restored=True,
                              reason_code="handoff-timeout", recovery_state="backoff",
                              recovery_attempts=1, recovery_max_attempts=3,
                              recovery_remaining_seconds=9.2), **changes))


@pytest.mark.parametrize("reason", sorted(performance.SHARED_REASON_CODES))
def test_known_reason_survives_diagnostics_and_saved_report_without_private_fields(tmp_path, reason):
    raw = recovering(reason_code=reason, reason="private exception", interface="private-radio",
                     node_id="private-node", frequencies=[5180],
                     assignments=[{"interface": "private-radio", "node_id": "private-node"}])
    kept = performance.channel_priority_snapshot(raw)
    assert kept["reason_code"] == reason
    assert kept["recovery_state"] == "backoff"
    assert kept["recovery_attempts"] == 1 and kept["recovery_max_attempts"] == 3
    assert kept["recovery_remaining_seconds"] == 9.2
    source = SimpleNamespace(state="running", performance=performance.DrivePerformance(),
                             performance_status=lambda: {"seconds": 5, "channel_priority": kept},
                             _channel_priority_status=lambda: raw)
    report = diagnostics.collect({"wifi_channel_priority": "shared"}, [], source)
    assert report["channel_priority"] == kept
    log = tmp_path / "sample.wigle.csv"
    performance.write(performance.path_for(log), {"schema": 1, "channel_priority": kept})
    loaded = performance.read(log)
    assert loaded["channel_priority"] == kept
    for content in (json.dumps(report), json.dumps(loaded), performance.path_for(log).read_text(),
                    str(priority_rows(raw)), hardware_detail(raw)):
        assert "private" not in content and "5180" not in content
    # Legacy or externally altered files are independently filtered on read.
    performance.write(performance.path_for(log), {"schema": 1, "channel_priority": raw})
    assert performance.read(log)["channel_priority"] == kept


@pytest.mark.parametrize("invalid", [None, True, -1, 4, 10 ** 500, "private", [], {}, float("inf"), float("nan")])
def test_malformed_retry_counts_are_never_coerced(invalid):
    for key in ("recovery_attempts", "recovery_max_attempts"):
        kept = performance.channel_priority_snapshot(recovering(**{key: invalid}))
        assert "recovery_attempts" not in kept and "recovery_max_attempts" not in kept
    kept = performance.channel_priority_snapshot(recovering(recovery_attempts=3, recovery_max_attempts=2))
    assert "recovery_attempts" not in kept and "recovery_max_attempts" not in kept


@pytest.mark.parametrize("invalid", [None, True, -1, 300.01, 10 ** 500, "private", [], {}, float("inf"), float("nan")])
def test_invalid_retry_time_cannot_appear_in_ui_or_saved_report(invalid):
    raw = recovering(recovery_remaining_seconds=invalid)
    assert "recovery_remaining_seconds" not in performance.channel_priority_snapshot(raw)
    assert phase_words(raw) == "Waiting" and recovery_badge(raw) == "Waiting"


@pytest.mark.parametrize("key", ["reason_code", "recovery_state"])
@pytest.mark.parametrize("invalid", [None, [], {}, 1, True, "private exception", "handoff-timeout private"])
def test_reason_and_state_are_allowlisted_enums(key, invalid):
    raw = recovering(**{key: invalid})
    kept = performance.channel_priority_snapshot(raw)
    assert key not in kept
    assert "private" not in str(priority_rows(raw)) + hardware_detail(raw) + phase_words(raw)


@pytest.mark.parametrize("policy", ["auto", "popular", "coordinated", None])
def test_recovery_metadata_does_not_change_other_scan_policies(policy):
    raw = recovering(policy=policy)
    assert performance.shared_recovery_snapshot(raw) == {}
    kept = performance.channel_priority_snapshot(raw)
    assert not any(key.startswith("recovery_") or key == "reason_code" for key in kept)


def test_waiting_status_shows_rounded_up_delay_and_keeps_reason_separate():
    raw = recovering()
    assert phase_words(raw) == recovery_badge(raw) == "Retry in 10 s"
    assert hardware_detail(raw) == "Channel handoff timed out"
    rows = priority_rows(raw)
    assert ("Status", "Retry in 10 s") in rows
    assert ("Last cause", "Channel handoff timed out") in rows
    assert ("Retries", "1 / 3") in rows
    assert "Channels shared" not in str(rows)


@pytest.mark.parametrize("state,phase,label", [("active", "shared", "Channels shared"),
                                             ("stopped", "ordinary", "Stopped")])
def test_resumed_or_stopped_report_keeps_cause_without_claiming_an_active_retry(state, phase, label):
    raw = recovering(state=state, phase=phase)
    assert phase_words(raw) == label and recovery_badge(raw) == ""
    rows = priority_rows(raw)
    assert ("Status", label) in rows
    assert ("Last cause", "Channel handoff timed out") in rows
    assert "Retry in" not in str(rows)


@pytest.mark.parametrize("state,label", [("restoring", "Restoring radio ownership"),
    ("stabilizing", "Waiting for stable radios"), ("retrying", "Reassigning channels"),
    ("exhausted", "Sharing retries exhausted"), ("terminal", "Automatic regrouping stopped")])
def test_recovery_states_have_explicit_non_success_wording(state, label):
    raw = recovering(recovery_state=state)
    assert phase_words(raw) == label
    assert "Channels shared" not in str(priority_rows(raw))
    if state in ("exhausted", "terminal"):
        assert recovery_badge(raw) == "Independent scans restored"
        raw["phase"] = "restoring"
        assert recovery_badge(raw) != "Independent scans restored"


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_hardware_card_shows_cause_and_retry_without_starting_work(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path, hw=Hardware(adapters=[USB]), wifi_channel_priority="shared")
    raw = recovering()
    if kind == "wardrive":
        app.drive = SimpleNamespace(state="running", status=lambda: {"adapters": []},
                                    _channel_priority_status=lambda: raw)
    else:
        app.recon.state = "running"
        monkeypatch.setattr(app.recon, "_channel_priority_status", lambda: raw)
    try:
        card = next(c for c in screens.Hardware().cards(app) if c["title"] == "Channel priority")
        assert card["detail"] == recovery_reason(raw) == "Channel handoff timed out"
        assert card["right"] == "Retry in 10 s"
        raw.update(state="active", phase="shared", recovery_state="")
        card = next(c for c in screens.Hardware().cards(app) if c["title"] == "Channel priority")
        assert card["right"] == "Channels shared" and card["detail"] == "Shared radios: 3"
    finally:
        app.drive = None
        app.recon.state = "idle"
        app.shutdown()


@pytest.mark.parametrize("profile,size", [(None, 320), ("st7735-128", 128), ("st7789-240", 240)])
def test_recovery_renders_offline_in_existing_hardware_and_diagnostics_layouts(tmp_path, monkeypatch, profile, size):
    monkeypatch.setattr(render_screens.tones, "find_player", lambda: None)
    app = render_screens.build(tmp_path, render_screens.Hat(profile, size) if profile else None)
    app.cfg["wifi_channel_priority"] = "shared"
    raw = recovering()
    app.recon.state = "running"
    app.recon._channel_priority_status = lambda: raw

    def forbid(*args, **kwargs):
        pytest.fail("Rendering status must not start scanning or acquire ownership")

    monkeypatch.setattr(app.recon, "start", forbid)
    monkeypatch.setattr(app.nodes, "begin_channel_shares", forbid)
    before = dict(app.cfg)
    try:
        for screen in (screens.Hardware(), Diagnostics()):
            app.stack = [screen]
            rows = screen.cards(app) if isinstance(screen, screens.Hardware) else screen.rows(app)
            start = next(i for i, row in enumerate(rows) if
                         (row.get("title") if isinstance(row, dict) else row[1]) == "Channel priority")
            screen.top = start
            if isinstance(screen, Diagnostics):
                canvas = gfx.Canvas((size, size))
                if app.square:
                    screen.top = sum(len(canvas.wrap(("%s: %s" % (row[0], row[1])) if row[0] else row[1],
                                                     size - 10, app.square.small)) for row in rows[:start])
                else:
                    screen.top = next(i for i, row in enumerate(screen.layout(canvas, app))
                                      if row[1] == "Channel priority")
            waiting = app.compose()
            assert waiting.size == (size, 170 if profile is None else size)
            raw.update(state="active", phase="shared", recovery_state="")
            assert app.compose().tobytes() != waiting.tobytes()
            raw.update(state="failed", phase="ordinary", recovery_state="backoff")
        assert app.cfg == before
    finally:
        app.recon.state = "idle"
        app.shutdown()
