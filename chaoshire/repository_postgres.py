"""Optional PostgreSQL repository adapter for durable cloud history.

Activated by setting ``CHAOSHIRE_DB_BACKEND=postgres`` together with
``CHAOSHIRE_DATABASE_URL`` (a psycopg-style connection string). When these
are absent, the default SQLite repository in :mod:`chaoshire.repository` is
used — SQLite stays the zero-config default for local runs, tests, and the
free-tier Render deployment.

The adapter implements the same interface as :mod:`chaoshire.repository`
(``initialise_database``, ``save_audit``, ``list_audits``, ``get_audit``),
so the route layer is backend-agnostic. ``psycopg2`` is imported lazily so
the dependency is only required on deployments that opt in.

Schema compatibility
--------------------
The PostgreSQL table mirrors the SQLite schema exactly: same columns, same
types (text for timestamps, JSON stored as ``TEXT``), same index. Aggregate
evidence produced by either backend is byte-identical.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)
_STATE_LOCK = threading.Lock()
_INITIALISED_URLS: set[str] = set()
_POOLS: dict[tuple[str, int], Any] = {}


def database_url() -> str | None:
    """Return the configured connection string, or ``None`` when unset."""
    raw = (os.getenv("CHAOSHIRE_DATABASE_URL") or "").strip()
    return raw or None


def postgres_enabled() -> bool:
    """Whether the operator opted into the PostgreSQL adapter."""
    return (os.getenv("CHAOSHIRE_DB_BACKEND") or "").strip().lower() == "postgres"


def pool_max_connections() -> int:
    """Optional bounded connection pool size (``CHAOSHIRE_PG_POOL_MAX``, default 0 = off)."""
    raw = (os.getenv("CHAOSHIRE_PG_POOL_MAX") or "").strip()
    if not raw:
        return 0
    try:
        return max(0, min(100, int(raw)))
    except ValueError:
        return 0


def close_pools() -> None:
    """Close any active PostgreSQL pools and clear the schema-initialisation cache."""
    with _STATE_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
        _INITIALISED_URLS.clear()
    for pool in pools:
        try:
            pool.closeall()
        except Exception:
            logger.warning("closing PostgreSQL connection pool failed", exc_info=False)


def _require_psycopg2():
    """Lazy import so SQLite-only deployments never need psycopg2."""
    try:
        import psycopg2  # type: ignore[import-untyped]
        import psycopg2.extras  # type: ignore[import-untyped]

        return psycopg2, psycopg2.extras
    except ImportError as error:  # pragma: no cover - exercised only with postgres backend
        raise RuntimeError(
            "CHAOSHIRE_DB_BACKEND=postgres requires psycopg2; install chaoshire[postgres] or requirements-postgres.txt."
        ) from error


def _get_pool(url: str, max_conn: int) -> Any:
    key = (url, max_conn)
    with _STATE_LOCK:
        pool = _POOLS.get(key)
        if pool is None:
            import psycopg2.pool  # type: ignore[import-untyped]

            pool = psycopg2.pool.ThreadedConnectionPool(1, max_conn, dsn=url, connect_timeout=5)
            _POOLS[key] = pool
        return pool


@contextmanager
def connect() -> Iterator[Any]:
    """Yield a psycopg2 connection with autocommit off; roll back on error.

    When ``CHAOSHIRE_PG_POOL_MAX`` is set to a positive integer, connections are
    borrowed from a bounded ``ThreadedConnectionPool``; otherwise each call
    opens and closes a direct connection.
    """
    psycopg2, _ = _require_psycopg2()
    url = database_url()
    if not url:
        raise RuntimeError(
            "CHAOSHIRE_DB_BACKEND=postgres requires CHAOSHIRE_DATABASE_URL to be set."
        )
    max_conn = pool_max_connections()
    if max_conn > 0:
        pool = _get_pool(url, max_conn)
        connection = pool.getconn()
        broken = False
        try:
            yield connection
            connection.commit()
        except Exception:
            broken = True
            try:
                connection.rollback()
            except Exception:
                pass
            raise
        finally:
            pool.putconn(connection, close=broken)
        return
    connection = psycopg2.connect(url, connect_timeout=5)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _ensure_initialised() -> None:
    """Initialise the PostgreSQL schema once per configured connection URL."""
    url = database_url()
    if url:
        with _STATE_LOCK:
            if url in _INITIALISED_URLS:
                return
    initialise_database()


def initialise_database() -> None:
    """Create the audit_runs table if it does not exist."""
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_runs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    accepted_count INTEGER NOT NULL,
                    certificate_score INTEGER NOT NULL,
                    certificate_grade TEXT NOT NULL,
                    protected_attributes TEXT NOT NULL,
                    configuration_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    access_token_hash TEXT
                )
                """
            )
            cursor.execute("ALTER TABLE audit_runs ADD COLUMN IF NOT EXISTS access_token_hash TEXT")
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_runs_created_at "
                "ON audit_runs(created_at DESC)"
            )
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    seq SERIAL PRIMARY KEY,
                    event_id TEXT UNIQUE NOT NULL,
                    timestamp TEXT NOT NULL,
                    request_id TEXT,
                    actor_type TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource_id TEXT,
                    input_hash TEXT NOT NULL,
                    output_hash TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL
                )
                """
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_events_action ON audit_events(action)"
            )
    url = database_url()
    if url:
        with _STATE_LOCK:
            _INITIALISED_URLS.add(url)


def save_audit(
    result: dict[str, Any],
    name: str,
    configuration: dict[str, Any],
    source: str = "uploaded_csv",
    access_token_hash: str | None = None,
) -> str:
    """Persist aggregate results and return a stable public audit ID."""
    _ensure_initialised()
    audit_id = f"AUD-{uuid4().hex[:12].upper()}"
    created_at = datetime.now(UTC).isoformat()
    result["audit_id"] = audit_id
    result["audit_name"] = name
    result["created_at"] = created_at
    result["source"] = source
    stats = result["stats"]
    certificate = result["certificate"]
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO audit_runs (
                    id, name, created_at, source, row_count, accepted_count,
                    certificate_score, certificate_grade, protected_attributes,
                    configuration_json, result_json, access_token_hash
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    audit_id,
                    name,
                    created_at,
                    source,
                    stats["candidates"],
                    stats["accepted"],
                    certificate["total"],
                    certificate["grade"],
                    json.dumps(configuration["protected_attributes"]),
                    json.dumps(configuration, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False),
                    access_token_hash,
                ),
            )
    return audit_id


def list_audits(limit: int = 50) -> list[dict[str, Any]]:
    _ensure_initialised()
    safe_limit = max(1, min(limit, 100))
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, name, created_at, source, row_count, accepted_count,
                       certificate_score, certificate_grade, protected_attributes
                FROM audit_runs
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (safe_limit,),
            )
            rows = cursor.fetchall()
    return [
        {
            "audit_id": row[0],
            "name": row[1],
            "created_at": row[2],
            "source": row[3],
            "candidates": row[4],
            "accepted": row[5],
            "certificate": {"total": row[6], "grade": row[7]},
            "protected_attributes": json.loads(row[8]),
            "access_required": True,
        }
        for row in rows
    ]


def get_audit(audit_id: str) -> dict[str, Any] | None:
    _ensure_initialised()
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT result_json FROM audit_runs WHERE id = %s", (audit_id,))
            row = cursor.fetchone()
    return json.loads(row[0]) if row else None


def delete_audit(audit_id: str) -> bool:
    """Delete one persisted aggregate audit record. Returns True if a row was removed."""
    _ensure_initialised()
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM audit_runs WHERE id = %s", (audit_id,))
            return bool(cursor.rowcount and cursor.rowcount > 0)


def update_audit_access_digest(audit_id: str, access_token_hash: str | None) -> bool:
    """Replace or clear the stored token digest for an audit. Returns True if updated."""
    _ensure_initialised()
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE audit_runs SET access_token_hash = %s WHERE id = %s",
                (access_token_hash, audit_id),
            )
            return bool(cursor.rowcount and cursor.rowcount > 0)


def audit_access_digest(audit_id: str) -> str | None:
    """Stored token digest for one audit, or ``None`` when unset/missing."""
    _ensure_initialised()
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT access_token_hash FROM audit_runs WHERE id = %s", (audit_id,))
            row = cursor.fetchone()
    return str(row[0]) if row and row[0] else None


def _pg_row_to_event(row: Any) -> dict[str, Any]:
    return {
        "seq": int(row[0]),
        "event_id": str(row[1]),
        "timestamp": str(row[2]),
        "request_id": str(row[3]) if row[3] is not None else None,
        "actor_type": str(row[4]),
        "actor_id": str(row[5]),
        "action": str(row[6]),
        "resource_id": str(row[7]) if row[7] is not None else None,
        "input_hash": str(row[8]),
        "output_hash": str(row[9]),
        "details": json.loads(row[10]),
        "prev_hash": str(row[11]),
        "entry_hash": str(row[12]),
    }


def append_audit_event(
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
    hash_fn: Any,
    genesis_hash: str,
) -> dict[str, Any]:
    """Append one hash-chained event inside a PostgreSQL transaction."""
    _ensure_initialised()
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("LOCK TABLE audit_events IN EXCLUSIVE MODE")
            cursor.execute("SELECT entry_hash FROM audit_events ORDER BY seq DESC LIMIT 1")
            head = cursor.fetchone()
            prev_hash = str(head[0]) if head else genesis_hash
            entry_hash = hash_fn(
                event_id=event_id,
                timestamp=timestamp,
                request_id=request_id,
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                resource_id=resource_id,
                input_hash=input_hash,
                output_hash=output_hash,
                details=details,
                prev_hash=prev_hash,
            )
            cursor.execute(
                """
                INSERT INTO audit_events (
                    event_id, timestamp, request_id, actor_type, actor_id,
                    action, resource_id, input_hash, output_hash,
                    details_json, prev_hash, entry_hash
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING seq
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
                    json.dumps(details, sort_keys=True, ensure_ascii=False),
                    prev_hash,
                    entry_hash,
                ),
            )
            seq = int(cursor.fetchone()[0])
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
        "details": details,
        "prev_hash": prev_hash,
        "entry_hash": entry_hash,
    }


def list_audit_events(
    limit: int = 50,
    *,
    action: str | None = None,
    resource_id: str | None = None,
) -> list[dict[str, Any]]:
    _ensure_initialised()
    clauses: list[str] = []
    params: list[Any] = []
    if action:
        clauses.append("action = %s")
        params.append(action)
    if resource_id:
        clauses.append("resource_id = %s")
        params.append(resource_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT seq, event_id, timestamp, request_id, actor_type, actor_id,
                       action, resource_id, input_hash, output_hash,
                       details_json, prev_hash, entry_hash
                FROM audit_events
                {where}
                ORDER BY seq DESC
                LIMIT %s
                """,
                params,
            )
            rows = cursor.fetchall()
    return [_pg_row_to_event(row) for row in rows]


def all_audit_events_ordered() -> list[dict[str, Any]]:
    _ensure_initialised()
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT seq, event_id, timestamp, request_id, actor_type, actor_id,
                       action, resource_id, input_hash, output_hash,
                       details_json, prev_hash, entry_hash
                FROM audit_events
                ORDER BY seq ASC
                """
            )
            rows = cursor.fetchall()
    return [_pg_row_to_event(row) for row in rows]
