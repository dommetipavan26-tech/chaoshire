"""Tests for the immutable, SHA-256 hash-chained operational and agent audit ledger."""

from __future__ import annotations

from pathlib import Path

from conftest import operator_client
from fastapi.testclient import TestClient

import backend
from chaoshire import audit_log
from chaoshire.repository import connect

client = operator_client()
CSV = "person,group,outcome\nSecret-P1,A,advance\nSecret-P2,A,reject\nSecret-P3,B,advance\nSecret-P4,B,reject\n"


def test_empty_ledger_verifies_and_endpoints_require_operator_key():
    public = TestClient(backend.app)
    assert public.get("/api/ops/audit-log").status_code == 401
    assert public.post("/api/ops/audit-log/verify").status_code == 401

    listing = client.get("/api/ops/audit-log")
    assert listing.status_code == 200
    assert listing.json() == {"events": [], "count": 0}

    verified = client.post("/api/ops/audit-log/verify")
    assert verified.status_code == 200
    body = verified.json()
    assert body["valid"] is True
    assert body["checked_events"] == 0
    assert body["head_hash"] == audit_log.GENESIS_HASH
    assert body["broken_at_seq"] is None


def test_lifecycle_routes_append_hash_chained_events_without_pii(monkeypatch, tmp_path):
    database = tmp_path / "ledger.db"
    monkeypatch.setenv("CHAOSHIRE_DB_PATH", str(database))

    uploaded = client.post(
        "/api/upload",
        json={
            "audit_name": "Ledger check",
            "csv": CSV,
            "decision_column": "outcome",
            "favorable_values": ["advance"],
            "protected_attributes": ["group"],
            "candidate_id_column": "person",
            "minimum_group_size": 2,
        },
    )
    assert uploaded.status_code == 200
    audit_id = uploaded.json()["audit_id"]
    upload_token = uploaded.json()["audit_access_token"]

    rotated = client.post(f"/api/audits/{audit_id}/token")
    assert rotated.status_code == 200
    new_token = rotated.json()["audit_access_token"]

    review = client.post(
        "/api/agent/review",
        json={"model": "legacy", "dataset": "demo", "include_chaos": True},
    )
    assert review.status_code == 200

    gate = client.post(
        "/api/gate",
        json={"baseline_model": "legacy", "candidate_model": "trained"},
    )
    assert gate.status_code == 200

    deleted = client.delete(f"/api/audits/{audit_id}")
    assert deleted.status_code == 200

    # Check chain linkage across all 5 events (newest-first from API).
    events = client.get("/api/ops/audit-log", params={"limit": 20}).json()["events"]
    assert len(events) == 5
    actions_newest_first = [e["action"] for e in events]
    assert actions_newest_first == [
        "audit.deleted",
        "gate.evaluated",
        "agent.reviewed",
        "audit.token.rotated",
        "audit.published",
    ]

    ordered = list(reversed(events))
    assert ordered[0]["prev_hash"] == audit_log.GENESIS_HASH
    for previous, current in zip(ordered, ordered[1:], strict=False):
        assert current["prev_hash"] == previous["entry_hash"]

    # Filtering by action and resource_id works cleanly.
    filtered = client.get(
        "/api/ops/audit-log",
        params={"action": "audit.token.rotated", "resource_id": audit_id},
    ).json()
    assert filtered["count"] == 1
    assert filtered["events"][0]["action"] == "audit.token.rotated"

    # Full chain verification succeeds.
    verification = client.post("/api/ops/audit-log/verify").json()
    assert verification["valid"] is True
    assert verification["checked_events"] == 5
    assert verification["head_hash"] == ordered[-1]["entry_hash"]

    # Neither raw candidate IDs nor plaintext tokens exist anywhere in the DB file.
    raw = Path(database).read_bytes()
    assert b"Secret-P1" not in raw
    assert upload_token.encode() not in raw
    assert new_token.encode() not in raw


def test_verify_chain_detects_content_tampering_and_row_deletion():
    for i in range(3):
        audit_log.record_event(
            action="test.event",
            actor_type="operator",
            actor_id="tester",
            resource_id=f"RES-{i}",
            inputs={"step": i},
            outputs={"ok": True},
        )
    assert audit_log.verify_chain()["valid"] is True

    # Tamper test 1: alter a column in seq 1.
    with connect() as connection:
        connection.execute("UPDATE audit_events SET action = 'tampered' WHERE seq = 1")
    result = audit_log.verify_chain()
    assert result["valid"] is False
    assert result["broken_at_seq"] == 1
    assert "altered" in result["reason"]

    # Restore seq 1, then delete middle row seq 2 to test link mismatch.
    with connect() as connection:
        connection.execute("UPDATE audit_events SET action = 'test.event' WHERE seq = 1")
        connection.execute("DELETE FROM audit_events WHERE seq = 2")
    result_deleted = audit_log.verify_chain()
    assert result_deleted["valid"] is False
    assert result_deleted["broken_at_seq"] == 3
    assert "Chain link mismatch" in result_deleted["reason"]


def test_audit_log_dispatches_to_postgres_when_active(monkeypatch):
    monkeypatch.setenv("CHAOSHIRE_DB_BACKEND", "postgres")
    captured: list[dict] = []

    def fake_append(**kwargs):
        entry_hash = kwargs["hash_fn"](
            event_id=kwargs["event_id"],
            timestamp=kwargs["timestamp"],
            request_id=kwargs["request_id"],
            actor_type=kwargs["actor_type"],
            actor_id=kwargs["actor_id"],
            action=kwargs["action"],
            resource_id=kwargs["resource_id"],
            input_hash=kwargs["input_hash"],
            output_hash=kwargs["output_hash"],
            details=kwargs["details"],
            prev_hash=kwargs["genesis_hash"],
        )
        row = {
            "seq": 1,
            "event_id": kwargs["event_id"],
            "timestamp": kwargs["timestamp"],
            "request_id": kwargs["request_id"],
            "actor_type": kwargs["actor_type"],
            "actor_id": kwargs["actor_id"],
            "action": kwargs["action"],
            "resource_id": kwargs["resource_id"],
            "input_hash": kwargs["input_hash"],
            "output_hash": kwargs["output_hash"],
            "details": kwargs["details"],
            "prev_hash": kwargs["genesis_hash"],
            "entry_hash": entry_hash,
        }
        captured.append(row)
        return row

    monkeypatch.setattr("chaoshire.repository_postgres.append_audit_event", fake_append)
    monkeypatch.setattr(
        "chaoshire.repository_postgres.list_audit_events",
        lambda limit, action=None, resource_id=None: list(captured),
    )
    monkeypatch.setattr(
        "chaoshire.repository_postgres.all_audit_events_ordered",
        lambda: list(captured),
    )

    event = audit_log.record_event(
        action="pg.test", actor_type="operator", actor_id="op-1", inputs={"k": "v"}
    )
    assert event["seq"] == 1
    assert len(audit_log.list_events(10, action="pg.test")) == 1
    assert audit_log.verify_chain()["valid"] is True
