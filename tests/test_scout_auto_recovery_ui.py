"""Automatic Scout progress is cached UI state, never another connection worker."""

from copy import deepcopy
import time

import pytest

from quartermaster.nodes.scout_managed import RECOVERY_MARK
from quartermaster.system import hardware
from quartermaster.ui import scout_gpio, scout_link, screens
from tests.test_nodes import ONE, TWO
from tests.test_scout_saved_ui import disconnected
from tests.test_ui import press, screen_text


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **kwargs: True)
    app, rig = disconnected(tmp_path)
    snapshot = dict(state="waiting", phase="lease", attempts=1, max_attempts=2, remaining_seconds=32)
    def status(node_id=None):
        return dict(snapshot) if node_id in (None, ONE) else {"state": "idle"}
    monkeypatch.setattr(app.nodes, "scout_recovery_status", status, raising=False)
    monkeypatch.setattr(app.nodes, "connect_scout", lambda *_: pytest.fail("UI must not race automatic recovery"))
    monkeypatch.setattr(scout_gpio.scout_gpio, "check", lambda **kw: pytest.fail("UI cannot probe GPIO"))
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    yield app, rig, snapshot
    hardware._marks.clear()
    hardware._held.clear()


@pytest.mark.parametrize("state,label", [("waiting", "Waiting for lease"), ("recovering", "Reconnecting…")])
def test_progress_uses_one_saved_row_and_opens_status_without_connecting(rig, drawn, state, label):
    app, rig, snapshot = rig
    snapshot["state"] = state
    before, gps, ports = deepcopy(app.cfg), app.gps.snapshot(), len(rig.bus.ports)
    app.open_nodes()
    text = screen_text(app, drawn)
    assert label in text and "No automatic retry" not in text
    assert [(kind, node["id"]) for kind, node in app.screen.rows(app)] == [("known", ONE), ("known", TWO)]
    assert "Not plugged in" in text  # unrelated USB node keeps its ordinary state
    press(app, "ENTER")
    assert isinstance(app.screen, screens.NodeDetail)
    assert label in screen_text(app, drawn)
    assert app.screen.actions(app.screen.node(app), app)[0][0] == "connect"
    press(app, "ENTER")
    assert isinstance(app.screen, scout_link.ScoutLink)
    assert label in screen_text(app, drawn)
    assert app.screen.hints(app) == [("Esc", "Back")]
    press(app, "ENTER")
    assert app.screen.worker is None
    assert app.cfg == before and app.gps.snapshot() == gps and len(rig.bus.ports) == ports


def test_navigation_away_does_not_cancel_the_managers_recovery(rig, monkeypatch):
    app, _, snapshot = rig
    disconnects = []
    monkeypatch.setattr(app.nodes, "disconnect_scout", lambda: disconnects.append(True))
    page = scout_link.ScoutLink()
    app.push(page)
    press(app, "ESC")
    assert app.screen is not page and not page.cancel.is_set()
    assert not disconnects and snapshot["state"] == "waiting"


def test_factory_status_check_cannot_start_while_core_owns_recovery(rig):
    app, _, _ = rig
    page = scout_gpio.ScoutGPIO()
    app.push(page)
    assert page.hints(app) == [("Esc", "Back")]
    press(app, "ENTER")
    assert page.worker is None


@pytest.mark.parametrize("state", ["waiting", "recovering", "failed", "cancelled"])
def test_cached_connected_flag_does_not_override_pending_or_failed_recovery(rig, monkeypatch, drawn, state):
    app, _, snapshot = rig
    snapshot["state"] = state
    node = app.nodes.node(ONE)
    node.update(connected=True, transport="scout-gpio-poll-v2",
                transport_status={"sampled_at": time.monotonic(), "queued": 0, "reset_reason": 1})
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    app.push(scout_link.ScoutLinkStatus(ONE))
    text = screen_text(app, drawn)
    assert "Live" not in text and "Resumed" not in text and "Last boot" not in text
    assert "No automatic retry" not in text


@pytest.mark.parametrize("sample", [None, "invalid", float("nan"), -30, 30])
def test_recovered_state_waits_for_fresh_verified_status(rig, monkeypatch, drawn, sample):
    app, _, snapshot = rig
    snapshot["state"] = "connected"
    hardware._marks.clear()
    node = app.nodes.node(ONE)
    sampled = time.monotonic() + sample if type(sample) in (int, float) else sample
    node.update(connected=True, transport="scout-gpio-poll-v2", transport_status={"sampled_at": sampled})
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    app.push(scout_link.ScoutLinkStatus(ONE))
    text = screen_text(app, drawn)
    assert "Waiting for status" in text and "Live" not in text and "Resumed" not in text
    assert "Scout connection restored." not in text


def test_resumed_requires_connected_fresh_status_and_released_quarantine(rig, monkeypatch, drawn):
    app, _, snapshot = rig
    snapshot["state"] = "connected"
    hardware._marks.clear()
    node = app.nodes.node(ONE)
    node.update(connected=True, transport="scout-gpio-poll-v2",
                transport_status={"sampled_at": time.monotonic(), "queued": 0})
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    app.push(scout_link.ScoutLinkStatus(ONE))
    text = screen_text(app, drawn)
    assert "Resumed" in text and "Scout connection restored." in text
    hardware.mark_port(scout_gpio.scout_gpio.PORT, RECOVERY_MARK)
    assert "Resumed" not in screen_text(app, drawn)


def test_failed_automatic_recovery_keeps_manual_action_blocked_during_recording(rig, monkeypatch, drawn):
    app, _, snapshot = rig
    snapshot["state"] = "failed"
    monkeypatch.setattr(app, "flash_blocked", lambda: "Stop the wardrive first")
    app.push(scout_link.ScoutLink())
    text = screen_text(app, drawn)
    assert "Recover manually" in text and "Save the drive" in text
    assert ("OK", "Recover C5") not in app.screen.hints(app)
    press(app, "ENTER")
    assert app.screen.worker is None


def test_failed_recovery_offers_explicit_recover_only_after_activity_finishes(rig):
    app, _, snapshot = rig
    snapshot["state"] = "failed"
    app.push(scout_link.ScoutLink())
    assert ("OK", "Recover C5") in app.screen.hints(app)


def test_countdown_only_accepts_bounded_numbers_and_never_claims_zero_means_connected(rig, drawn):
    app, _, snapshot = rig
    app.push(scout_link.ScoutLink())
    for remaining, expected in [(32, " 32s"), (1.2, " 2s"), (0, None), (-1, None),
                                 (float("nan"), None), (1000, None), ("31; secret", None)]:
        snapshot["remaining_seconds"] = remaining
        text = screen_text(app, drawn)
        assert "Waiting for lease" in text and "Live" not in text and "Resumed" not in text
        if expected:
            assert expected in text
        else:
            assert "0s" not in text and "secret" not in text


def test_snapshot_drops_unknown_fields_and_is_platform_scoped(rig):
    app, _, snapshot = rig
    snapshot.update(failure_category="arbitrary diagnostic", private_path="secret", attempts=-1, max_attempts=True)
    assert scout_gpio.recovery_snapshot(app) == {"state": "waiting", "phase": "lease", "remaining_seconds": 32}
    assert scout_gpio.recovery_snapshot(app, app.nodes.node(TWO)) == {"state": "idle"}
    app.cardputer = False
    assert scout_gpio.recovery_snapshot(app) == {} and scout_gpio.recovery_view(app) is None


def test_stop_and_save_remains_available_during_automatic_recovery(rig):
    app, _, _ = rig
    assert not app.scout_connecting()
    assert app.start_wardrive(ask=False)
    try:
        assert app.wardriving
        app.stop_wardrive(show=False, upload=False)
        assert not app.wardriving
    finally:
        if app.wardriving:
            app.stop_wardrive(show=False, upload=False)


def test_retry_backoff_is_not_displayed_as_the_quiet_lease_wait(rig, drawn):
    app, _, snapshot = rig
    snapshot.update(phase="backoff", remaining_seconds=5)
    app.push(scout_link.ScoutLink())
    text = screen_text(app, drawn)
    assert "Waiting 5s" in text
    assert "Waiting for lease" not in text and "32 seconds" not in text
