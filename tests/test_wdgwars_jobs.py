"""Queued WDGWars uploads keep their job across retries instead of resending files."""

import errno
import json
import os
import time

import pytest

from quartermaster.online import accounts, uploads
from tests.test_uploads import KEYS, make_aircraft, make_log


def setup_upload(tmp_path, aircraft=False):
    path = make_aircraft(tmp_path / "logs", time.time()) if aircraft else make_log(tmp_path / "logs")
    key_path = tmp_path / "accounts.json"
    accounts.save({"wdgwars_key": KEYS["wdgwars_key"]}, key_path)
    return path, key_path


def reply(value):
    return 200, json.dumps(value).encode()


def test_queued_job_survives_restart_and_only_polls_its_canonical_route(tmp_path, monkeypatch):
    path, key_path = setup_upload(tmp_path)
    before, requests = path.read_bytes(), []
    answers = iter([(202, b'{"ok":true,"job_id":42,"poll_url":"https://other.test/collect"}'),
                    reply({"ok": True, "job_id": 42, "status": "queued"}),
                    reply({"ok": True, "status": "processing"}),
                    reply({"ok": True, "job_id": 42, "status": "done", "result": {}})])

    def request(method, url, headers, parts=(), **kwargs):
        requests.append((method, url, headers, parts))
        return next(answers)

    monkeypatch.setattr(uploads, "_request", request)
    for expected in (uploads.RETRY, uploads.RETRY, uploads.RETRY, uploads.DONE):
        up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
        assert up.run_pass() is (expected == uploads.RETRY)
        entry = uploads.Ledger(up.ledger.path).entry(path.name, "wdgwars")
        assert entry["state"] == expected
        assert entry.get("job") == (42 if expected == uploads.RETRY else None)
    assert [item[0] for item in requests] == ["POST", "GET", "GET", "GET"]
    assert all(item[1] == uploads.ENDPOINTS["wdgwars"] + "/api/v2/upload-job/42" for item in requests[1:])
    assert all(item[2] == {"X-API-Key": KEYS["wdgwars_key"]} and not item[3] for item in requests[1:])
    assert "finished processing" in entry["detail"] and "imported records" in entry["detail"]
    assert up.run_pass() is False and len(requests) == 4 and path.read_bytes() == before


@pytest.mark.parametrize("aircraft", [False, True])
def test_pending_only_pass_finishes_accepted_file_but_leaves_other_logs_untouched(tmp_path, monkeypatch, aircraft):
    path, key_path = setup_upload(tmp_path, aircraft)
    before = path.read_bytes()
    requests = []
    monkeypatch.setattr(uploads, "WDGWARS_AIRCRAFT_BATCH", 1)

    def request(method, url, headers, parts=(), **kwargs):
        requests.append((method, url))
        if len(requests) == 1:
            return 202, b'{"ok":true,"job_id":7}'
        if method == "GET":
            return reply({"ok": True, "status": "done", "result": {"aircraft_imported": 1}})
        assert aircraft and url.endswith("/api/upload")
        return reply({"ok": True, "aircraft_imported": 1})

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {"auto_upload": False}, accounts_path=key_path)
    assert up.run_pass() is True
    # A processing receipt must not grant permission for a subsequently saved file.
    # The initial unrestricted pass is allowed to send every file already present.
    later = make_log(tmp_path / "logs", name="quartermaster_20261119-110640.wigle.csv")
    before = before, later.read_bytes()
    restarted = uploads.Uploader(tmp_path, {"auto_upload": False}, accounts_path=key_path)
    assert restarted.run_pass(pending_only=True) is False
    assert [item[0] for item in requests] == (["POST", "GET", "POST"] if aircraft else ["POST", "GET"])
    assert restarted.ledger.state(path.name, "wdgwars") == uploads.DONE
    assert restarted.ledger.entry(later.name, "wdgwars") == {}
    assert restarted.run_pass(pending_only=True) is False
    assert (path.read_bytes(), later.read_bytes()) == before


@pytest.mark.parametrize("answer", [
    (200, b"<html>temporarily unavailable</html>"), (200, b"{}"), (404, b"{}"), (503, b"{}"),
    reply({"ok": True, "job_id": 8, "status": "done", "result": {}}),
    reply({"ok": True, "job_id": True, "status": "done", "result": {}}),
    reply({"ok": True, "status": "done"}), reply({"ok": True, "status": "done", "result": []}),
    reply({"ok": False, "status": "done", "result": {}}),
    reply({"ok": True, "status": "done", "result": {}, "error": "temporarily unavailable"}),
    TimeoutError("no answer"),
])
def test_unconfirmed_polls_preserve_job_without_resubmitting(tmp_path, monkeypatch, answer):
    path, key_path = setup_upload(tmp_path)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    up.ledger.record(path.name, "wdgwars", uploads.Outcome(uploads.RETRY, job=7), time.time())
    requests = []

    def request(method, url, headers, parts=(), **kwargs):
        requests.append(method)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(uploads, "_request", request)
    assert up.run_pass() is True
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is True
    assert up.ledger.entry(path.name, "wdgwars")["job"] == 7 and requests == ["GET", "GET"]


@pytest.mark.parametrize("status", [401, 403])
def test_key_repair_resumes_the_existing_job(tmp_path, monkeypatch, status):
    path, key_path = setup_upload(tmp_path)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    up.ledger.record(path.name, "wdgwars", uploads.Outcome(uploads.RETRY, job=7), time.time())
    requests = []

    def request(method, url, headers, parts=(), **kwargs):
        requests.append((method, headers["X-API-Key"]))
        if len(requests) == 1:
            return status, b'{"error":"invalid key"}'
        return reply({"ok": True, "status": "done", "result": {"imported": 2}})

    monkeypatch.setattr(uploads, "_request", request)
    assert up.run_pass() is False and up.ledger.state(path.name, "wdgwars") == uploads.AUTH
    assert up.ledger.entry(path.name, "wdgwars")["job"] == 7
    assert up.run_pass() is False and len(requests) == 1
    accounts.save({"wdgwars_key": "a" * 64}, key_path)
    assert up.run_pass() is False and up.ledger.state(path.name, "wdgwars") == uploads.DONE
    assert requests == [("GET", KEYS["wdgwars_key"]), ("GET", "a" * 64)]


@pytest.mark.parametrize("job", [None, True, False, -1, 0, 1.5, "../other", "7", {}, []])
def test_queued_submission_requires_a_positive_integer_job_id(tmp_path, monkeypatch, job):
    path = make_log(tmp_path)
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (202, json.dumps({"ok": True, "job_id": job}).encode()))
    outcome = uploads.upload("wdgwars", path, KEYS)
    assert outcome.state == uploads.RETRY and outcome.job is None and "unconfirmed" in outcome.detail


@pytest.mark.parametrize("answer", [
    {"ok": True, "job_id": 7, "status": "failed", "error": "unparsable header"},
    {"ok": True, "status": "failed", "result": {"error": "unparsable header"}},
    {"ok": True, "status": "done", "result": {"error": "unparsable header"}},
])
def test_failed_processing_is_visible_and_keeps_original_file(tmp_path, monkeypatch, answer):
    path, key_path = setup_upload(tmp_path)
    before = path.read_bytes()
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    up.ledger.record(path.name, "wdgwars", uploads.Outcome(uploads.RETRY, job=7), time.time())
    requests = []
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (requests.append(a[0]) or reply(answer)))
    assert up.run_pass() is False
    entry = up.ledger.entry(path.name, "wdgwars")
    assert entry["state"] == uploads.REJECTED and "unparsable header" in entry["detail"] and "job" not in entry
    assert up.run_pass() is False and requests == ["GET"] and path.read_bytes() == before


def test_unsaved_queued_job_pauses_requests_until_storage_recovers(tmp_path, monkeypatch):
    path, key_path = setup_upload(tmp_path)
    requests, failing = [], [False]
    replace = os.replace

    def save(source, target):
        if str(target).endswith("uploads.json") and failing[0]:
            raise OSError(errno.ENOSPC, "storage full")
        replace(source, target)

    def request(method, url, headers, parts=(), **kwargs):
        requests.append(method)
        if method == "POST":
            info = path.stat()
            bound = uploads.Ledger(tmp_path / "uploads.json").entry(path.name, "wdgwars")
            assert bound["source"] == {"size": info.st_size, "mtime_ns": info.st_mtime_ns}
            assert "job" not in bound
            failing[0] = True  # Lose the queued-job receipt save, not the pre-send binding.
            return 202, b'{"ok":true,"job_id":7}'
        assert uploads.Ledger(tmp_path / "uploads.json").entry(path.name, "wdgwars")["job"] == 7
        return reply({"ok": True, "status": "done", "result": {}})

    monkeypatch.setattr(uploads.os, "replace", save)
    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is True and up.ledger.unsaved
    assert up.run_pass() is True and requests == ["POST"]
    failing[0] = False
    assert up.run_pass() is False and requests == ["POST", "GET"]


@pytest.mark.parametrize("aircraft", [False, True])
def test_old_queued_success_is_migrated_and_polled_without_resubmitting(tmp_path, monkeypatch, aircraft):
    path, key_path = setup_upload(tmp_path, aircraft)
    before = path.read_bytes()
    ledger_path = tmp_path / "uploads.json"
    old = {path.name: {"wdgwars": {"state": uploads.DONE, "detail": "WDGWars has it (job 77)", "ref": "77"}}}
    ledger_path.write_text(json.dumps(old))
    requests = []

    def request(method, url, headers, parts=(), **kwargs):
        saved = json.loads(ledger_path.read_text())[path.name]["wdgwars"]
        assert saved["state"] == uploads.RETRY and saved["job"] == 77
        requests.append((method, url))
        return reply({"ok": True, "status": "processing"}) if len(requests) == 1 else \
            reply({"ok": True, "status": "done", "result": {}})

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.ledger.unsaved and up.run_pass() is True
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is False
    entry = up.ledger.entry(path.name, "wdgwars")
    if aircraft:
        assert entry["state"] == uploads.REJECTED and entry["review"] is True
        assert entry["job"] == 77 and entry["job_result"] == uploads.DONE
        assert "source" not in entry and "Batch history needs review" in entry["detail"]
    else:
        assert entry["state"] == uploads.DONE and "job" not in entry
    assert up.run_pass() is False and path.read_bytes() == before
    assert requests == [("GET", uploads.ENDPOINTS["wdgwars"] + "/api/v2/upload-job/77")] * 2


@pytest.mark.parametrize("detail,ref,state", [
    ("WDGWars has it", "77", uploads.DONE), ("WDGWars has it (job 77)", "78", uploads.DONE),
    ("WDGWars has it (job 0)", "0", uploads.DONE), ("WDGWars has it (job 77)", "77", uploads.REJECTED),
    ("Another receipt", "77", uploads.DONE),
])
def test_only_the_known_legacy_queued_receipt_is_migrated(tmp_path, detail, ref, state):
    path = tmp_path / "uploads.json"
    old = {"log": {"wdgwars": {"state": state, "detail": detail, "ref": ref}}}
    path.write_text(json.dumps(old))
    ledger = uploads.Ledger(path)
    assert ledger.data == old and not ledger.unsaved
