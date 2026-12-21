"""One manual action drains its saved-log snapshot without network or device calls."""

from collections import Counter
import json

import pytest

from quartermaster.online import accounts, uploads


KEYS = {"wigle_name": "AIDabcdef0123456789", "wigle_token": "0123456789abcdef",
        "wdgwars_key": "f" * 64, "wardrift_key": "wdk_live_1234567890"}
NAMES = tuple("quartermaster_20261220-%s.%s" % (stamp, suffix) for stamp, suffix in (
    ("110000", "wigle.csv"), ("110001", "aircraft.json.gz"), ("110002", "mesh.json.gz"),
    ("120000", "wigle.csv"), ("120001", "aircraft.json.gz"), ("120002", "mesh.json.gz")))
FUTURE = "quartermaster_20261220-130000.wigle.csv"
CURSORS = (
    (NAMES[1], "wdgwars", {"new": 2, "seen": 0, "unconfirmed": 0, "pending": 0}),
    (NAMES[1], "wardrift", {"accepted": 2, "parts": 2, "duplicates": 0}),
    (NAMES[2], "wdgwars", {"new": 1, "seen": 1, "merged": 0, "refused": 0, "skipped": 0}),
    (NAMES[2], "wardrift", {"new": 2, "seen": 0}),
)


class Clock:
    def __init__(self):
        self.now = 1900000000.0

    def __call__(self):
        return self.now


def make_uploader(root, sender, names=NAMES, keys=None, clock=None, active=None):
    folder = root / "logs"
    folder.mkdir(exist_ok=True)
    for name in names:
        path = folder / name
        if not path.exists():
            path.write_bytes(b"synthetic saved recording; sender is injected\n")
    key_path = root / "accounts.json"
    if keys is not None or not key_path.exists():
        accounts.save(KEYS if keys is None else keys, key_path)
    up = uploads.Uploader(root, {"auto_upload": False}, accounts_path=key_path,
                          sender=sender, clock=clock or Clock(), active=active)
    up._has_rows = lambda path: True
    return up


def run_worker(up, passes=40):
    """Use the real scheduler with elapsed fake time, never spinning a real thread."""
    delays = []

    class Wake:
        def wait(self, delay):
            if len(delays) >= passes:
                up._stop.set()
                return
            assert delay > 0
            delays.append(delay)
            up.clock.now += delay

        def set(self):
            pass

        def clear(self):
            pass

    up._wake = Wake()
    up._stop.clear()
    up._loop()
    return delays


def pairs(names=NAMES):
    return {(name, service) for name in names for service in uploads.sites(name)}


def assert_done(up, expected):
    ledger = uploads.Ledger(up.ledger.path)
    missing = {(name, service): ledger.entry(name, service)
               for name, service in expected if not ledger.settled(name, service)}
    assert not missing
    assert all(ledger.state(name, service) == uploads.DONE for name, service in expected)


def test_one_click_drains_six_mixed_logs_and_polls_jobs_without_future_uploads(tmp_path):
    calls, posts, polls = [], Counter(), Counter()
    jobs = {name: index + 1 for index, name in enumerate(NAMES)}

    def sender(service, path, *args, **kwargs):
        pair = path.name, service
        job = kwargs.get("job")
        calls.append((pair, job))
        if service == "wdgwars" and not path.name.endswith(".mesh.json.gz"):
            if job is None:
                posts[pair] += 1
                return uploads.Outcome(uploads.RETRY, "Queued", job=jobs[path.name], pending=True)
            assert job == jobs[path.name]
            polls[pair] += 1
            if polls[pair] == 1:
                return uploads.Outcome(uploads.RETRY, "Processing", job=job, pending=True)
        else:
            assert job is None
            posts[pair] += 1
        return uploads.Outcome(uploads.DONE, "Confirmed", ref="receipt")

    up = make_uploader(tmp_path, sender)
    original = {path.name: path.read_bytes() for path in up.logs()}
    up.kick(manual=True)
    (up.logs_dir / FUTURE).write_bytes(b"future recording\n")
    delays = run_worker(up)

    assert_done(up, pairs())
    assert set(posts) == pairs() and set(posts.values()) == {1}
    assert set(polls.values()) == {2}
    assert delays[1] == uploads.JOB_POLL_BACKOFF[0]
    assert all(name != FUTURE for (name, _service), _job in calls)
    assert all((up.logs_dir / name).read_bytes() == data for name, data in original.items())
    assert up.cfg == {"auto_upload": False}


def test_manual_batch_retries_temporary_service_failure_with_backoff(tmp_path):
    calls = Counter()

    def sender(service, path, *args, **kwargs):
        pair = path.name, service
        calls[pair] += 1
        if pair == (NAMES[0], "wdgwars") and calls[pair] == 1:
            return uploads.Outcome(uploads.RETRY, "Service temporarily unavailable")
        return uploads.Outcome(uploads.DONE, "Confirmed")

    up = make_uploader(tmp_path, sender)
    up.kick(manual=True)
    (up.logs_dir / FUTURE).write_bytes(b"future recording\n")
    delays = run_worker(up)

    assert_done(up, pairs())
    assert calls[NAMES[0], "wdgwars"] == 2
    assert all(count == 1 for pair, count in calls.items() if pair != (NAMES[0], "wdgwars"))
    assert set(calls) == pairs()
    assert any(delay in uploads.BACKOFF for delay in delays[1:])
    assert all(0 < delay <= max(uploads.BACKOFF) for delay in delays)


@pytest.mark.parametrize("first_result", ["queued", "temporary-failure"])
def test_restart_resumes_only_durable_manual_batch_without_a_second_click(tmp_path, first_result):
    calls = []
    first = True

    def sender(service, path, *args, **kwargs):
        nonlocal first
        pair = path.name, service
        calls.append((pair, kwargs.get("job")))
        if pair == (NAMES[0], "wdgwars") and first:
            first = False
            if first_result == "queued":
                return uploads.Outcome(uploads.RETRY, "Queued", job=17, pending=True)
            return uploads.Outcome(uploads.RETRY, "Temporary service failure")
        return uploads.Outcome(uploads.DONE, "Confirmed")

    up = make_uploader(tmp_path, sender)
    up.kick(manual=True)
    run_worker(up, passes=1)
    (up.logs_dir / FUTURE).write_bytes(b"future recording\n")
    restarted = make_uploader(tmp_path, sender)
    run_worker(restarted)

    assert_done(restarted, pairs())
    expected = Counter({pair: 1 for pair in pairs()})
    expected[NAMES[0], "wdgwars"] = 2
    assert Counter(pair for pair, _job in calls) == expected
    first_calls = [job for pair, job in calls if pair == (NAMES[0], "wdgwars")]
    assert first_calls == ([None, 17] if first_result == "queued" else [None, None])


def test_repeated_manual_clicks_during_a_pass_do_not_resend_confirmed_files(tmp_path):
    calls = Counter()
    clicked = False

    def sender(service, path, *args, **kwargs):
        nonlocal clicked
        pair = path.name, service
        calls[pair] += 1
        if not clicked:
            clicked = True
            up.kick(manual=True)
            up.kick(manual=True)
            up.kick()
        return uploads.Outcome(uploads.DONE, "Confirmed")

    up = make_uploader(tmp_path, sender)
    up.kick(manual=True)
    run_worker(up)
    assert_done(up, pairs())
    assert calls == Counter({pair: 1 for pair in pairs()})


def test_manual_batch_does_not_include_active_files_or_later_service_keys(tmp_path):
    calls = []
    active = [tmp_path / "logs" / NAMES[-1]]
    up = make_uploader(tmp_path, lambda service, path, *a, **kw:
                       calls.append((path.name, service)) or uploads.Outcome(uploads.DONE),
                       keys={"wdgwars_key": KEYS["wdgwars_key"]}, active=lambda: active[0])
    up.kick(manual=True)
    active[0] = None
    accounts.save(KEYS, up.accounts_path)
    run_worker(up)
    assert set(calls) == {(name, "wdgwars") for name in NAMES[:-1]}
    assert len(calls) == len(NAMES) - 1


def test_named_send_again_does_not_authorize_other_saved_files(tmp_path):
    calls = []
    up = make_uploader(tmp_path, lambda service, path, *a, **kw:
                       calls.append((path.name, service)) or uploads.Outcome(uploads.DONE))
    for service in uploads.sites(NAMES[0]):
        up.ledger.record(NAMES[0], service, uploads.Outcome(uploads.REJECTED, "Previous refusal"), up.clock())
    up.send_again(NAMES[0])
    run_worker(up)
    assert set(calls) == pairs((NAMES[0],))
    assert len(calls) == len(pairs((NAMES[0],)))
    assert all(up.ledger.entry(name, service) == {} for name, service in pairs(NAMES[1:]))


def test_processing_job_does_not_starve_later_mixed_files(tmp_path):
    calls = Counter()

    def sender(service, path, *args, **kwargs):
        pair = path.name, service
        calls[pair] += 1
        if pair == (NAMES[0], "wdgwars"):
            return uploads.Outcome(uploads.RETRY, "Still processing", job=23, pending=True)
        return uploads.Outcome(uploads.DONE, "Confirmed")

    up = make_uploader(tmp_path, sender)
    up.kick(manual=True)
    run_worker(up, passes=10)
    assert_done(up, pairs() - {(NAMES[0], "wdgwars")})
    assert up.ledger.entry(NAMES[0], "wdgwars")["job"] == 23
    assert calls[NAMES[0], "wdgwars"] <= 10
    assert all(count == 1 for pair, count in calls.items() if pair != (NAMES[0], "wdgwars"))


def test_temporary_failures_stop_at_manual_bound_and_restart_keeps_that_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_MANUAL_FAILURES", 3, raising=False)
    calls = []

    def sender(service, path, *args, **kwargs):
        calls.append((path.name, service))
        return uploads.Outcome(uploads.RETRY, "Service temporarily unavailable")

    up = make_uploader(tmp_path, sender, names=(NAMES[0],), keys={"wdgwars_key": KEYS["wdgwars_key"]})
    up.kick(manual=True)
    delays = run_worker(up, passes=20)
    assert len(calls) == 3
    assert all(delay > 0 for delay in delays)
    assert not up.ledger.settled(NAMES[0], "wdgwars")
    restarted = make_uploader(tmp_path, sender, names=(NAMES[0],))
    run_worker(restarted, passes=10)
    assert len(calls) == 3
    restarted.kick(manual=True)
    run_worker(restarted, passes=20)
    assert len(calls) == 6


def test_changed_file_is_not_uploaded_under_earlier_manual_authorization(tmp_path):
    calls = []
    up = make_uploader(tmp_path, lambda service, path, *a, **kw:
                       calls.append((path.name, service)) or uploads.Outcome(uploads.DONE), names=(NAMES[0],))
    up.kick(manual=True)
    (up.logs_dir / NAMES[0]).write_bytes(b"different replacement recording, not the authorized file\n")
    run_worker(up)
    assert calls == []
    assert all(up.ledger.state(NAMES[0], service) != uploads.DONE for service in uploads.sites(NAMES[0]))


def test_unconfirmed_manual_job_poll_limit_survives_restart_without_reposting(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "JOB_POLL_LIMIT", 3)
    calls = []

    def sender(service, path, *args, **kwargs):
        calls.append(kwargs.get("job"))
        return uploads.Outcome(uploads.RETRY, "Still processing", job=29, pending=True)

    up = make_uploader(tmp_path, sender, names=(NAMES[0],), keys={"wdgwars_key": KEYS["wdgwars_key"]})
    up.kick(manual=True)
    run_worker(up, passes=20)
    assert calls == [None, 29, 29, 29]
    restarted = make_uploader(tmp_path, sender, names=(NAMES[0],))
    run_worker(restarted, passes=10)
    assert calls == [None, 29, 29, 29]
    restarted.kick(manual=True)
    run_worker(restarted, passes=20)
    assert calls == [None, 29, 29, 29, 29, 29, 29]


def test_request_budget_continues_the_complete_snapshot_without_a_second_click(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_PASS_REQUESTS", 2, raising=False)
    calls, requests_at = Counter(), Counter()

    def sender(service, path, *args, **kwargs):
        calls[path.name, service] += 1
        requests_at[up.clock()] += 1
        return uploads.Outcome(uploads.DONE, "Confirmed")

    up = make_uploader(tmp_path, sender)
    up.kick(manual=True)
    delays = run_worker(up)
    assert_done(up, pairs())
    assert calls == Counter({pair: 1 for pair in pairs()})
    assert max(requests_at.values()) == 2
    assert all(delay > 0 for delay in delays)


def test_unsaved_manual_snapshot_blocks_requests_until_storage_recovers(tmp_path, monkeypatch):
    calls = []
    up = make_uploader(tmp_path, lambda service, path, *a, **kw:
                       calls.append((path.name, service)) or uploads.Outcome(uploads.DONE))
    replace = uploads.os.replace

    def fail_ledger_replace(source, target):
        if target == up.ledger.path:
            raise OSError("Synthetic storage failure")
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(uploads.os, "replace", fail_ledger_replace)
        up.kick(manual=True)
        (up.logs_dir / FUTURE).write_bytes(b"future recording\n")
        run_worker(up, passes=4)
        assert calls == []
        assert up.status()["queue_error"]

    # Recovery must durably save the original intent before any injected send.
    run_worker(up)
    assert_done(up, pairs())
    assert Counter(calls) == Counter({pair: 1 for pair in pairs()})
    assert up.status()["queue_error"] == ""


def test_result_of_inflight_request_does_not_charge_new_manual_retry_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_MANUAL_FAILURES", 3)
    calls = []

    def sender(service, path, *args, **kwargs):
        calls.append((path.name, service))
        if len(calls) == 1:
            up.kick(manual=True)
        return uploads.Outcome(uploads.RETRY, "Temporary failure")

    up = make_uploader(tmp_path, sender, names=(NAMES[0],), keys={"wdgwars_key": KEYS["wdgwars_key"]})
    up.kick(manual=True)
    run_worker(up, passes=20)
    assert calls == [(NAMES[0], "wdgwars")] * 4
    restarted = make_uploader(tmp_path, sender, names=(NAMES[0],))
    run_worker(restarted, passes=10)
    assert len(calls) == 4


@pytest.mark.parametrize("name,service,counts", CURSORS)
@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("initial_auto", [False, True])
def test_named_retry_preserves_confirmed_air_and_mesh_progress(tmp_path, name, service, counts, restart, initial_auto):
    calls = []

    def sender(site, path, *args, **kwargs):
        calls.append((path.name, site, kwargs.get("sent"), kwargs.get("counts")))
        if len(calls) == 1:
            return uploads.Outcome(uploads.REJECTED, "Later batch refused", sent=2, counts=counts)
        return uploads.Outcome(uploads.DONE, "Remaining records confirmed")

    up = make_uploader(tmp_path, sender, names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.cfg["auto_upload"] = initial_auto
    if not initial_auto:
        up.kick(manual=True)
    run_worker(up, passes=1)
    assert up.ledger.state(name, service) == uploads.REJECTED
    if restart:
        up = make_uploader(tmp_path, sender, names=(name,))
    up.send_again(name)
    run_worker(up)
    assert calls == [(name, service, 0, None), (name, service, 2, counts)]
    assert_done(up, {(name, service)})


@pytest.mark.parametrize("name,service,counts", CURSORS)
@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("automatic", [False, True])
def test_rejected_partial_replacement_cannot_reuse_original_cursor(tmp_path, name, service, counts, restart, automatic):
    calls = []

    def sender(site, path, *args, **kwargs):
        calls.append((path.name, site, kwargs.get("sent"), kwargs.get("counts")))
        return uploads.Outcome(uploads.REJECTED, "Later batch refused", sent=2, counts=counts) if len(calls) == 1 else \
            uploads.Outcome(uploads.DONE, "Replacement must not reach sender")

    up = make_uploader(tmp_path, sender, names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.cfg["auto_upload"] = automatic
    if not automatic:
        up.kick(manual=True)
    run_worker(up, passes=1)
    (up.logs_dir / name).write_bytes(b"replacement recording with different contents and size\n")
    if restart:
        up = make_uploader(tmp_path, sender, names=(name,))
        up.cfg["auto_upload"] = automatic
    if automatic:
        up.ledger.reopen(name)
    else:
        up.send_again(name)
    run_worker(up, passes=4)
    assert calls == [(name, service, 0, None)]
    held = up.ledger.entry(name, service)
    assert held["state"] == uploads.REJECTED and held.get("review") is True
    assert held["sent"] == 2 and held["counts"] == counts


@pytest.mark.parametrize("name,service,counts", CURSORS)
def test_rejected_partial_file_binding_alone_does_not_authorize_auto_off_submission(tmp_path, name, service, counts):
    calls = []

    def sender(site, path, *args, **kwargs):
        calls.append((path.name, site))
        return uploads.Outcome(uploads.REJECTED, "Later batch refused", sent=2, counts=counts)

    up = make_uploader(tmp_path, sender, names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.kick(manual=True)
    run_worker(up, passes=1)
    restarted = make_uploader(tmp_path, sender, names=(name,))
    restarted.ledger.reopen(name)
    run_worker(restarted, passes=4)
    assert calls == [(name, service)]


def rejected_with_binding(root, name, service, counts):
    up = make_uploader(root, lambda *a, **kw: uploads.Outcome(uploads.REJECTED, "Later part refused",
                       sent=2, counts=counts), names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.kick(manual=True)
    run_worker(up, passes=1)
    stored = json.loads(up.ledger.path.read_text())
    assert stored[name][service]["state"] == uploads.REJECTED
    assert stored[name][service]["source"] == {"size": (up.logs_dir / name).stat().st_size,
                                              "mtime_ns": (up.logs_dir / name).stat().st_mtime_ns}
    return up, stored


@pytest.mark.parametrize("name,service,counts", CURSORS)
@pytest.mark.parametrize("named", [False, True])
def test_unbound_legacy_rejected_partial_is_held_on_first_retry(tmp_path, name, service, counts, named):
    up, stored = rejected_with_binding(tmp_path, name, service, counts)
    stored[name][service].pop("source")
    assert "manual" not in stored[name][service]
    up.ledger.path.write_text(json.dumps(stored))
    calls = []
    restarted = make_uploader(tmp_path, lambda *a, **kw: calls.append(kw) or uploads.Outcome(uploads.DONE),
                              names=(name,))
    restarted.send_again(name if named else None)
    run_worker(restarted, passes=3)
    assert calls == []
    held = restarted.ledger.entry(name, service)
    assert held["state"] == uploads.REJECTED and held.get("review") is True
    assert held["sent"] == 2 and held["counts"] == counts


@pytest.mark.parametrize("name,service,counts", CURSORS)
@pytest.mark.parametrize("binding", [None, [], {"size": True, "mtime_ns": 1},
                                     {"size": -1, "mtime_ns": 1}, {"size": 1, "mtime_ns": "1"}])
def test_malformed_persisted_binding_cannot_authorize_a_partial_upload(tmp_path, name, service, counts, binding):
    up, stored = rejected_with_binding(tmp_path, name, service, counts)
    stored[name][service]["source"] = binding
    up.ledger.path.write_text(json.dumps(stored))
    calls = []
    restarted = make_uploader(tmp_path, lambda *a, **kw: calls.append(kw) or uploads.Outcome(uploads.DONE),
                              names=(name,))
    restarted.cfg["auto_upload"] = True
    restarted.kick(manual=True)
    restarted.send_again()  # Global retry must preserve the malformed-history review gate.
    run_worker(restarted, passes=3)
    assert calls == []
    held = restarted.ledger.entry(name, service)
    assert held["state"] == uploads.REJECTED and held.get("review") is True
    assert held["sent"] == 2 and held["counts"] == counts


@pytest.mark.parametrize("name,service,counts", CURSORS)
def test_unbound_legacy_pending_cursor_cannot_post_more_parts(tmp_path, name, service, counts):
    calls = []
    up = make_uploader(tmp_path, lambda *a, **kw: calls.append(kw) or uploads.Outcome(uploads.DONE),
                       names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.ledger.path.write_text(json.dumps({name: {service: {"state": uploads.RETRY, "sent": 2, "counts": counts}}}))
    up.ledger = uploads.Ledger(up.ledger.path)
    up.cfg["auto_upload"] = True
    run_worker(up, passes=3)
    assert calls == []
    assert up.ledger.entry(name, service).get("review") is True


def test_unbound_legacy_air_job_remains_status_only_and_does_not_settle_file(tmp_path):
    name, service, counts = CURSORS[0]
    calls = []

    def sender(site, path, *args, **kwargs):
        calls.append((kwargs.get("job"), kwargs.get("job_only")))
        return uploads.Outcome(uploads.DONE, "Original job confirmed", counts={"new": 2})

    up = make_uploader(tmp_path, sender, names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.ledger.path.write_text(json.dumps({name: {service: {"state": uploads.RETRY, "job": 53,
                                                        "sent": 2, "counts": counts}}}))
    up.ledger = uploads.Ledger(up.ledger.path)
    run_worker(up, passes=3)
    assert calls == [(53, True)]
    held = up.ledger.entry(name, service)
    assert held["state"] == uploads.REJECTED and held.get("review") is True
    assert held["job"] == 53 and held["sent"] == 2


@pytest.mark.parametrize("name,service,counts", CURSORS)
def test_valid_manual_fingerprint_can_restore_binding_without_new_authorization(tmp_path, name, service, counts):
    calls = []

    def sender(site, path, *args, **kwargs):
        calls.append((kwargs.get("sent"), kwargs.get("counts")))
        return uploads.Outcome(uploads.RETRY, "Temporary failure after confirmed part", sent=2, counts=counts) \
            if len(calls) == 1 else uploads.Outcome(uploads.DONE)

    up = make_uploader(tmp_path, sender, names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.kick(manual=True)
    run_worker(up, passes=1)
    stored = json.loads(up.ledger.path.read_text())
    assert "manual" in stored[name][service]
    stored[name][service].pop("source")
    up.ledger.path.write_text(json.dumps(stored))
    restarted = make_uploader(tmp_path, sender, names=(name,))
    run_worker(restarted, passes=3)
    assert calls == [(0, None), (2, counts)]
    assert_done(restarted, {(name, service)})


@pytest.mark.parametrize("automatic", [False, True])
def test_midbatch_progress_stops_on_changed_contents_and_preserves_confirmed_receipt(tmp_path, automatic):
    name, service, counts = CURSORS[2]
    calls, progress_results = [], []

    def sender(site, path, *args, **kwargs):
        calls.append(path.name)
        path.write_bytes(b"replacement received while the multipart sender was running")
        outcome = uploads.Outcome(uploads.RETRY, "Confirmed earlier part; remaining parts stopped", sent=2,
                                  counts=counts, ref="partial-receipt")
        progress_results.append(kwargs["progress"](outcome))
        return outcome

    up = make_uploader(tmp_path, sender, names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    up.cfg["auto_upload"] = automatic
    if not automatic:
        up.kick(manual=True)
    run_worker(up, passes=4)
    assert calls == [name] and progress_results == [False]
    held = up.ledger.entry(name, service)
    assert held["state"] == uploads.REJECTED and held.get("review") is True
    assert held["sent"] == 2 and held["counts"] == counts and held["ref"] == "partial-receipt"


@pytest.mark.parametrize("name,service,counts", CURSORS)
@pytest.mark.parametrize("bad", ["sent-type", "sent-negative", "counts-type", "counts-value"])
def test_malformed_rejected_cursor_is_held_without_automatic_authorization(tmp_path, name, service, counts, bad):
    calls = []
    sender = lambda site, path, *a, **kw: calls.append((path.name, site)) or uploads.Outcome(uploads.DONE)
    up = make_uploader(tmp_path, sender, names=(name,), keys={service + "_key": KEYS[service + "_key"]})
    progress = {"sent": 2, "counts": counts}
    if bad == "sent-type":
        progress["sent"] = "2"
    elif bad == "sent-negative":
        progress["sent"] = -1
    elif bad == "counts-type":
        progress["counts"] = []
    else:
        progress["counts"] = dict(counts, new="unknown")
    up.ledger.path.write_text(json.dumps({name: {service: dict(state=uploads.REJECTED, **progress)}}))
    up.ledger = uploads.Ledger(up.ledger.path)

    up.send_again(name)
    run_worker(up, passes=2)
    assert calls == []
    held = up.ledger.entry(name, service)
    assert held.get("review") is True and held["state"] == uploads.REJECTED
    assert held["sent"] == progress["sent"] and held["counts"] == progress["counts"]
    restarted = make_uploader(tmp_path, sender, names=(name,))
    restarted.send_again()  # A global action must not bypass the explicit review requirement.
    run_worker(restarted, passes=2)
    assert calls == []


def test_midpass_changed_file_hold_must_be_saved_before_any_later_request(tmp_path, monkeypatch):
    calls = []
    up = make_uploader(tmp_path, lambda service, path, *a, **kw:
                       calls.append((path.name, service)) or uploads.Outcome(uploads.DONE))
    up.kick(manual=True)
    (up.logs_dir / NAMES[0]).write_bytes(b"changed after admission")
    replace = uploads.os.replace

    def fail_ledger_replace(source, target):
        if target == up.ledger.path:
            raise OSError("Synthetic failure persisting the changed-file hold")
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(uploads.os, "replace", fail_ledger_replace)
        up.run_pass(pending_only=True)
        assert up.ledger.unsaved
        assert calls == []

    run_worker(up)
    assert_done(up, pairs(NAMES[1:]))
    assert all(name != NAMES[0] for name, service in calls)


def test_repeated_upload_cannot_attach_an_old_job_receipt_to_a_changed_file(tmp_path):
    calls = []

    def sender(service, path, *args, **kwargs):
        calls.append(kwargs.get("job"))
        return uploads.Outcome(uploads.DONE, "Old job finished") if kwargs.get("job") is not None else \
            uploads.Outcome(uploads.RETRY, "Queued", job=17, pending=True)

    up = make_uploader(tmp_path, sender, names=(NAMES[0],), keys={"wdgwars_key": KEYS["wdgwars_key"]})
    up.kick(manual=True)
    run_worker(up, passes=1)
    (up.logs_dir / NAMES[0]).write_bytes(b"replacement recording after the original server job was accepted")
    up.kick(manual=True)
    run_worker(up, passes=3)
    entry = up.ledger.entry(NAMES[0], "wdgwars")
    assert entry["state"] == uploads.REJECTED and entry.get("review") is True
    assert entry["job"] == 17
    assert calls == [None]


def test_manual_admission_between_requests_requires_a_fresh_persistence_barrier(tmp_path, monkeypatch):
    calls, failing = [], [False]

    def sender(service, path, *args, **kwargs):
        calls.append((path.name, service, up.ledger.unsaved))
        return uploads.Outcome(uploads.DONE)

    up = make_uploader(tmp_path, sender, keys={"wdgwars_key": KEYS["wdgwars_key"]})
    up.kick(manual=True)
    allowed, replace = up._manual_allowed, uploads.os.replace

    def at_second_request(path, service, entry):
        result = allowed(path, service, entry)
        if path.name == NAMES[1] and not failing[0]:
            failing[0] = True
            up.kick(manual=True)
        return result

    def fail_new_admission(source, target):
        if failing[0] and target == up.ledger.path:
            raise OSError("Synthetic failure persisting a concurrent manual action")
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(up, "_manual_allowed", at_second_request)
        patch.setattr(uploads.os, "replace", fail_new_admission)
        up.run_pass(pending_only=True)
    assert up.ledger.unsaved
    assert calls == [(NAMES[0], "wdgwars", False)]
    run_worker(up)
    assert Counter((name, service) for name, service, _unsaved in calls) == Counter(
        {(name, "wdgwars"): 1 for name in NAMES})
    assert all(not unsaved for _name, _service, unsaved in calls)


@pytest.mark.parametrize("queued", [False, True])
def test_file_changed_during_request_keeps_receipt_evidence_without_settling_replacement(tmp_path, queued):
    calls = []

    def sender(service, path, *args, **kwargs):
        calls.append(kwargs.get("job"))
        path.write_bytes(b"file replaced while its original request was in flight")
        return uploads.Outcome(uploads.RETRY, "Queued", job=31, pending=True) if queued else \
            uploads.Outcome(uploads.DONE, "Confirmed", ref="original-receipt")

    up = make_uploader(tmp_path, sender, names=(NAMES[0],), keys={"wdgwars_key": KEYS["wdgwars_key"]})
    up.kick(manual=True)
    run_worker(up)
    entry = up.ledger.entry(NAMES[0], "wdgwars")
    assert calls == [None]
    assert entry["state"] == uploads.REJECTED and entry.get("review") is True
    if queued:
        assert entry["job"] == 31
    else:
        assert entry.get("ref") == "original-receipt"


def test_already_inflight_success_survives_concurrent_manual_persistence_failure(tmp_path, monkeypatch):
    calls, failing = [], [False]

    def sender(service, path, *args, **kwargs):
        calls.append((path.name, service))
        if len(calls) == 1:
            failing[0] = True
            up.kick(manual=True)
        return uploads.Outcome(uploads.DONE, "Confirmed original request", ref="original-receipt")

    up = make_uploader(tmp_path, sender, keys={"wdgwars_key": KEYS["wdgwars_key"]})
    up.kick(manual=True)
    replace = uploads.os.replace

    def fail_new_admission(source, target):
        if failing[0] and target == up.ledger.path:
            raise OSError("Synthetic failure during an already authorized request")
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(uploads.os, "replace", fail_new_admission)
        up.run_pass(pending_only=True)
    assert calls == [(NAMES[0], "wdgwars")]
    run_worker(up)
    assert Counter(calls) == Counter({(name, "wdgwars"): 1 for name in NAMES})
    assert up.ledger.entry(NAMES[0], "wdgwars")["ref"] == "original-receipt"


def test_pass_limit_with_unvisited_pending_job_uses_job_followup_delay(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_PASS_REQUESTS", 1)
    calls = []
    up = make_uploader(tmp_path, lambda service, path, *a, **kw:
                       calls.append((path.name, service)) or uploads.Outcome(uploads.DONE))
    up.kick(manual=True)
    run_worker(up, passes=1)
    up.ledger.record(NAMES[4], "wdgwars", uploads.Outcome(uploads.RETRY, "Accepted job", job=41, pending=True),
                     up.clock())
    run_worker(up, passes=1)
    assert calls == [(NAMES[0], "wigle"), (NAMES[0], "wdgwars")]
    assert up.ledger.entry(NAMES[4], "wdgwars")["job"] == 41
    assert uploads.JOB_POLL_BACKOFF[0] <= up.next_try - up.clock() < max(uploads.BACKOFF)
