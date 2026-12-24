"""Service-backed schema, transactional, dispatcher, and HTTP readiness verification."""

import copy
import os

import pytest
from fastapi.testclient import TestClient

from chaoshire import repository as repo
from chaoshire import repository_postgres as pg
from chaoshire.app import app

pytestmark = pytest.mark.postgres

try:
    import psycopg2
except ImportError:
    psycopg2 = None  # Fixture fails/skips explicitly before any test accesses it.


def sample_result():
    return {
        "stats": {"candidates": 80, "accepted": 40},
        "certificate": {"total": 80, "grade": "B"},
        "attributes": [{"attribute": "gender", "groups": [{"group": "Équipe"}]}],
    }


CONFIG = {"protected_attributes": ["gender"], "minimum_group_size": 30}


def operator_client():
    client = TestClient(app)
    client.headers["X-API-Key"] = os.environ["CHAOSHIRE_API_KEY"]
    return client


def test_schema_and_index_are_idempotent_and_isolated(postgres_schema):
    schema, url = postgres_schema
    repo.initialise_database()
    repo.initialise_database()
    with psycopg2.connect(url) as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='audit_runs'",
            (schema,),
        )
        columns = {row[0] for row in cursor.fetchall()}
        assert columns == {
            "id",
            "name",
            "created_at",
            "source",
            "row_count",
            "accepted_count",
            "certificate_score",
            "certificate_grade",
            "protected_attributes",
            "configuration_json",
            "result_json",
            # Per-audit access token digest (chaoshire.audit_access); the
            # token itself is never stored.
            "access_token_hash",
        }
        cursor.execute("SELECT indexname FROM pg_indexes WHERE schemaname=%s", (schema,))
        assert "idx_audit_runs_created_at" in {row[0] for row in cursor.fetchall()}


def test_aggregate_unicode_round_trip_uses_actual_driver_and_dispatcher(postgres_schema):
    result = sample_result()
    identifier = repo.save_audit(result, "Audit Équipe", CONFIG)
    stored = repo.get_audit(identifier)
    assert stored == result
    assert stored["audit_name"] == "Audit Équipe"
    listing = repo.list_audits()
    assert listing[0]["audit_id"] == identifier
    assert listing[0]["protected_attributes"] == ["gender"]
    assert "candidate_id" not in listing[0]
    assert repo.get_audit("not-found") is None


def test_listing_limits_order_and_parameterized_identifier(postgres_schema):
    ids = [pg.save_audit(sample_result(), f"Synthetic {i}", CONFIG) for i in range(3)]
    assert [row["audit_id"] for row in pg.list_audits(3)] == ids[::-1]
    assert len(pg.list_audits(0)) == 1
    assert len(pg.list_audits(1000)) == 3
    assert pg.get_audit("'; DROP TABLE audit_runs; --") is None
    assert len(pg.list_audits()) == 3


def test_connection_commits_closes_and_changes_are_visible_to_a_new_connection(postgres_schema):
    repo.initialise_database()
    with pg.connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE commit_probe (value INTEGER)")
            cursor.execute("INSERT INTO commit_probe VALUES (%s)", (7,))
    assert connection.closed
    with pg.connect() as another, another.cursor() as cursor:
        cursor.execute("SELECT value FROM commit_probe")
        assert cursor.fetchone() == (7,)


def test_connection_rolls_back_and_closes_on_application_exception(postgres_schema):
    with pg.connect() as connection, connection.cursor() as cursor:
        cursor.execute("CREATE TABLE rollback_probe (value INTEGER)")
    with pytest.raises(RuntimeError):
        with pg.connect() as failed, failed.cursor() as cursor:
            cursor.execute("INSERT INTO rollback_probe VALUES (%s)", (9,))
            raise RuntimeError("synthetic rollback")
    assert failed.closed
    with pg.connect() as another, another.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM rollback_probe")
        assert cursor.fetchone() == (0,)


def test_constraint_failure_leaves_repository_usable(postgres_schema):
    malformed = copy.deepcopy(sample_result())
    malformed["stats"]["candidates"] = None
    with pytest.raises(psycopg2.IntegrityError):
        pg.save_audit(malformed, "Synthetic invalid", CONFIG)
    identifier = pg.save_audit(sample_result(), "Synthetic valid", CONFIG)
    assert pg.get_audit(identifier)["stats"]["candidates"] == 80
    assert len(pg.list_audits()) == 1


def test_new_connection_sees_published_history_and_api_readiness(postgres_schema):
    identifier = repo.save_audit(sample_result(), "Service-backed synthetic", CONFIG)
    with TestClient(app) as client:
        assert client.get("/api/ready").status_code == 200
        assert client.get("/api/meta").json()["build"]["repository_backend"] == "postgres"
        # Audit detail is access-controlled: anonymous reads are refused and
        # the operator (this record has no token) reads it.
        assert client.get(f"/api/audits/{identifier}").status_code == 401
        assert client.get("/api/audits").json()["audits"][0]["audit_id"] == identifier
    assert operator_client().get(f"/api/audits/{identifier}").json()["audit_id"] == identifier
    assert repo.get_audit(identifier) is not None


def test_authenticated_upload_publishes_only_aggregates_to_postgres(postgres_schema):
    text = "candidate_id,gender,decision,qualified\n" + "\n".join(
        f"FAKE-{i},{'F' if i < 40 else 'M'},{i % 2},true" for i in range(80)
    )
    response = operator_client().post(
        "/api/upload",
        json={
            "csv": text,
            "audit_name": "Synthetic PG integration",
            "protected_attributes": ["gender"],
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["published"] is True
    stored = repo.get_audit(payload["audit_id"])
    assert stored["stats"]["candidates"] == 80
    assert "FAKE-" not in str(stored)


def test_anonymous_upload_never_creates_database_history(postgres_schema):
    text = "gender,decision\nF,1\nM,0\n"
    response = TestClient(app).post(
        "/api/upload",
        json={
            "csv": text,
            "audit_name": "Synthetic unpublished",
            "protected_attributes": ["gender"],
        },
    )
    assert response.status_code == 200
    assert response.json()["published"] is False
    assert repo.list_audits() == []


def test_delete_and_token_rotation_persist_in_postgres(postgres_schema):
    text = "candidate_id,gender,decision,qualified\n" + "\n".join(
        f"FAKE-{i},{'F' if i < 40 else 'M'},{i % 2},true" for i in range(80)
    )
    uploaded = operator_client().post(
        "/api/upload",
        json={
            "csv": text,
            "audit_name": "PG lifecycle",
            "protected_attributes": ["gender"],
        },
    )
    assert uploaded.status_code == 200
    audit_id = uploaded.json()["audit_id"]
    old_token = uploaded.json()["audit_access_token"]

    rotated = operator_client().post(f"/api/audits/{audit_id}/token")
    assert rotated.status_code == 200
    new_token = rotated.json()["audit_access_token"]
    assert new_token != old_token

    public = TestClient(app)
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
    assert pg.update_audit_access_digest("AUD-MISSING", "deadbeef") is False

    deleted = operator_client().delete(f"/api/audits/{audit_id}")
    assert deleted.status_code == 200
    assert pg.get_audit(audit_id) is None
    assert pg.delete_audit(audit_id) is False


def test_pooled_postgres_connections_commit_rollback_and_close(postgres_schema, monkeypatch):
    monkeypatch.delenv("CHAOSHIRE_PG_POOL_MAX", raising=False)
    assert pg.pool_max_connections() == 0
    monkeypatch.setenv("CHAOSHIRE_PG_POOL_MAX", "not-a-number")
    assert pg.pool_max_connections() == 0
    monkeypatch.setenv("CHAOSHIRE_PG_POOL_MAX", "4")
    assert pg.pool_max_connections() == 4
    pg.close_pools()
    try:
        identifier = pg.save_audit(sample_result(), "Pooled audit", CONFIG)
        assert pg.get_audit(identifier) is not None
        assert pg.audit_access_digest(identifier) is None
        with pytest.raises(RuntimeError, match="pooled rollback"):
            with pg.connect() as conn, conn.cursor() as cursor:
                cursor.execute("DELETE FROM audit_runs WHERE id = %s", (identifier,))
                raise RuntimeError("pooled rollback")
        assert pg.get_audit(identifier) is not None
    finally:
        pg.close_pools()
        monkeypatch.delenv("CHAOSHIRE_PG_POOL_MAX", raising=False)


def test_audit_log_hash_chain_and_filters_in_postgres(postgres_schema):
    from chaoshire import audit_log

    first = audit_log.record_event(
        action="audit.published",
        actor_type="operator",
        actor_id="op",
        resource_id="AUD-1",
        inputs={"rows": 10},
        outputs={"grade": "B"},
        details={"note": "first"},
    )
    second = audit_log.record_event(
        action="agent.reviewed",
        actor_type="agent",
        actor_id="deterministic_rules",
        resource_id="REV-1",
        inputs={"model": "legacy"},
        outputs={"disposition": "BLOCK_AND_REVIEW"},
    )
    assert first["prev_hash"] == audit_log.GENESIS_HASH
    assert second["prev_hash"] == first["entry_hash"]

    assert len(audit_log.list_events(10)) == 2
    assert len(audit_log.list_events(10, action="audit.published", resource_id="AUD-1")) == 1
    assert audit_log.verify_chain()["valid"] is True

    with pg.connect() as conn, conn.cursor() as cursor:
        cursor.execute(
            "UPDATE audit_events SET action = 'tampered' WHERE seq = %s", (first["seq"],)
        )
    tampered = audit_log.verify_chain()
    assert tampered["valid"] is False
    assert tampered["broken_at_seq"] == first["seq"]
