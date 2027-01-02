"""Exercise initialization and recovery of the current catalog."""

from dataclasses import replace

import duckdb
import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.app import main
from duckdb_mcp.catalog import module_rows, proposals
from duckdb_mcp.connections.database import scripts as database_scripts
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.nacos import proposals as nacos_proposals
from duckdb_mcp.connections.nacos import settings as nacos_settings
from mcp_test_support import create_database_connection, nacos_review_baseline, save_nacos_connection


def _query(sql: str, params: list | None = None):
    return catalog.execute(sql, params).fetchall()


def _table_names() -> set[str]:
    return {row[0] for row in _query(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = 'duckdb_mcp'"
    )}


def test_transaction_commits_and_rolls_back_together(tmp_path):
    """Two statements commit together, and a raised exception rolls both back."""
    catalog.init(str(tmp_path / "tx.duckdb"))

    def setup(db):
        db.execute("CREATE TABLE duckdb_mcp.tx_probe (id INTEGER)")

    catalog.transaction(setup)

    def insert_both(db):
        db.execute("INSERT INTO duckdb_mcp.tx_probe VALUES (1)")
        db.execute("INSERT INTO duckdb_mcp.tx_probe VALUES (2)")

    catalog.transaction(insert_both)
    assert _query("SELECT id FROM duckdb_mcp.tx_probe ORDER BY id") == [(1,), (2,)]

    def insert_and_fail(db):
        db.execute("INSERT INTO duckdb_mcp.tx_probe VALUES (3)")
        db.execute("INSERT INTO duckdb_mcp.tx_probe VALUES (4)")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        catalog.transaction(insert_and_fail)
    assert _query("SELECT id FROM duckdb_mcp.tx_probe ORDER BY id") == [(1,), (2,)]


def test_connection_store_rolls_back_failed_extensions_and_rejects_stale_updates(tmp_path):
    catalog.init(str(tmp_path / "connection.duckdb"))
    module_rows.initialize_open_catalog()
    store = database_settings.connection_store
    saved = create_database_connection(
        "original", "db.example.test", 3306, "PASSWORD", ["orders"], default_schema="orders",
    )
    connection_id = saved["id"]

    def fail_after_write(db, connection_id, fields, previous):
        store.write_settings(db, connection_id, fields, previous)
        raise RuntimeError("extension write failed")

    failing_store = replace(store, write_settings=fail_after_write)
    with pytest.raises(RuntimeError, match="extension write failed"):
        failing_store.update(connection_id, {"name": "lost", "host": "other.test"}, expected=saved)
    assert store.get(connection_id) == saved

    updated = store.update(connection_id, {"name": "updated"}, expected=saved)
    with pytest.raises(catalog.CatalogError, match="The connection changed") as conflict:
        store.update(connection_id, {"host": "stale.test"}, expected=saved)
    assert conflict.value.status_code == 409
    assert store.get(connection_id) == updated


def test_proposal_store_rolls_back_metadata_and_payload_together(tmp_path):
    catalog.init(str(tmp_path / "proposal.duckdb"))
    module_rows.initialize_open_catalog()
    store = database_scripts.proposal_store
    payload = {"sql": "UPDATE t SET x = 1", "connection_ids": []}

    def fail_after_create(db, proposal_id, fields):
        store.write_payload(db, proposal_id, fields)
        raise RuntimeError("payload write failed")

    failing_store = replace(store, write_payload=fail_after_create)
    with pytest.raises(RuntimeError, match="payload write failed"):
        catalog.transaction(lambda db: failing_store.create(db, "rollback", "", False, 900, payload))
    assert store.get("rollback") is None
    assert _query("SELECT proposal_id FROM duckdb_mcp.database_scripts") == []

    catalog.transaction(lambda db: store.create(db, "rollback", "", False, 900, payload))
    store.decide("rollback", "RUNNING")

    def fail_after_finish(db, proposal_id, state):
        store.finish_payload(db, proposal_id, state)
        raise RuntimeError("payload outcome failed")

    failing_store = replace(store, finish_payload=fail_after_finish)
    with pytest.raises(RuntimeError, match="payload outcome failed"):
        failing_store.complete("rollback", "SUCCEEDED")
    claimed = store.get("rollback")
    assert claimed["status"] == "RUNNING"
    assert claimed["executed_sql"] is None

    assert store.complete("rollback", "SUCCEEDED")["outcome"] == "SUCCEEDED"
    assert store.get("rollback")["executed_sql"] == payload["sql"]


def test_fresh_catalog_saves_both_types_to_connections_and_proposals(tmp_path):
    catalog.init(str(tmp_path / "fresh.duckdb"))
    module_rows.initialize_open_catalog()

    assert _query(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name = 'connections' "
        "ORDER BY ordinal_position"
    ) == [
        ("id", "NO"),
        ("name", "NO"),
        ("connection_type", "NO"),
        ("username", "NO"),
        ("password_env", "YES"),
        ("readonly", "NO"),
        ("prod", "NO"),
        ("created_at", "NO"),
    ]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.connections") == [(0,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.proposals") == [(0,)]
    assert "nacos_namespace_selections" in _table_names()
    assert not any(name.startswith("nacos_namespace_selections_") for name in _table_names())

    database = create_database_connection(
        name="billing",
        host="db.example.com",
        port=3306,
        password_env="BILLING_PASSWORD",
        allowed_databases=["z", "a"],
        default_schema="a",
        username="root",
        prod=True,
    )
    script = database_scripts.create([database["id"]], "SELECT 1", True, None)
    nacos = save_nacos_connection(
        "nacos_main", "https://nacos.example.test/console", "reader", "NACOS_PASSWORD",
        readonly=False, prod=False, namespaces={"public": "Public"},
    )
    token = catalog.create_token("writer")
    assert nacos_proposals.open_review(
        "prop-after", nacos_review_baseline(nacos), token_id=token["id"], wait_seconds=30,
    ) is None

    assert _query("SELECT COUNT(*) FROM duckdb_mcp.connections") == [(2,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.proposals") == [(2,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_connections") == [(1,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.nacos_connections") == [(1,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_scripts") == [(1,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.nacos_proposal_targets") == [(1,)]
    assert {"scripts", "nacos_proposals", "migration_markers"}.isdisjoint(_table_names())
    assert catalog.get_connection_by_id(database["id"])["connection_type"] == "database"
    assert database["allowed_databases"] == ["a", "z"]
    assert database["default_schema"] == "a"
    assert nacos_settings.connection_store.get(nacos["id"]) == nacos
    assert database_scripts.proposal_store.get(script["id"])["token_id"] is None
    assert nacos_proposals.proposal_store.get("prop-after")["status"] == "WAIT_FOR_APPROVAL"

    waiting = database_scripts.create([database["id"]], "UPDATE t SET a = 2", True, token["id"])
    completed = database_scripts.create([database["id"]], "UPDATE t SET a = 3", True, token["id"])
    database_scripts.proposal_store.decide(completed["id"], "FINISHED", "REJECTED")
    renamed = catalog.rename_token(token["id"], "renamed-writer")
    assert database_scripts.proposal_store.get(waiting["id"])["token_id"] == renamed["id"]
    assert database_scripts.proposal_store.get(completed["id"])["token_id"] == renamed["id"]
    assert nacos_proposals.proposal_store.get("prop-after")["token_id"] == renamed["id"]

    catalog.revoke_token(renamed["id"])
    assert _query(
        "SELECT connection_type, outcome, reason FROM duckdb_mcp.proposals WHERE token_id = ? "
        "ORDER BY connection_type, reason", [renamed["id"]],
    ) == [
        ("database", "NOT_APPLIED", "REJECTED"),
        ("database", "NOT_APPLIED", "TOKEN_REVOKED"),
        ("nacos", "NOT_APPLIED", "TOKEN_REVOKED"),
    ]


@pytest.mark.parametrize(("table", "columns"), [
    ("connections", "id TEXT, host TEXT"),
    ("module_connections", "id TEXT"),
    ("scripts", "id TEXT"),
    ("nacos_proposals", "id TEXT"),
])
def test_startup_rejects_a_legacy_catalog_before_writing(tmp_path, monkeypatch, table, columns):
    path = tmp_path / "legacy.duckdb"
    with duckdb.connect(str(path)) as old:
        old.execute(f"CREATE TABLE {table} ({columns})")
        old.execute(f"INSERT INTO {table} (id) VALUES ('existing')")

    monkeypatch.setenv("UI_PASSWORD", "fixture")
    with pytest.raises(RuntimeError, match="Legacy catalog layout.*1546800"):
        main(["--catalog", str(path), "--theme", "pebble", "--profile", "debug"])

    assert _table_names() == {table}
    assert _query(f"SELECT id FROM duckdb_mcp.{table}") == [("existing",)]


def test_startup_recovers_only_the_open_profile_catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.setattr("uvicorn.run", lambda *_args, **_kwargs: None)
    live_path = tmp_path / "live.duckdb"
    debug_path = tmp_path / "debug.duckdb"

    def start(path, theme, profile):
        main(["--catalog", str(path), "--theme", theme, "--profile", profile])

    def save_database(name):
        return create_database_connection(
            name, "db.example.com", 3306, "DB_PASSWORD", ["main"],
            username="reader", default_schema="main",
        )

    start(live_path, "ruby", "live")
    live = save_database("live_db")
    start(debug_path, "pebble", "debug")
    debug = save_database("debug_db")

    def seed(db):
        proposals.create(db, "debug-script", "database", "", False, -1)
        proposals.create(db, "debug-future", "nacos", "", False, 900)
        proposals.create(db, "debug-publishing", "nacos", "", False, 900)
        proposals.transition_waiting(db, "nacos", "RUNNING", proposal_ids=["debug-publishing"])

    catalog.transaction(seed)
    start(live_path, "ruby", "live")
    assert _query("SELECT id FROM duckdb_mcp.connections") == [(live["id"],)]
    assert _query("SELECT id FROM duckdb_mcp.proposals") == []

    start(debug_path, "pebble", "debug")
    assert _query("SELECT id FROM duckdb_mcp.connections") == [(debug["id"],)]
    assert _query(
        "SELECT id, outcome, reason, completed_at IS NOT NULL FROM duckdb_mcp.proposals ORDER BY id"
    ) == [
        ("debug-future", "NOT_APPLIED", "RESTART", True),
        ("debug-publishing", "UNKNOWN", "RESTART", True),
        ("debug-script", "NOT_APPLIED", "DEADLINE", True),
    ]


def test_startup_migrates_proposal_statuses_and_preserves_history(tmp_path):
    path = tmp_path / "previous-proposals.duckdb"
    with duckdb.connect(str(path)) as old:
        old.execute("""
            CREATE TABLE proposals (
                id TEXT PRIMARY KEY, connection_type TEXT NOT NULL, token_id TEXT NOT NULL,
                prod_involved BOOLEAN NOT NULL, state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',
                reason TEXT, created_at TIMESTAMP NOT NULL DEFAULT now(), deadline_at TIMESTAMP NOT NULL,
                completed_at TIMESTAMP
            )
        """)
        old.execute("""
            INSERT INTO proposals VALUES
            ('ran', 'database', 'writer', true, 'APPROVED', NULL, '2026-12-31', '2027-01-01', '2026-12-31'),
            ('declined', 'database', 'writer', false, 'REJECTED', 'review note', '2026-12-31', '2027-01-01', '2026-12-31'),
            ('stale', 'nacos', 'writer', false, 'STALE', 'BASELINE_MISMATCH', '2026-12-31', '2027-01-01', '2026-12-31'),
            ('in-flight', 'nacos', 'writer', false, 'PUBLISHING', NULL, now(), now() + INTERVAL 1 HOUR, NULL)
        """)
        old.execute("CREATE TABLE database_scripts (proposal_id TEXT PRIMARY KEY, sql TEXT NOT NULL, executed_sql TEXT)")
        old.execute("INSERT INTO database_scripts VALUES ('ran', 'UPDATE t SET x = 1', 'UPDATE t SET x = 1')")

    catalog.init(str(path))
    module_rows.initialize_open_catalog()
    module_rows.initialize_open_catalog()
    assert _query("""
        SELECT id, status, outcome, reason, detail FROM duckdb_mcp.proposals ORDER BY id
    """) == [
        ("declined", "FINISHED", "NOT_APPLIED", "REJECTED", "review note"),
        ("in-flight", "FINISHED", "UNKNOWN", "RESTART", None),
        ("ran", "FINISHED", "SUCCEEDED", None, None),
        ("stale", "FINISHED", "NOT_APPLIED", "BASELINE_MISMATCH", None),
    ]
    ran = database_scripts.proposal_store.get("ran")
    assert ran["executed_sql"] == "UPDATE t SET x = 1"
    assert ran["token_id"] == "writer"
    assert ran["prod_involved"] is True
    assert ran["created_at"].isoformat() == "2026-12-31T00:00:00"
    assert ran["completed_at"] == ran["created_at"]
    assert database_scripts.create([], "UPDATE t SET x = 2", False)["status"] == "WAIT_FOR_APPROVAL"
