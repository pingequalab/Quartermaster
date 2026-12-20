"""Unconfirmed mesh responses remain retryable without replaying confirmed batches."""

import base64
import json

import pytest

from quartermaster.lora import mesh
from quartermaster.online import accounts, uploads
from tests.test_lora import mesh_file
from tests.test_uploads import KEYS


@pytest.mark.parametrize("service", ["wdgwars", "wardrift"])
@pytest.mark.parametrize("reply", [b"", b"{}", b"[]", b"null", b"<html>temporarily unavailable</html>",
                                    b'{"ok":true}'])
def test_unconfirmed_mesh_success_stays_retryable(tmp_path, monkeypatch, service, reply):
    path = mesh_file(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, reply))
    outcome = uploads.upload(service, path, KEYS)
    assert outcome.state == uploads.RETRY and "unconfirmed" in outcome.detail
    assert outcome.sent == 0 and path.read_bytes() == before


@pytest.mark.parametrize("count", [None, True, "1", -1, 3])
def test_malformed_wdgwars_mesh_counts_are_not_a_receipt(tmp_path, monkeypatch, count):
    path = mesh_file(tmp_path)
    reply = json.dumps({"ok": True, "meshcore_imported": count}).encode()
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, reply))
    outcome = uploads.upload("wdgwars", path, KEYS)
    assert outcome.state == uploads.RETRY and "unconfirmed" in outcome.detail


@pytest.mark.parametrize("service", ["wdgwars", "wardrift"])
def test_explicit_mesh_refusal_is_not_hidden_by_success_fields(tmp_path, monkeypatch, service):
    path = mesh_file(tmp_path)

    def request(method, url, headers, parts, **kwargs):
        payload = json.loads(parts[0])
        answer = {"ok": True, "error": "invalid records", "meshcore_imported": 2,
                  "batch_id": payload.get("batch_id"), "receipt_id": "receipt"}
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    outcome = uploads.upload(service, path, KEYS)
    assert outcome.state == uploads.REJECTED and "invalid records" in outcome.detail
    assert outcome.sent == 0


@pytest.mark.parametrize("merged", [False, True])
def test_zero_wdgwars_mesh_counters_leave_delivery_unconfirmed_across_restart(tmp_path, monkeypatch, merged):
    path = mesh_file(tmp_path / "logs")
    before = path.read_bytes()
    key_path = tmp_path / "accounts.json"
    accounts.save({"wdgwars_key": KEYS["wdgwars_key"]}, key_path)
    empty = dict(ok=True, meshcore_imported=0, meshcore_already_seen=0, meshcore_rejected=0)
    if merged:
        empty["meshcore_merged"] = 0
    requests = []

    def request(method, url, headers, parts, **kwargs):
        requests.append(json.loads(base64.b64decode(json.loads(parts[0])["data"]))["meshcore_nodes"])
        answer = empty if len(requests) == 1 else {"ok": True, "meshcore_imported": len(requests[-1])}
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is True
    entry = up.ledger.entry(path.name, "wdgwars")
    assert entry["state"] == uploads.RETRY and "unconfirmed" in entry["detail"]
    assert entry.get("sent", 0) == 0 and up.marks(path.name)["wdgwars"] == "waiting"
    restarted = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert restarted.run_pass() is False and restarted.ledger.state(path.name, "wdgwars") == uploads.DONE
    assert len(requests) == 2 and requests[0] == requests[1]
    assert path.read_bytes() == before


@pytest.mark.parametrize("service", ["wdgwars", "wardrift"])
def test_unconfirmed_second_mesh_batch_resumes_after_restart(tmp_path, monkeypatch, service):
    path = mesh_file(tmp_path / "logs")
    before = path.read_bytes()
    key_path = tmp_path / "accounts.json"
    accounts.save({service + "_key": KEYS[service + "_key"]}, key_path)
    monkeypatch.setattr(mesh, "WDGWARS_BATCH", 1)
    monkeypatch.setattr(mesh, "WARDRIFT_BATCH", 1)
    requests = []

    def request(method, url, headers, parts, **kwargs):
        payload = json.loads(parts[0])
        records = json.loads(base64.b64decode(payload["data"]))["meshcore_nodes"] if service == "wdgwars" \
            else payload["nodes"]
        requests.append(records[0]["node_id"])
        if len(requests) == 2:
            return 200, b"<html>upstream temporarily unavailable</html>"
        answer = {"ok": True, "meshcore_imported": 1} if service == "wdgwars" else {
            "ok": True, "batch_id": payload["batch_id"], "receipt_id": "test-receipt"}
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert up.run_pass() is True
    partial = up.ledger.entry(path.name, service)
    assert partial["state"] == uploads.RETRY and partial["sent"] == 1
    assert up.marks(path.name)[service] == "waiting"
    restarted = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert restarted.run_pass() is False
    assert requests.count(requests[0]) == 1 and requests[1] == requests[2]
    assert restarted.marks(path.name)[service] == "done"
    assert path.read_bytes() == before


@pytest.mark.parametrize("accepted,expected", [(None, "acceptance count unavailable"),
                                               (0, "0 reports accepted"), (2, "2 reports accepted")])
def test_wardrift_reports_its_receipt_count_without_inventing_acceptance(tmp_path, monkeypatch, accepted, expected):
    path = mesh_file(tmp_path)

    def request(method, url, headers, parts, **kwargs):
        payload = json.loads(parts[0])
        answer = {"ok": True, "batch_id": payload["batch_id"], "receipt_id": "test-receipt"}
        if accepted is not None:
            answer["reports_accepted"] = accepted
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    outcome = uploads.upload("wardrift", path, KEYS)
    assert outcome.state == uploads.DONE and outcome.detail == "Wardrift confirmed 3 nodes; " + expected
    assert outcome.ref == "test-receipt"


@pytest.mark.parametrize("accepted", [None, True, "2", -1, 4])
def test_invalid_explicit_wardrift_mesh_counts_remain_unconfirmed(tmp_path, monkeypatch, accepted):
    path = mesh_file(tmp_path)

    def request(method, url, headers, parts, **kwargs):
        payload = json.loads(parts[0])
        answer = {"ok": True, "batch_id": payload["batch_id"], "receipt_id": "test-receipt",
                  "reports_accepted": accepted}
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    outcome = uploads.upload("wardrift", path, KEYS)
    assert outcome.state == uploads.RETRY and "unconfirmed" in outcome.detail and outcome.sent == 0


def test_wardrift_acceptance_totals_and_receipt_survive_final_checkpoint_retry(tmp_path, monkeypatch):
    path = mesh_file(tmp_path / "logs")
    key_path = tmp_path / "accounts.json"
    accounts.save({"wardrift_key": KEYS["wardrift_key"]}, key_path)
    monkeypatch.setattr(mesh, "WARDRIFT_BATCH", 1)
    requests = []

    def request(method, url, headers, parts, **kwargs):
        payload = json.loads(parts[0])
        requests.append(payload["nodes"][0]["node_id"])
        answer = {"ok": True, "batch_id": payload["batch_id"], "receipt_id": "receipt-%d" % len(requests),
                  "reports_accepted": int(len(requests) != 2)}
        return 200, json.dumps(answer).encode()

    monkeypatch.setattr(uploads, "_request", request)
    up = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    info = path.stat()
    source = {"size": info.st_size, "mtime_ns": info.st_mtime_ns}
    assert up.ledger.bind_source(path.name, "wardrift", source, 123)
    # Simulate interruption after the final durable checkpoint, before the terminal outcome is recorded.
    outcome = uploads.upload("wardrift", path, KEYS,
                             progress=lambda part: up.ledger.record(path.name, "wardrift", part, 123))
    assert outcome.detail == "Wardrift confirmed 3 nodes; 2 reports accepted"
    assert up.ledger.entry(path.name, "wardrift")["sent"] == 3
    assert uploads.Ledger(up.ledger.path).entry(path.name, "wardrift")["source"] == source
    restarted = uploads.Uploader(tmp_path, {}, accounts_path=key_path)
    assert restarted.run_pass() is False and len(requests) == 3
    entry = restarted.ledger.entry(path.name, "wardrift")
    assert entry["detail"] == outcome.detail and entry["ref"] == "receipt-3"
