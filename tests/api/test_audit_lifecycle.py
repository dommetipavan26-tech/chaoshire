"""Audit lifecycle controls (deletion, token rotation) and repository optimizations."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from conftest import operator_client
from fastapi.testclient import TestClient

import backend
import chaoshire.repository as repo
import chaoshire.repository_postgres as pg
from chaoshire.state import UPLOADED

client = operator_client()
CSV = "person,group,outcome\nP-1,A,advance\nP-2,A,reject\nP-3,B,advance\nP-4,B,reject\n"


def _publish(name: str = "Lifecycle review") -> dict:
    response = client.post(
        "/api/upload",
        json={
            "audit_name": name,
            "csv": CSV,
            "decision_column": "outcome",
            "favorable_values": ["advance"],
            "protected_attributes": ["group"],
            "candidate_id_column": "person",
            "minimum_group_size": 2,
        },
    )
    assert response.status_code == 200
    return response.json()


def test_delete_audit_requires_operator_key_and_clears_active_slot():
    body = _publish("Delete me")
    audit_id = body["audit_id"]
    token = body["audit_access_token"]
    public = TestClient(backend.app)

    # Anonymous callers and per-audit token holders cannot delete.
    assert public.delete(f"/api/audits/{audit_id}").status_code == 401
    assert (
        public.delete(
            f"/api/audits/{audit_id}", headers={"X-Audit-Access-Token": token}
        ).status_code
        == 401
    )

    # Operator deletes the audit and clears the shared uploaded slot.
    deleted = client.delete(f"/api/audits/{audit_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "audit_id": audit_id}
    assert UPLOADED["audit"] is None
    assert client.get(f"/api/audits/{audit_id}").status_code == 404
    assert client.delete(f"/api/audits/{audit_id}").status_code == 404


def test_rotate_audit_token_invalidates_previous_token_and_stores_digest_only(
    monkeypatch, tmp_path
):
    database = tmp_path / "rotate.db"
    monkeypatch.setenv("CHAOSHIRE_DB_PATH", str(database))
    body = _publish("Rotate me")
    audit_id = body["audit_id"]
    old_token = body["audit_access_token"]
    public = TestClient(backend.app)

    assert public.post(f"/api/audits/{audit_id}/token").status_code == 401
    assert (
        public.post(
            f"/api/audits/{audit_id}/token", headers={"X-Audit-Access-Token": old_token}
        ).status_code
        == 401
    )

    rotated = client.post(f"/api/audits/{audit_id}/token")
    assert rotated.status_code == 200
    new_token = rotated.json()["audit_access_token"]
    assert new_token and new_token != old_token

    # Old token is immediately rejected; new token opens the audit.
    assert (
        public.get(
            f"/api/audits/{audit_id}", headers={"X-Audit-Access-Token": old_token}
        ).status_code
        == 401
    )
    assert (
        public.get(
            f"/api/audits/{audit_id}", headers={"X-Audit-Access-Token": new_token}
        ).status_code
        == 200
    )

    # Neither token is stored in plaintext.
    raw = Path(database).read_bytes()
    assert old_token.encode() not in raw
    assert new_token.encode() not in raw
    assert client.post("/api/audits/AUD-DOES-NOT-EXIST/token").status_code == 404


def test_sqlite_schema_initialisation_is_memoised_per_file_and_recovers_if_deleted(
    monkeypatch, tmp_path
):
    database = tmp_path / "memo.db"
    monkeypatch.setenv("CHAOSHIRE_DB_PATH", str(database))
    repo.reset_initialised_cache()

    calls = 0
    real_init = repo.initialise_database

    def counted_init() -> None:
        nonlocal calls
        calls += 1
        real_init()

    monkeypatch.setattr(repo, "initialise_database", counted_init)

    audit_id = repo.save_audit(
        {"stats": {"candidates": 4, "accepted": 2}, "certificate": {"total": 80, "grade": "B"}},
        "Memo check",
        {"protected_attributes": ["group"]},
    )
    assert repo.list_audits()
    assert repo.get_audit(audit_id) is not None
    assert repo.audit_access_digest(audit_id) is None
    assert calls == 1

    # Replacing/removing the DB file triggers re-initialisation cleanly.
    database.unlink()
    assert repo.list_audits() == []
    assert calls == 2


def test_postgres_dispatch_for_delete_and_digest_update(monkeypatch):
    monkeypatch.setenv("CHAOSHIRE_DB_BACKEND", "postgres")
    monkeypatch.setattr("chaoshire.repository_postgres.delete_audit", lambda aid: aid == "AUD-1")
    monkeypatch.setattr(
        "chaoshire.repository_postgres.update_audit_access_digest",
        lambda aid, digest: aid == "AUD-1" and digest == "abc",
    )
    assert repo.delete_audit("AUD-1") is True
    assert repo.delete_audit("AUD-MISSING") is False
    assert repo.update_audit_access_digest("AUD-1", "abc") is True
    assert repo.update_audit_access_digest("AUD-MISSING", "abc") is False


def test_postgres_pool_config_and_pooled_connect(monkeypatch):
    monkeypatch.delenv("CHAOSHIRE_PG_POOL_MAX", raising=False)
    assert pg.pool_max_connections() == 0
    monkeypatch.setenv("CHAOSHIRE_PG_POOL_MAX", "invalid")
    assert pg.pool_max_connections() == 0
    monkeypatch.setenv("CHAOSHIRE_PG_POOL_MAX", "250")
    assert pg.pool_max_connections() == 100
    monkeypatch.setenv("CHAOSHIRE_PG_POOL_MAX", "8")
    assert pg.pool_max_connections() == 8

    monkeypatch.setenv("CHAOSHIRE_DATABASE_URL", "postgresql://user:pass@localhost/chaoshire")
    fake_conn = MagicMock()
    fake_pool = MagicMock()
    fake_pool.getconn.return_value = fake_conn

    fake_pool_module = MagicMock()
    fake_pool_module.ThreadedConnectionPool.return_value = fake_pool
    fake_psycopg2 = MagicMock()
    fake_psycopg2.extras = MagicMock()
    fake_psycopg2.pool = fake_pool_module

    monkeypatch.setitem(sys.modules, "psycopg2", fake_psycopg2)
    monkeypatch.setitem(sys.modules, "psycopg2.extras", fake_psycopg2.extras)
    monkeypatch.setitem(sys.modules, "psycopg2.pool", fake_pool_module)
    pg.close_pools()

    with pg.connect() as conn:
        assert conn is fake_conn
    fake_conn.commit.assert_called_once()
    fake_pool.putconn.assert_called_once_with(fake_conn, close=False)

    fake_conn.reset_mock()
    fake_pool.reset_mock()
    with pytest.raises(RuntimeError, match="boom"):
        with pg.connect():
            raise RuntimeError("boom")
    fake_conn.rollback.assert_called_once()
    fake_pool.putconn.assert_called_once_with(fake_conn, close=True)

    pg.close_pools()
    fake_pool.closeall.assert_called_once()
