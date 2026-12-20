"""Reassignment and degraded coverage must not be presented as complete sharing."""
import json

import pytest

from quartermaster.system import performance
from quartermaster.ui.channel_priority import hardware_detail, phase_words, shared_applied, shared_ready
from quartermaster.ui.screens.performance import priority_rows
from tests.test_shared_channels_ui import shared


def test_acknowledged_survivors_continue_with_visible_missing_channels():
    status = shared(uncovered_channels=12, participant_count=1)
    assert shared_applied(status) and not shared_ready(status)
    assert phase_words(status) == "Some channels unavailable"
    assert hardware_detail(status) == "Unassigned channels: 12"
    assert ("Unassigned channels", "12") in priority_rows(status)
    assert "Channels shared" not in str(priority_rows(status))


def test_stock_internal_only_is_a_valid_confirmed_plan():
    status = shared(participant_count=0, fixed_participant_count=1)
    assert shared_applied(status) and shared_ready(status)
    assert phase_words(status) == "Scanning"
    assert hardware_detail(status) == "Internal radios: 1"
    assert ("Internal radios", "1") in priority_rows(status)


def test_loss_of_every_receiver_is_never_complete():
    status = shared(participant_count=0, fixed_participant_count=0, uncovered_channels=20)
    assert shared_applied(status) and not shared_ready(status)
    assert phase_words(status) == "Some channels unavailable"
    status["uncovered_channels"] = 0
    assert not shared_applied(status)


@pytest.mark.parametrize("phase", ["preparing", "expanding", "settling", "recovering", "restoring"])
def test_old_missing_channel_count_cannot_claim_an_applied_plan_during_handoff(phase):
    status = shared(state="pending", phase=phase, uncovered_channels=4)
    assert not shared_applied(status) and not shared_ready(status)
    assert phase_words(status) not in ("Channels shared", "Some channels unavailable")
    if phase == "recovering":
        assert hardware_detail(status) == "Reassigning channels"
        assert performance.channel_priority_snapshot(status)["phase"] == "recovering"


def test_retry_summary_exposes_bounded_counts_without_identity_or_raw_reasons():
    status = shared(recovering_participant_count=2, quarantined_participant_count=1,
                    topology_epoch=5, popular_channel_count=3, popular_history_ready=True,
                    retry_identity="private-adapter", quarantine_reason="private reason")
    clean = performance.channel_priority_snapshot(status)
    assert clean["topology_epoch"] == 5 and clean["popular_history_ready"] is True
    assert "private" not in json.dumps(clean)
    rows = priority_rows(clean)
    assert ("Radios retrying", "2") in rows and ("Radios paused", "1") in rows
    assert ("Learned channels", "3") in rows


@pytest.mark.parametrize("field,limit", [("recovering_participant_count", 64),
    ("quarantined_participant_count", 32), ("topology_epoch", 2147483647), ("popular_channel_count", 9)])
@pytest.mark.parametrize("bad", [True, -1, "4", None, float("inf")])
def test_invalid_recovery_counts_are_omitted(field, limit, bad):
    assert field not in performance.channel_priority_snapshot(shared(**{field: bad}))
    assert field not in performance.channel_priority_snapshot(shared(**{field: limit + 1}))


@pytest.mark.parametrize("bad", [1, "yes", None, []])
def test_popular_history_flag_is_a_real_boolean(bad):
    assert "popular_history_ready" not in performance.channel_priority_snapshot(shared(popular_history_ready=bad))
