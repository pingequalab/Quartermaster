"""Application receipts and resumable mesh delivery, using synthetic replies only."""

import base64
import errno
import gzip
import http.client
import json
import os
import socket
import ssl
import stat
import time

import pytest

from quartermaster.aircraft import adsb
from quartermaster.lora import mesh
from quartermaster.online import accounts, uploads
from tests.test_lora import mesh_file
from tests.test_uploads import KEYS, make_aircraft, make_log


@pytest.mark.parametrize("service,aircraft,status", [
    ("wigle", False, 200),
    ("wdgwars", False, 200), ("wdgwars", False, 201), ("wdgwars", False, 202),
    ("wdgwars", True, 200), ("wdgwars", True, 201), ("wdgwars", True, 202),
])
@pytest.mark.parametrize("body", [b"", b"{}", b"[]", b"null", b"<html>service unavailable</html>"])
def test_http_success_without_a_receipt_is_unconfirmed(tmp_path, monkeypatch, service, aircraft, status, body):
    path = make_aircraft(tmp_path, time.time()) if aircraft else make_log(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (status, body))
    outcome = uploads.upload(service, path, KEYS)
    assert outcome.state == uploads.RETRY and "unconfirmed" in outcome.detail
    assert "has it" not in outcome.detail and path.read_bytes() == before


@pytest.mark.parametrize("service,field", [("wigle", "success"), ("wdgwars", "ok")])
@pytest.mark.parametrize("value", [None, "true", 1])
def test_success_indicator_must_be_explicit(tmp_path, monkeypatch, service, field, value):
    path = make_log(tmp_path)
    reply = json.dumps({field: value}).encode()
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, reply))
    assert uploads.upload(service, path, KEYS).state == uploads.RETRY


@pytest.mark.parametrize("service,status,reply,state,ref", [
    ("wigle", 200, {"success": True}, uploads.DONE, ""),
    ("wigle", 200, {"success": True, "results": {"transids": [{"transId": "T-1"}]}}, uploads.DONE, "T-1"),
    ("wigle", 200, {"success": False, "message": "already received"}, uploads.DUPLICATE, ""),
    ("wigle", 200, {"success": False, "message": "invalid file"}, uploads.REJECTED, ""),
    ("wigle", 200, {"success": True, "error": "invalid file"}, uploads.REJECTED, ""),
    ("wdgwars", 200, {"ok": True}, uploads.DONE, ""),
    ("wdgwars", 202, {"ok": True, "job_id": 77}, uploads.RETRY, "77"),
    ("wdgwars", 409, {"error": "duplicate_upload"}, uploads.DUPLICATE, ""),
    ("wdgwars", 200, {"ok": False}, uploads.REJECTED, ""),
    ("wdgwars", 202, {"ok": True, "error": "invalid file"}, uploads.REJECTED, ""),
])
def test_existing_receipts_and_refusals_keep_their_meaning(tmp_path, monkeypatch, service, status, reply, state, ref):
    path = make_log(tmp_path)
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (status, json.dumps(reply).encode()))
    outcome = uploads.upload(service, path, KEYS)
    assert (outcome.state, outcome.ref) == (state, ref)


@pytest.mark.parametrize("failure", [
    TimeoutError(), ConnectionResetError(), socket.gaierror(), http.client.RemoteDisconnected(),
    ssl.SSLError("connection failed"), ssl.SSLCertVerificationError(1, "certificate has expired"),
])
@pytest.mark.parametrize("confirmed_now", [0, 1])
def test_mesh_connection_failure_preserves_confirmed_progress(tmp_path, monkeypatch, failure, confirmed_now):
    path = mesh_file(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(mesh, "WARDRIFT_BATCH", 1)
    reporter = uploads.Reporter({})
    requests = []

    def request(method, url, headers, parts, **kwargs):
        body = json.loads(parts[0])
        requests.append(body)
        if len(requests) > confirmed_now:
            raise failure
        return 200, json.dumps({"ok": True, "batch_id": body["batch_id"], "receipt_id": "test-receipt"}).encode()

    monkeypatch.setattr(uploads, "_request", request)
    outcome = uploads.upload("wardrift", path, KEYS, reporter=reporter, sent=1)
    assert outcome.state == uploads.RETRY and outcome.sent == 1 + confirmed_now
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    ledger.record(path.name, "wardrift", outcome, time.time())
    restored = uploads.Ledger(ledger.path)
    sent = restored.entry(path.name, "wardrift")["sent"]
    assert sent == 1 + confirmed_now
    remaining = []

    def accepted(method, url, headers, parts, **kwargs):
        body = json.loads(parts[0])
        remaining.extend(body["nodes"])
        return 200, json.dumps({"ok": True, "batch_id": body["batch_id"], "receipt_id": "test-receipt"}).encode()

    monkeypatch.setattr(uploads, "_request", accepted)
    resumed = uploads.upload("wardrift", path, KEYS, reporter=reporter, sent=sent)
    expected = mesh.wardrift_nodes(mesh.load(path), time.time())[sent:]
    assert resumed.state == uploads.DONE and remaining == expected
    assert path.read_bytes() == before


def test_ledger_syncs_file_before_replace_and_directory_afterward(tmp_path, monkeypatch):
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    events = []
    fsync, replace = os.fsync, os.replace

    def sync(fd):
        events.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        fsync(fd)

    def renamed(source, destination):
        events.append("replace")
        replace(source, destination)

    monkeypatch.setattr(uploads.os, "fsync", sync)
    monkeypatch.setattr(uploads.os, "replace", renamed)
    assert ledger.record("log", "wardrift", uploads.Outcome(uploads.RETRY, sent=2), time.time())
    assert events == ["file", "replace", "directory"]
    assert ledger.path.stat().st_mode & 0o777 == 0o600
    assert uploads.Ledger(ledger.path).entry("log", "wardrift")["sent"] == 2


@pytest.mark.parametrize("directory", [False, True])
def test_real_ledger_sync_failure_pauses_until_storage_recovers(tmp_path, monkeypatch, directory):
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    assert ledger.record("log", "wardrift", uploads.Outcome(uploads.RETRY, sent=1), time.time())
    old = ledger.path.read_bytes()
    fsync = os.fsync
    failing = [True]

    def sync(fd):
        if failing[0] and stat.S_ISDIR(os.fstat(fd).st_mode) == directory:
            raise OSError(errno.EIO, "storage unavailable")
        fsync(fd)

    monkeypatch.setattr(uploads.os, "fsync", sync)
    assert not ledger.record("log", "wardrift", uploads.Outcome(uploads.RETRY, sent=2), time.time())
    assert ledger.unsaved and not ledger.save()
    if not directory:
        assert ledger.path.read_bytes() == old
    assert ledger.entry("log", "wardrift")["sent"] == 2
    failing[0] = False
    assert ledger.save() and not ledger.unsaved
    assert uploads.Ledger(ledger.path).entry("log", "wardrift")["sent"] == 2


@pytest.mark.parametrize("number", [errno.EINVAL, errno.ENOTSUP])
def test_ledger_keeps_filesystem_compatibility_when_sync_is_unsupported(tmp_path, monkeypatch, number):
    def unsupported(fd):
        raise OSError(number, "sync unsupported")
    monkeypatch.setattr(uploads.os, "fsync", unsupported)
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    assert ledger.record("log", "wdgwars", uploads.Outcome(uploads.DONE), time.time())
    assert uploads.Ledger(ledger.path).state("log", "wdgwars") == uploads.DONE


@pytest.mark.parametrize("all_services", [False, True])
def test_failed_ledger_save_blocks_later_services_and_retries_even_when_settled(tmp_path, monkeypatch, all_services):
    path = make_log(tmp_path / "logs")
    key_path = tmp_path / "accounts.json"
    accounts.save(KEYS if all_services else {"wdgwars_key": KEYS["wdgwars_key"]}, key_path)
    sent = []

    def sender(service, path, *args, **kwargs):
        info = path.stat()
        bound = uploads.Ledger(up.ledger.path).entry(path.name, service)
        assert bound["source"] == {"size": info.st_size, "mtime_ns": info.st_mtime_ns}
        if not sent:
            failing[0] = True  # Fail the receipt save, after the source binding is durable.
        sent.append(service)
        return uploads.Outcome(uploads.DONE)

    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path, sender=sender)
    replace, failing = os.replace, [False]

    def save(source, destination):
        if destination == up.ledger.path and failing[0]:
            raise OSError(errno.ENOSPC, "storage full")
        replace(source, destination)

    monkeypatch.setattr(uploads.os, "replace", save)
    assert up.run_pass() is True and len(sent) == 1 and up.ledger.unsaved
    assert uploads.Ledger(up.ledger.path).state(path.name, sent[0]) == uploads.RETRY
    assert up.run_pass() is True and len(sent) == 1
    failing[0] = False
    assert up.run_pass() is False and not up.ledger.unsaved
    expected = list(uploads.SERVICES) if all_services else ["wdgwars"]
    assert sent == expected and path.exists()
    restarted = uploads.Uploader(tmp_path, {}, accounts_path=key_path, sender=sender)
    assert restarted.run_pass() is False and sent == expected


@pytest.mark.parametrize("failure", [None, 503, TimeoutError(), b"{}"])
def test_aircraft_receipts_resume_on_both_services_without_resending_confirmed_parts(tmp_path, monkeypatch, failure):
    path = make_aircraft(tmp_path / "logs", time.time(), count=5)
    before = path.read_bytes()
    key_path = tmp_path / "accounts.json"
    accounts.save({key: KEYS[key] for key in ("wdgwars_key", "wardrift_key")}, key_path)
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    requests = []
    failed = [False]

    def request(method, url, headers, parts, **kwargs):
        name = headers.get("X-File-Name", "wdgwars")
        requests.append(name)
        if "wdgwars" in url:
            return 200, b'{"ok":true,"aircraft_imported":5}'
        if "part2" in name and failure is not None and not failed[0]:
            failed[0] = True
            if isinstance(failure, Exception):
                raise failure
            return (200, failure) if isinstance(failure, bytes) else (failure, b"{}")
        count = len(json.loads(gzip.decompress(parts[0]))["aircraft"])
        return 200, json.dumps({"item_count": count}).encode()

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is (failure is not None)
    if failure is not None:
        entry = up.ledger.entry(path.name, "wardrift")
        assert entry["state"] == uploads.RETRY and entry["sent"] == 1 and "Part 2" in entry["detail"]
        up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
        assert up.run_pass() is False
    assert requests.count("wdgwars") == 1 and requests.count(path.name) == 1
    assert requests.count(adsb.part_name(path.name, 2)) == (2 if failure is not None else 1)
    assert requests.count(adsb.part_name(path.name, 3)) == 1
    assert up.marks(path.name) == {"wigle": "none", "wdgwars": "done", "wardrift": "done"}
    assert uploads.Ledger(up.ledger.path).state(path.name, "wardrift") == uploads.DONE
    assert path.read_bytes() == before


@pytest.mark.parametrize("aircraft", [False, True])
@pytest.mark.parametrize("fail_after", [1, 3])
def test_wardrift_pauses_between_batches_until_receipt_progress_is_durable(tmp_path, monkeypatch, aircraft, fail_after):
    path = make_aircraft(tmp_path / "logs", time.time(), count=5) if aircraft else mesh_file(tmp_path / "logs")
    before = path.read_bytes()
    key_path = tmp_path / "accounts.json"
    accounts.save({"wardrift_key": KEYS["wardrift_key"]}, key_path)
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    monkeypatch.setattr(mesh, "WARDRIFT_BATCH", 1)
    requests = []

    def request(method, url, headers, parts, **kwargs):
        body = json.loads(gzip.decompress(parts[0]) if aircraft else parts[0])
        requests.append(body)
        answer = {"item_count": len(body["aircraft"])} if aircraft else {
            "ok": True, "batch_id": body["batch_id"], "receipt_id": "test-receipt"}
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    replace, failing = os.replace, [True]

    def save(source, destination):
        if destination == up.ledger.path and failing[0] and len(requests) >= fail_after:
            raise OSError(errno.ENOSPC, "storage full")
        replace(source, destination)

    monkeypatch.setattr(uploads.os, "replace", save)
    assert up.run_pass() is True and len(requests) == fail_after
    assert up.ledger.entry(path.name, "wardrift")["sent"] == fail_after
    assert up.ledger.state(path.name, "wardrift") == uploads.RETRY
    assert up.run_pass() is True and len(requests) == fail_after
    failing[0] = False
    assert up.run_pass() is False and len(requests) == 3
    assert up.ledger.state(path.name, "wardrift") == uploads.DONE and not up.ledger.unsaved
    restarted = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert restarted.run_pass() is False and len(requests) == 3
    assert path.read_bytes() == before


def test_wdgwars_mesh_also_stops_between_batches_if_progress_cannot_be_saved(tmp_path, monkeypatch):
    path = mesh_file(tmp_path)
    monkeypatch.setattr(mesh, "WDGWARS_BATCH", 1)
    requests = []

    def request(*args, **kwargs):
        requests.append(args)
        return 200, b'{"ok":true,"meshcore_imported":1}'

    monkeypatch.setattr(uploads, "_request", request)
    outcome = uploads.upload("wdgwars", path, KEYS, progress=lambda outcome: False)
    assert outcome.state == uploads.RETRY and "storage" in outcome.detail and len(requests) == 1


@pytest.mark.parametrize("receipt", [
    {"meshcore_imported": 1}, {"meshcore_rejected": 1}, {"meshcore_merged": 1},
    {"meshcore_imported": 2, "meshcore_already_seen": 2},
    {"meshcore_already_seen": 2, "meshcore_merged": 1},
    {"meshcore_imported": 0, "meshcore_already_seen": 0},
    {"meshcore_imported": True}, {"meshcore_imported": "2"}, {"meshcore_rejected": -1},
])
def test_mesh_receipt_must_account_for_the_whole_batch_before_advancing(tmp_path, monkeypatch, receipt):
    path = mesh_file(tmp_path)
    before, checkpoints = path.read_bytes(), []
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(dict(ok=True, **receipt)).encode()))
    outcome = uploads.upload("wdgwars", path, KEYS, progress=lambda entry: checkpoints.append(entry) or True)
    assert outcome.state == uploads.RETRY and outcome.sent == 0 and not checkpoints
    assert "unconfirmed" in outcome.detail and path.read_bytes() == before


@pytest.mark.parametrize("receipt,state", [
    ({"meshcore_imported": 2}, uploads.DONE),
    ({"meshcore_already_seen": 2}, uploads.DUPLICATE),
    ({"meshcore_merged": 2}, uploads.DONE),
    ({"meshcore_imported": 1, "meshcore_rejected": 1}, uploads.DONE),
    ({"meshcore_imported": 1, "meshcore_merged": 1}, uploads.DONE),
    ({"meshcore_rejected": 2}, uploads.REJECTED),
    ({"info": "Already uploaded recently"}, uploads.DUPLICATE),
    ({"meshcore_imported": 0, "note": "No new processing"}, uploads.DUPLICATE),
])
def test_complete_and_legacy_mesh_receipts_remain_usable(tmp_path, monkeypatch, receipt, state):
    path = mesh_file(tmp_path)
    checkpoints = []
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(dict(ok=True, **receipt)).encode()))
    outcome = uploads.upload("wdgwars", path, KEYS, progress=lambda entry: checkpoints.append(entry) or True)
    assert outcome.state == state and len(checkpoints) == 1 and checkpoints[0].sent == 2
    if receipt.get("meshcore_merged"):
        assert "merged" in outcome.detail


def test_mesh_ambiguous_second_batch_keeps_first_receipt_through_restart(tmp_path, monkeypatch):
    path = mesh_file(tmp_path / "logs")
    before = path.read_bytes()
    monkeypatch.setattr(mesh, "WDGWARS_BATCH", 1)
    key_path = tmp_path / "accounts.json"
    accounts.save({"wdgwars_key": KEYS["wdgwars_key"]}, key_path)
    records = mesh.wdgwars_records(mesh.load(path))
    requests = []

    def request(method, url, headers, parts, **kwargs):
        body = json.loads(base64.b64decode(json.loads(parts[0])["data"]))
        requests.append(body["meshcore_nodes"][0]["node_id"])
        if len(requests) == 2:
            return 200, b'{"ok":true,"meshcore_imported":1,"meshcore_merged":1}'
        return 200, b'{"ok":true,"meshcore_imported":1}'

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is True
    saved = up.ledger.entry(path.name, "wdgwars")
    assert saved["sent"] == 1 and saved["counts"]["new"] == 1
    restarted = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert restarted.run_pass() is False
    assert requests == [records[0]["node_id"], records[1]["node_id"], records[1]["node_id"]]
    assert restarted.ledger.state(path.name, "wdgwars") == uploads.DONE and path.read_bytes() == before


@pytest.mark.parametrize("accept_first", [False, True])
@pytest.mark.parametrize("fail_after", [1, 2])
def test_wdgwars_mesh_resumes_its_cursor_and_keeps_refused_counts(tmp_path, monkeypatch, accept_first, fail_after):
    path = mesh_file(tmp_path / "logs")
    before = path.read_bytes()
    nodes = mesh.wdgwars_records(mesh.load(path))
    assert len(nodes) == 2
    key_path = tmp_path / "accounts.json"
    accounts.save({"wdgwars_key": KEYS["wdgwars_key"]}, key_path)
    monkeypatch.setattr(mesh, "WDGWARS_BATCH", 1)
    requests = []

    def request(method, url, headers, parts, **kwargs):
        envelope = json.loads(parts[0])
        body = json.loads(base64.b64decode(envelope["data"]))
        node = body["meshcore_nodes"][0]["node_id"]
        requests.append(node)
        if accept_first and node == nodes[0]["node_id"]:
            return 200, b'{"ok":true,"meshcore_imported":1}'
        return 200, b'{"ok":true,"meshcore_rejected":1,"meshcore_reject_reasons":{"bad_position":1}}'

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    replace, failing = os.replace, [True]

    def save(source, destination):
        if destination == up.ledger.path and failing[0] and len(requests) >= fail_after:
            raise OSError(errno.ENOSPC, "storage full")
        replace(source, destination)

    monkeypatch.setattr(uploads.os, "replace", save)
    assert up.run_pass() is True and len(requests) == fail_after
    entry = up.ledger.entry(path.name, "wdgwars")
    assert entry["sent"] == fail_after and entry["counts"]["refused"] == fail_after - int(accept_first)
    assert up.run_pass() is True and len(requests) == fail_after
    failing[0] = False
    assert up.ledger.save()
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is False and requests == [node["node_id"] for node in nodes]
    entry = up.ledger.entry(path.name, "wdgwars")
    assert entry["state"] == (uploads.DONE if accept_first else uploads.REJECTED)
    assert ("1 new, 1 refused" if accept_first else "refused all 2 nodes") in entry["detail"]
    assert "sent" not in entry and "counts" not in entry and path.read_bytes() == before
    assert up.run_pass() is False and len(requests) == 2
