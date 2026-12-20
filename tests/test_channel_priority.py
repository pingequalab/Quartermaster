import csv
from dataclasses import replace
from datetime import datetime, timezone
import math
import os
import threading

import pytest

from quartermaster.radio import channel_priority as cp

NOW = datetime(2026, 1, 12, 12, tzinfo=timezone.utc).timestamp()
ALL = (2412, 2437, 2462, 5180, 5200, 5220, 5240, 5745, 5955, 5975, 5995, 6015)
HEADER = ("MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "Frequency", "RSSI",
          "CurrentLatitude", "CurrentLongitude", "Type")


def row(number=1, frequency=5180, **changes):
    mac = ":".join(f"{byte:02x}" for byte in (0x020000000000 + number).to_bytes(6, "big"))
    result = dict(zip(HEADER, (mac, "Synthetic test", "", "2026-01-12 12:00:00", "36",
                               str(frequency), "-50", "0", "0", "WIFI")))
    result.update(changes)
    return [result[key] for key in HEADER]


def saved(folder, rows, *, age=0, serial=0):
    stamp = datetime.fromtimestamp(NOW - age, timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = folder / ("quartermaster_" + stamp + (f"-{serial}" if serial else "") + ".wigle.csv")
    with path.open("w", newline="", encoding="utf-8") as output:
        output.write("WigleWifi-1.6,appRelease=test\n")
        writer = csv.writer(output)
        writer.writerow(HEADER)
        writer.writerows(rows)
    return path


def profile():
    return cp.Profile(((2412, 1), (5180, 10), (5200, 5), (5220, 4), (5240, 3),
                       (5955, 8), (5975, 5)), NOW, NOW)


def scheduler(permitted=ALL, learned=None):
    return cp.Scheduler(permitted, profile() if learned is None else learned,
                        clock=lambda: 100, wall_clock=lambda: NOW)


def complete(planner, now):
    frequencies, kind = planner.next(now)
    assert planner.succeeded(kind, frequencies, now)
    return frequencies, kind


def test_history_counts_unique_network_frequency_once_and_uses_newest_date(tmp_path):
    saved(tmp_path, [row(), row(), row(frequency=5955)])
    saved(tmp_path, [row(), row(2), row(2)], age=3 * 86400)
    learned, status = cp.build(tmp_path, NOW)
    assert dict(learned.scores) == {5180: 1.5, 5955: 1.0}
    assert status["sampled_pairs"] == 3
    assert status["rows"] == 6
    assert status["state"] == "ready"


def test_frequency_identity_ignores_ambiguous_channel_number(tmp_path):
    saved(tmp_path, [row(frequency=2412, Channel="1"), row(frequency=5955, Channel="1")])
    learned, _ = cp.build(tmp_path, NOW)
    assert dict(learned.scores) == {2412: 1, 5955: 1}


def test_reader_has_no_persisted_address_name_or_location(tmp_path):
    path = saved(tmp_path, [row(SSID="Synthetic-private-name", CurrentLatitude="12.345")])
    original = path.read_bytes()
    learned, status = cp.build(tmp_path, NOW)
    visible = repr((learned, status))
    for private in ("Synthetic-private-name", "02:00:00:00:00:01", "12.345"):
        assert private not in visible
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == original


def test_only_completed_recent_regular_wigle_files_are_eligible(tmp_path):
    good = saved(tmp_path, [row()])
    active = saved(tmp_path, [row(2, 5200)], serial=1)
    saved(tmp_path, [row(3, 5220)], age=8 * 86400)
    for name in (".quartermaster_20260112-120000.wigle.csv.part", "quartermaster_20260112-120000.nofix.csv",
                 "quartermaster_20260112-120000.summary.csv", "quartermaster_20260230-120000.wigle.csv"):
        (tmp_path / name).write_bytes(good.read_bytes())
    (tmp_path / "quartermaster_20260112-120000-2.wigle.csv").mkdir()
    learned, status = cp.build(tmp_path, NOW, active=lambda path: path == active)
    assert dict(learned.scores) == {5180: 1}
    assert status["files"] == 1 and status["stale_files"] == 1


def test_symlinks_are_not_followed(tmp_path):
    original = tmp_path / "source.csv"
    original.write_bytes(saved(tmp_path, [row()]).read_bytes())
    link = tmp_path / "quartermaster_20260112-120000-1.wigle.csv"
    try:
        link.symlink_to(original)
    except OSError:
        pytest.skip("Symlink creation requires host permission")
    learned, status = cp.build(tmp_path, NOW)
    assert status["files"] == 1
    assert dict(learned.scores) == {5180: 1}


@pytest.mark.parametrize("now", [0, float("nan"), float("inf")])
def test_unset_or_invalid_clock_cannot_learn_history(tmp_path, now):
    saved(tmp_path, [row()])
    learned, status = cp.build(tmp_path, now)
    assert learned is None and status["state"] == "stale"


def test_missing_folder_or_only_stale_files_has_no_profile(tmp_path):
    learned, status = cp.build(tmp_path / "absent", NOW)
    assert learned is None and status["state"] == "empty"
    saved(tmp_path, [row()], age=8 * 86400)
    learned, status = cp.build(tmp_path, NOW)
    assert learned is None and status["state"] == "stale"


@pytest.mark.parametrize("changes", [{"RSSI": "nan"}, {"RSSI": "inf"}, {"RSSI": "-128"},
                                    {"RSSI": "1"}, {"Frequency": "nan"}, {"Frequency": "5180.5"},
                                    {"Frequency": "12"}, {"Type": "BLE"}, {"MAC": "not-an-address"}])
def test_invalid_observations_do_not_gain_frequency_weight(tmp_path, changes):
    saved(tmp_path, [row(**changes), row(2, 5200)])
    learned, status = cp.build(tmp_path, NOW)
    assert dict(learned.scores) == {5200: 1}
    assert status["sampled_pairs"] == 1


def test_newest_file_window_is_bounded(tmp_path):
    for index in range(5):
        saved(tmp_path, [row(index + 1, 5180 + index * 20)], age=index * 60)
    learned, status = cp.build(tmp_path, NOW, limits=replace(cp.Limits(), files=2))
    assert set(dict(learned.scores)) == {5180, 5200}
    assert status["files"] == 2 and status["truncated"]


def test_row_quotas_consider_more_than_first_large_file(tmp_path):
    saved(tmp_path, [row(n, 5180) for n in range(1, 20)])
    saved(tmp_path, [row(n, 5955) for n in range(1, 20)], age=60)
    learned, status = cp.build(tmp_path, NOW, limits=replace(cp.Limits(), rows=6))
    assert status["rows"] == 6 and status["truncated"]
    assert set(dict(learned.scores)) == {5180, 5955}
    assert status["sampled_pairs"] == 6


def test_large_and_small_files_are_read_fully_when_aggregate_budget_fits(tmp_path):
    large = saved(tmp_path, [row(n) for n in range(1, 101)])
    small = saved(tmp_path, [row(101, 5955)], age=60)
    budget = large.stat().st_size + small.stat().st_size
    learned, status = cp.build(tmp_path, NOW, limits=replace(cp.Limits(), total_bytes=budget, rows=200))
    assert status["bytes"] == budget
    assert status["rows"] == status["sampled_pairs"] == 101
    assert not status["truncated"]
    assert set(dict(learned.scores)) == {5180, 5955}


def test_byte_quota_retains_only_complete_records_and_is_bounded(tmp_path):
    path = saved(tmp_path, [row(n) for n in range(1, 20)])
    first_four_lines = b"".join(path.read_bytes().splitlines(keepends=True)[:4])
    budget = len(first_four_lines) + 7
    learned, status = cp.build(tmp_path, NOW, limits=replace(cp.Limits(), total_bytes=budget))
    assert dict(learned.scores) == {5180: 2}
    assert status["bytes"] == budget
    assert status["rows"] == 2 and status["truncated"]


def test_giant_files_are_skipped_without_reading_them(tmp_path):
    saved(tmp_path, [row(n) for n in range(1, 10)])
    learned, status = cp.build(tmp_path, NOW, limits=replace(cp.Limits(), file_bytes=100))
    assert learned is None and status["bytes"] == 0 and status["truncated"]


def test_identifier_sample_is_bounded_and_input_order_independent(tmp_path):
    rows = [row(n, 5180 if n % 2 else 5955) for n in range(1, 100)]
    path = saved(tmp_path, rows)
    limits = replace(cp.Limits(), unique=7)
    first, status = cp.build(tmp_path, NOW, limits=limits)
    path.unlink()
    saved(tmp_path, list(reversed(rows)))
    second, reversed_status = cp.build(tmp_path, NOW, limits=limits)
    assert first == second
    assert status["sampled_pairs"] == reversed_status["sampled_pairs"] == 7
    assert status["rows"] == 99 and status["truncated"]
    assert set(dict(first.scores)) == {5180, 5955}


def test_later_lower_ranked_pairs_can_replace_earlier_sample():
    pairs = [(5180, (0x020000000000 + index).to_bytes(6, "big")) for index in range(1, 100)]
    sample = cp._Sample(3)
    for pair in pairs[:3]:
        sample.add(pair, NOW)
    early = set(sample.items)
    for pair in pairs[3:]:
        sample.add(pair, NOW)
    assert len(sample.items) == len(sample.heap) == 3
    assert set(sample.items) != early and sample.truncated
    pair = next(iter(sample.items))
    sample.add(pair, NOW + 1)
    assert sample.items[pair] == NOW + 1 and len(sample.heap) == 3


def test_malformed_multiline_csv_is_not_resynchronized_into_a_false_record(tmp_path):
    path = saved(tmp_path, [row(), row(2, 5955, SSID="line one\nline two")])
    learned, status = cp.build(tmp_path, NOW)
    assert learned is None and status["state"] == "empty"
    assert path.is_file()


def test_complete_csv_quoted_commas_and_unicode_names_are_safe(tmp_path):
    saved(tmp_path, [row(SSID='Synthetic, "quote" 示例'), row(2, 5955)])
    learned, _ = cp.build(tmp_path, NOW)
    assert dict(learned.scores) == {5180: 1, 5955: 1}


def test_oversized_record_stops_at_the_bound_and_retains_prior_complete_rows(tmp_path):
    path = saved(tmp_path, [row(), row(2, SSID="x" * 500)])
    learned, status = cp.build(tmp_path, NOW, limits=replace(cp.Limits(), line_bytes=200))
    assert dict(learned.scores) == {5180: 1}
    assert status["bytes"] < path.stat().st_size and status["truncated"]


def test_file_that_becomes_active_is_discarded(tmp_path):
    saved(tmp_path, [row()])
    calls = []

    def active(path):
        calls.append(path)
        return len(calls) >= 3

    learned, status = cp.build(tmp_path, NOW, active=active)
    assert learned is None and status["rows"] == 1


def test_file_changed_while_reading_is_discarded(tmp_path):
    path = saved(tmp_path, [row()])
    called = 0

    def cancelled():
        nonlocal called
        called += 1
        if called == 6:
            with path.open("ab") as output:
                output.write(b"changed\n")
        return False

    learned, _ = cp.build(tmp_path, NOW, cancelled=cancelled)
    assert learned is None


def test_cancelled_build_stops_before_parsing_archive(tmp_path):
    saved(tmp_path, [row()])
    with pytest.raises(cp.Cancelled):
        cp.build(tmp_path, NOW, cancelled=lambda: True)


@pytest.mark.parametrize("limit", [replace(cp.Limits(), files=1), replace(cp.Limits(), entries=1)])
def test_limits_mark_sampling_honestly(tmp_path, limit):
    saved(tmp_path, [row()])
    saved(tmp_path, [row(2)], serial=1)
    _, status = cp.build(tmp_path, NOW, limits=limit)
    assert status["truncated"] and status["files"] <= 1


@pytest.mark.parametrize("key,value", [("rows", 0), ("unique", 16001), ("files", 9), ("entries", True)])
def test_callers_cannot_remove_resource_bounds(key, value):
    with pytest.raises(ValueError):
        replace(cp.Limits(), **{key: value})


def test_profile_is_balanced_across_bands_and_respects_current_permissions():
    learned = profile()
    assert learned.preferred(ALL, NOW) == (2412, 5180, 5200, 5220, 5955, 5975)
    allowed = (5180, 5200, 5220, 5240, 5955, 5975, 5995)
    assert learned.preferred(allowed, NOW) == (5180, 5200, 5220, 5955, 5975)
    assert 2412 not in learned.preferred(allowed, NOW)
    assert learned.preferred((5200, 5220, 5240, 5745), NOW) == (5200, 5220, 5240)


def test_band_without_observed_history_retains_one_permitted_frequency():
    learned = cp.Profile(((5180, 10),), NOW, NOW)
    assert learned.preferred(ALL, NOW) == (2412, 5180, 5955)


def test_unusable_stale_or_nonreducing_profile_returns_no_preference():
    learned = profile()
    assert learned.preferred((2412, 5180, 5955), NOW) == ()
    assert learned.preferred((5500, 5520, 5540, 5560), NOW) == ()
    assert learned.preferred(ALL, NOW + cp.PROFILE_AGE + 1) == ()
    assert learned.preferred(ALL, NOW - 1) == ()
    assert cp.Profile(((5180, 1),), NOW, NOW - cp.HISTORY_AGE - 1).preferred(ALL, NOW) == ()
    assert cp.Profile(((5180, math.nan), (5200, math.inf), (5220, -1)), NOW, NOW).preferred(ALL, NOW) == ()


def test_frequency_normalization_rejects_non_channels_and_boolean_values():
    assert cp.frequencies((True, "5180", 5180.0, 1, 2413, 2412, 2484, 5180, 5180)) == (2412, 2484, 5180)


def test_first_full_then_at_most_two_successful_priorities_then_full():
    planner = scheduler()
    assert complete(planner, 100) == (ALL, "full")
    assert complete(planner, 102)[1] == "priority"
    assert complete(planner, 104)[1] == "priority"
    assert planner.next(106) == (ALL, "full")
    status = planner.status(106)
    assert status["full_sweeps"] == 1 and status["priority_sweeps"] == 2
    assert status["priority_passes"] == 2 and status["full_age_seconds"] == 6
    assert complete(planner, 107)[1] == "full"
    assert planner.status(107)["priority_passes"] == 0


def test_deadline_requires_full_even_when_priority_budget_remains():
    planner = scheduler()
    complete(planner, 100)
    assert planner.next(114.999)[1] == "priority"
    assert planner.next(115) == (ALL, "full")


def test_failed_full_never_claims_coverage_and_is_retried():
    planner = scheduler()
    first = planner.next(100)
    planner.failed()
    assert planner.status(101)["full_age_seconds"] is None
    assert planner.status(101)["full_sweeps"] == 0
    assert planner.next(101) == first
    complete(planner, 102)
    priority = planner.next(103)
    planner.failed()
    assert planner.status(104)["priority_passes"] == 0
    assert planner.next(104) == priority
    assert planner.next(117) == (ALL, "full")


def test_wrong_stale_or_duplicate_completions_never_advance_scheduler():
    planner = scheduler()
    full, kind = planner.next(100)
    assert not planner.succeeded("priority", full, 101)
    assert not planner.succeeded(kind, full[:-1], 101)
    assert planner.status(101)["full_sweeps"] == 0
    assert planner.succeeded(kind, full, 102)
    assert not planner.succeeded(kind, full, 103)
    assert planner.status(104)["full_sweeps"] == 1


def test_empty_permitted_set_cannot_claim_completed_coverage():
    planner = scheduler(())
    assert planner.next(100) == ((), "full")
    assert not planner.succeeded("full", (), 101)
    assert planner.status(102)["full_sweeps"] == 0


def test_permitted_frequency_change_invalidates_full_coverage():
    planner = scheduler()
    complete(planner, 100)
    pending = planner.next(101)
    allowed = ALL[3:]
    planner.update(allowed, profile())
    assert not planner.succeeded(pending[1], pending[0], 102)
    assert planner.next(103) == (allowed, "full")
    assert planner.status(103)["full_age_seconds"] is None
    complete(planner, 104)
    assert set(planner.next(105)[0]) <= set(allowed)


def test_no_history_stale_history_and_clock_rollback_use_full_scans():
    planner = cp.Scheduler(ALL, clock=lambda: 0, wall_clock=lambda: NOW)
    assert complete(planner, 100)[1] == "full"
    assert planner.next(101) == (ALL, "full")
    planner = scheduler()
    complete(planner, 100)
    assert planner.next(99) == (ALL, "full")
    complete(planner, 101)
    planner.wall_clock = lambda: NOW + cp.PROFILE_AGE + 1
    assert planner.next(102) == (ALL, "full")


def test_history_start_is_async_single_build_and_close_blocks_late_publication(tmp_path, monkeypatch):
    entered, release, exited = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def slow_build(*args, **kwargs):
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(2)
        exited.set()
        return profile(), {"state": "ready"}

    monkeypatch.setattr(cp, "build", slow_build)
    history = cp.History(tmp_path, clock=lambda: NOW)
    assert history.status()["state"] == "new" and not calls
    history.start()
    assert entered.wait(2)
    assert history.snapshot() is None
    assert history.status()["state"] == "building"
    history.start()
    history.close()
    assert history.status()["state"] == "cancelled"
    release.set()
    assert exited.wait(2)
    history._thread.join(2)
    assert history.snapshot() is None and history.status()["state"] == "cancelled"
    assert len(calls) == 1 and calls[0] != threading.get_ident()


def test_completed_history_snapshot_is_in_memory_and_expires(tmp_path, monkeypatch):
    saved(tmp_path, [row()])
    now = [NOW]
    history = cp.History(tmp_path, clock=lambda: now[0])
    history.start()
    history._thread.join(2)
    assert history.status()["state"] == "ready"
    assert history.snapshot() is not None
    monkeypatch.setattr(cp, "build", lambda *args, **kwargs: pytest.fail("Archive was reread"))
    assert history.snapshot() is not None
    now[0] += cp.PROFILE_AGE + 1
    assert history.snapshot() is None and history.status()["state"] == "stale"
    history.close()


def test_history_reader_failure_is_a_visible_safe_fallback(tmp_path, monkeypatch):
    def failure(*args, **kwargs):
        raise PermissionError("synthetic folder failure")

    monkeypatch.setattr(cp, "build", failure)
    history = cp.History(tmp_path, clock=lambda: NOW)
    history.start()
    history._thread.join(2)
    assert history.snapshot() is None and history.status()["state"] == "failed"
    assert "synthetic" not in repr(history.status())


def test_closed_history_does_not_start_a_reader(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "build", lambda *args, **kwargs: pytest.fail("Cancelled reader started"))
    history = cp.History(tmp_path, clock=lambda: NOW)
    history.close()
    history.start()
    assert history._thread is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Host has no FIFO support")
def test_nonregular_fifo_is_skipped_without_opening(tmp_path):
    os.mkfifo(tmp_path / "quartermaster_20260112-120000.wigle.csv")
    learned, status = cp.build(tmp_path, NOW)
    assert learned is None and status["bytes"] == status["files"] == 0
