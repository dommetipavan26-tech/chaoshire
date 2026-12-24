"""Append-only, SHA-256 hash-chained operational and AI-agent audit ledger.

Every governance event (published audit, token rotation, audit deletion,
fairness gate evaluation, fairness review, and AI-agent tool invocation) is
persisted in ``audit_events`` with a cryptographic link to the prior entry:

* ``input_hash`` and ``output_hash`` store canonical SHA-256 digests so raw
  candidate rows, CSV buffers, and secret tokens never enter the ledger.
* ``prev_hash`` links each row to the immediately preceding ``entry_hash``
  (starting from :data:`GENESIS_HASH`).
* ``entry_hash`` commits to every immutable column of the row so editing,
  inserting, reordering, or deleting a past entry breaks verification.

The ledger automatically uses the active repository backend (SQLite by default,
or PostgreSQL when ``CHAOSHIRE_DB_BACKEND=postgres``).
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime
from secrets import compare_digest
from typing import Any
from uuid import uuid4

from .repository import _ensure_initialised, _postgres_active, connect

#: Sentinel hash linked by the very first event in an empty ledger.
GENESIS_HASH = "sha256:" + "0" * 64

_LEDGER_LOCK = threading.Lock()


def canonical_digest(value: Any) -> str:
    """Return a deterministic SHA-256 digest for any JSON-serialisable payload."""
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _compute_entry_hash(
    *,
    event_id: str,
    timestamp: str,
    request_id: str | None,
    actor_type: str,
    actor_id: str,
    action: str,
    resource_id: str | None,
    input_hash: str,
    output_hash: str,
    details: dict[str, Any],
    prev_hash: str,
) -> str:
    return canonical_digest(
        {
            "event_id": event_id,
            "timestamp": timestamp,
            "request_id": request_id,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "resource_id": resource_id,
            "input_hash": input_hash,
            "output_hash": output_hash,
            "details": details,
            "prev_hash": prev_hash,
        }
    )


def record_event(
    *,
    action: str,
    actor_type: str,
    actor_id: str,
    resource_id: str | None = None,
    request_id: str | None = None,
    inputs: Any = None,
    outputs: Any = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append one hash-chained audit event and return the persisted record."""
    safe_details = dict(details or {})
    event_id = f"EVT-{uuid4().hex[:12].upper()}"
    timestamp = datetime.now(UTC).isoformat()
    input_hash = canonical_digest(inputs)
    output_hash = canonical_digest(outputs)

    with _LEDGER_LOCK:
        if _postgres_active():
            from .repository_postgres import append_audit_event

            return append_audit_event(
                event_id=event_id,
                timestamp=timestamp,
                request_id=request_id,
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                resource_id=resource_id,
                input_hash=input_hash,
                output_hash=output_hash,
                details=safe_details,
                hash_fn=_compute_entry_hash,
                genesis_hash=GENESIS_HASH,
            )

        _ensure_initialised()
        with connect() as connection:
            head = connection.execute(
                "SELECT entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(head["entry_hash"]) if head else GENESIS_HASH
            entry_hash = _compute_entry_hash(
                event_id=event_id,
                timestamp=timestamp,
                request_id=request_id,
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                resource_id=resource_id,
                input_hash=input_hash,
                output_hash=output_hash,
                details=safe_details,
                prev_hash=prev_hash,
            )
            cursor = connection.execute(
                """
                INSERT INTO audit_events (
                    event_id, timestamp, request_id, actor_type, actor_id,
                    action, resource_id, input_hash, output_hash,
                    details_json, prev_hash, entry_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    timestamp,
                    request_id,
                    actor_type,
                    actor_id,
                    action,
                    resource_id,
                    input_hash,
                    output_hash,
                    json.dumps(safe_details, sort_keys=True, ensure_ascii=False),
                    prev_hash,
                    entry_hash,
                ),
            )
            seq = int(cursor.lastrowid or 0)
        return {
            "seq": seq,
            "event_id": event_id,
            "timestamp": timestamp,
            "request_id": request_id,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "resource_id": resource_id,
            "input_hash": input_hash,
            "output_hash": output_hash,
            "details": safe_details,
            "prev_hash": prev_hash,
            "entry_hash": entry_hash,
        }


def _row_to_event(row: Any) -> dict[str, Any]:
    return {
        "seq": int(row["seq"]),
        "event_id": str(row["event_id"]),
        "timestamp": str(row["timestamp"]),
        "request_id": str(row["request_id"]) if row["request_id"] is not None else None,
        "actor_type": str(row["actor_type"]),
        "actor_id": str(row["actor_id"]),
        "action": str(row["action"]),
        "resource_id": str(row["resource_id"]) if row["resource_id"] is not None else None,
        "input_hash": str(row["input_hash"]),
        "output_hash": str(row["output_hash"]),
        "details": json.loads(row["details_json"]),
        "prev_hash": str(row["prev_hash"]),
        "entry_hash": str(row["entry_hash"]),
    }


def list_events(
    limit: int = 50,
    *,
    action: str | None = None,
    resource_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return newest-first audit ledger entries, optionally filtered."""
    safe_limit = max(1, min(limit, 200))
    if _postgres_active():
        from .repository_postgres import list_audit_events

        return list_audit_events(safe_limit, action=action, resource_id=resource_id)

    _ensure_initialised()
    clauses: list[str] = []
    params: list[Any] = []
    if action:
        clauses.append("action = ?")
        params.append(action)
    if resource_id:
        clauses.append("resource_id = ?")
        params.append(resource_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(safe_limit)
    with connect() as connection:
        rows = connection.execute(
            f"""
            SELECT seq, event_id, timestamp, request_id, actor_type, actor_id,
                   action, resource_id, input_hash, output_hash,
                   details_json, prev_hash, entry_hash
            FROM audit_events
            {where}
            ORDER BY seq DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    return [_row_to_event(row) for row in rows]


def _all_events_ordered() -> list[dict[str, Any]]:
    if _postgres_active():
        from .repository_postgres import all_audit_events_ordered

        return all_audit_events_ordered()
    _ensure_initialised()
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT seq, event_id, timestamp, request_id, actor_type, actor_id,
                   action, resource_id, input_hash, output_hash,
                   details_json, prev_hash, entry_hash
            FROM audit_events
            ORDER BY seq ASC
            """
        ).fetchall()
    return [_row_to_event(row) for row in rows]


def verify_chain() -> dict[str, Any]:
    """Walk the entire audit ledger and verify every SHA-256 chain link."""
    events = _all_events_ordered()
    expected_prev = GENESIS_HASH
    for event in events:
        if not compare_digest(event["prev_hash"], expected_prev):
            return {
                "valid": False,
                "checked_events": len(events),
                "head_hash": events[-1]["entry_hash"] if events else GENESIS_HASH,
                "broken_at_seq": event["seq"],
                "reason": (
                    f"Chain link mismatch at seq {event['seq']}: prev_hash does not match "
                    "the preceding entry_hash."
                ),
            }
        recomputed = _compute_entry_hash(
            event_id=event["event_id"],
            timestamp=event["timestamp"],
            request_id=event["request_id"],
            actor_type=event["actor_type"],
            actor_id=event["actor_id"],
            action=event["action"],
            resource_id=event["resource_id"],
            input_hash=event["input_hash"],
            output_hash=event["output_hash"],
            details=event["details"],
            prev_hash=event["prev_hash"],
        )
        if not compare_digest(event["entry_hash"], recomputed):
            return {
                "valid": False,
                "checked_events": len(events),
                "head_hash": events[-1]["entry_hash"] if events else GENESIS_HASH,
                "broken_at_seq": event["seq"],
                "reason": f"Entry digest mismatch at seq {event['seq']}: record contents were altered.",
            }
        expected_prev = event["entry_hash"]
    return {
        "valid": True,
        "checked_events": len(events),
        "head_hash": expected_prev,
        "broken_at_seq": None,
        "reason": (
            f"All {len(events)} audit ledger event(s) verified against the SHA-256 hash chain."
            if events
            else "Audit ledger is empty; genesis hash intact."
        ),
    }
