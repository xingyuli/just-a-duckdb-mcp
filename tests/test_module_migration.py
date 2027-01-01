"""Exercise the catalog cutover from legacy and staged layouts."""

from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.app import main
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.connections.database import scripts as database_scripts
from duckdb_mcp.connections.nacos import proposals as nacos_proposals
from duckdb_mcp.connections.nacos import settings as nacos_settings
from mcp_test_support import create_database_connection

_MYSQL_CREATED = "2024-01-02 03:04:05.123456"
_DATABASE_CREATED = "2024-02-03 04:05:06"
_NACOS_CREATED = "2024-03-04 05:06:07"
_ALLOWED = '["z", "a"]'
_STAGED_COPY_MARKER = "copy_connections_and_proposals"
_LEGACY_PROPOSAL_TABLES = {"scripts", "nacos_proposals"}


def _query(sql: str, params: list | None = None):
    return catalog.execute(sql, params).fetchall()


def _table_names() -> set[str]:
    return {row[0] for row in _query(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = 'duckdb_mcp'"
    )}


def _connect(path: Path) -> duckdb.DuckDBPyConnection:
    path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(path))


def _create_legacy_tables(db: duckdb.DuckDBPyConnection) -> None:
    db.execute(
        "CREATE TABLE connections ("
        "  id TEXT PRIMARY KEY,"
        "  name TEXT NOT NULL UNIQUE,"
        "  username TEXT NOT NULL DEFAULT '',"
        "  host TEXT,"
        "  port INTEGER,"
        "  password_env TEXT NOT NULL,"
        "  allowed_databases TEXT,"
        "  default_schema TEXT,"
        "  readonly BOOLEAN NOT NULL DEFAULT false,"
        "  prod BOOLEAN NOT NULL DEFAULT false,"
        "  connection_type TEXT NOT NULL DEFAULT 'mysql',"
        "  endpoint TEXT,"
        "  endpoint_revision TEXT,"
        "  created_at TIMESTAMP NOT NULL"
        ")"
    )
    db.execute(
        "CREATE TABLE nacos_namespace_selections ("
        "  connection_id TEXT NOT NULL,"
        "  namespace_id TEXT NOT NULL,"
        "  namespace_name TEXT NOT NULL,"
        "  selection_id TEXT NOT NULL,"
        "  PRIMARY KEY (connection_id, namespace_id)"
        ")"
    )
    db.execute(
        "CREATE TABLE scripts ("
        "  id TEXT PRIMARY KEY,"
        "  connection_ids TEXT NOT NULL,"
        "  sql TEXT NOT NULL,"
        "  state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',"
        "  reason TEXT,"
        "  executed_sql TEXT,"
        "  prod_involved BOOLEAN NOT NULL DEFAULT false,"
        "  token_id TEXT,"
        "  created_at TIMESTAMP NOT NULL"
        ")"
    )
    db.execute(
        "CREATE TABLE nacos_proposals ("
        "  id TEXT PRIMARY KEY,"
        "  connection_id TEXT NOT NULL,"
        "  connection_name TEXT NOT NULL,"
        "  namespace_id TEXT NOT NULL,"
        "  namespace_name TEXT NOT NULL,"
        '  "group" TEXT NOT NULL,'
        "  data_id TEXT NOT NULL,"
        "  token_id TEXT NOT NULL,"
        "  prod_involved BOOLEAN NOT NULL,"
        "  state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',"
        "  reason TEXT,"
        "  created_at TIMESTAMP NOT NULL,"
        "  deadline_at TIMESTAMP NOT NULL,"
        "  completed_at TIMESTAMP"
        ")"
    )


def _insert_connection(db, **fields) -> None:
    columns = list(fields)
    db.execute(
        f"INSERT INTO connections ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})",
        list(fields.values()),
    )


def _seed_populated(path: Path) -> None:
    db = _connect(path)
    try:
        _create_legacy_tables(db)
        _insert_connection(
            db,
            id="mysql-1",
            name="billing",
            username="root",
            host="db.example.com",
            port=3306,
            password_env="BILLING_PASSWORD",
            allowed_databases=_ALLOWED,
            default_schema="a",
            readonly=False,
            prod=True,
            connection_type="mysql",
            created_at=_MYSQL_CREATED,
        )
        _insert_connection(
            db,
            id="db-2",
            name="archive",
            username="reader",
            host="archive.example.com",
            port=3307,
            password_env="ARCHIVE_PASSWORD",
            allowed_databases='["archive"]',
            default_schema="archive",
            readonly=True,
            prod=False,
            connection_type="database",
            created_at=_DATABASE_CREATED,
        )
        _insert_connection(
            db,
            id="nacos-1",
            name="nacos_main",
            username="nacos_user",
            password_env="NACOS_PASSWORD",
            readonly=False,
            prod=True,
            connection_type="nacos",
            endpoint="https://nacos.example.test/console",
            endpoint_revision="rev-1",
            created_at=_NACOS_CREATED,
        )
        db.execute(
            "INSERT INTO nacos_namespace_selections VALUES (?, ?, ?, ?), (?, ?, ?, ?)",
            [
                "nacos-1", "public", "Public", "sel-public",
                "nacos-1", "dev-ns", "Development", "sel-dev",
            ],
        )
        db.executemany(
            "INSERT INTO scripts ("
            "  id, connection_ids, sql, state, reason, executed_sql,"
            "  prod_involved, token_id, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "script-wait", '["mysql-1", "mysql-1", "db-2"]', "SELECT 1",
                    "WAIT_FOR_APPROVAL", None, None, True, "token-1",
                    "2024-04-05 06:07:08.5",
                ),
                (
                    "script-done", '["mysql-1"]', "UPDATE t SET a = 1",
                    "APPROVED", None, "UPDATE t SET a = 1", False, "token-1",
                    "2024-04-05 07:00:00",
                ),
                (
                    "script-notoken", "[]", "SELECT 2",
                    "EXPIRED", "DEADLINE", None, False, None,
                    "2024-04-06 00:00:00",
                ),
                (
                    "script-badlinks", "not-json", "SELECT 3",
                    "FAILED", "boom", None, False, "token-2",
                    "2024-04-07 00:00:00",
                ),
                (
                    "script-rejected", "[]", "SELECT 4",
                    "REJECTED", "no", None, False, "token-2",
                    "2024-04-08 00:00:00",
                ),
                (
                    "script-ignored", "[]", "SELECT 5",
                    "IGNORED", None, None, True, "token-2",
                    "2024-04-09 00:00:00",
                ),
            ],
        )
        db.executemany(
            "INSERT INTO nacos_proposals ("
            "  id, connection_id, connection_name, namespace_id, namespace_name,"
            '  "group", data_id, token_id, prod_involved, state, reason,'
            "  created_at, deadline_at, completed_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "nacos-prop-published", "nacos-1", "nacos_main", "public", "Public",
                    "DEFAULT_GROUP", "application.yaml", "token-1", True, "PUBLISHED", None,
                    "2024-05-01 00:00:00", "2024-05-01 00:15:00", "2024-05-01 00:10:00",
                ),
                (
                    "nacos-prop-wait", "nacos-1", "nacos_main", "dev-ns", "Development",
                    "OPS", "other.yaml", "token-9", False, "WAIT_FOR_APPROVAL", None,
                    "2024-05-02 00:00:00", "2024-05-02 01:00:00", None,
                ),
            ],
        )
    finally:
        db.close()


def _seed_named_connection(path: Path, connection_id: str, name: str) -> None:
    db = _connect(path)
    try:
        _create_legacy_tables(db)
        _insert_connection(
            db,
            id=connection_id,
            name=name,
            username="root",
            host="db.example.com",
            port=3306,
            password_env="DB_PASSWORD",
            allowed_databases='["mydb"]',
            default_schema="mydb",
            connection_type="mysql",
            created_at="2024-01-01 00:00:00",
        )
    finally:
        db.close()


def _open(path: Path) -> None:
    catalog.init(str(path))
    catalog.ensure_tokens_table()


def _stage_proposals(db) -> None:
    """Set up the snapshot kept beside the legacy tables in earlier releases."""
    module_rows._ensure_proposals_table(db)
    database_scripts.ensure_tables(db)
    nacos_proposals.ensure_tables(db)
    database_scripts.copy_legacy(db)
    nacos_proposals.copy_legacy(db)
    db.execute("""
        CREATE TABLE duckdb_mcp.migration_markers (
            name TEXT PRIMARY KEY, applied_at TIMESTAMP NOT NULL DEFAULT now()
        )
    """)
    db.execute("INSERT INTO duckdb_mcp.migration_markers (name) VALUES (?)", [_STAGED_COPY_MARKER])


def test_transaction_commits_and_rolls_back_together(tmp_path):
    """Two statements commit together, and a raised exception rolls both back."""
    _open(tmp_path / "tx.duckdb")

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


def test_legacy_catalog_is_migrated_once_and_keeps_ids(tmp_path):
    path = tmp_path / "populated.duckdb"
    _seed_populated(path)
    _open(path)
    catalog.execute("UPDATE duckdb_mcp.scripts SET created_at = now() WHERE id = 'script-wait'")

    old_connections = _query(
        "SELECT id, name, CASE WHEN connection_type = 'mysql' THEN 'database' ELSE connection_type END, "
        "username, password_env, readonly, prod, created_at FROM duckdb_mcp.connections ORDER BY id"
    )
    old_selections = _query(
        "SELECT connection_id, namespace_id, namespace_name, selection_id "
        "FROM duckdb_mcp.nacos_namespace_selections "
        "ORDER BY connection_id, namespace_id"
    )
    old_scripts = _query(
        "SELECT id, 'database', COALESCE(token_id, ''), prod_involved, state, reason, "
        "created_at, created_at + INTERVAL 900 SECOND, NULL FROM duckdb_mcp.scripts ORDER BY id"
    )
    old_script_payloads = _query("SELECT id, sql, executed_sql FROM duckdb_mcp.scripts ORDER BY id")
    old_nacos_times = _query("SELECT id, created_at, deadline_at FROM duckdb_mcp.nacos_proposals ORDER BY id")
    old_nacos_history = _query(
        "SELECT id, 'nacos', token_id, prod_involved, state, reason, created_at, deadline_at, completed_at "
        "FROM duckdb_mcp.nacos_proposals WHERE state = 'PUBLISHED'"
    )
    old_nacos_targets = _query(
        'SELECT id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id '
        "FROM duckdb_mcp.nacos_proposals ORDER BY id"
    )

    module_rows.migrate_open_catalog()

    assert _query(
        "SELECT id, name, connection_type, username, password_env, readonly, prod, created_at "
        "FROM duckdb_mcp.connections ORDER BY id"
    ) == old_connections
    assert "module_connections" not in _table_names()
    assert "legacy_connections" not in _table_names()
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    assert _query(
        "SELECT connection_id, namespace_id, namespace_name, selection_id "
        "FROM duckdb_mcp.nacos_namespace_selections "
        "ORDER BY connection_id, namespace_id"
    ) == old_selections
    assert old_selections == [
        ("nacos-1", "dev-ns", "Development", "sel-dev"),
        ("nacos-1", "public", "Public", "sel-public"),
    ]
    assert _query(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name LIKE '%selection%'"
    ) == [("nacos_namespace_selections",)]

    assert _query(
        "SELECT id, connection_type FROM duckdb_mcp.connections ORDER BY id"
    ) == [
        ("db-2", "database"),
        ("mysql-1", "database"),
        ("nacos-1", "nacos"),
    ]
    assert _query(
        "SELECT connection_id, engine, host, port, allowed_databases, default_schema "
        "FROM duckdb_mcp.database_connections ORDER BY connection_id"
    ) == [
        ("db-2", "mysql", "archive.example.com", 3307, '["archive"]', "archive"),
        ("mysql-1", "mysql", "db.example.com", 3306, _ALLOWED, "a"),
    ]
    assert _query(
        "SELECT connection_id, endpoint, endpoint_revision FROM duckdb_mcp.nacos_connections"
    ) == [("nacos-1", "https://nacos.example.test/console", "rev-1")]
    assert _query(
        "SELECT id, name, username, password_env, readonly, prod "
        "FROM duckdb_mcp.connections WHERE id = 'nacos-1'"
    ) == [(
        "nacos-1", "nacos_main", "nacos_user", "NACOS_PASSWORD", False, True,
    )]

    assert _query(
        "SELECT id, connection_type, token_id, prod_involved, state, reason, created_at, deadline_at, completed_at "
        "FROM duckdb_mcp.proposals WHERE connection_type = 'database' ORDER BY id"
    ) == old_scripts
    assert _query(
        "SELECT proposal_id, sql, executed_sql FROM duckdb_mcp.database_scripts ORDER BY proposal_id"
    ) == old_script_payloads
    assert set(_query(
        "SELECT proposal_id, connection_id FROM duckdb_mcp.database_script_connections"
    )) == {
        ("script-wait", "mysql-1"),
        ("script-wait", "db-2"),
        ("script-done", "mysql-1"),
    }

    assert _query(
        "SELECT id, connection_type, token_id, prod_involved, state, reason, created_at, deadline_at, completed_at "
        "FROM duckdb_mcp.proposals WHERE id = 'nacos-prop-published'"
    ) == old_nacos_history
    assert _query(
        "SELECT id, created_at, deadline_at FROM duckdb_mcp.proposals WHERE connection_type = 'nacos' ORDER BY id"
    ) == old_nacos_times
    assert _query(
        "SELECT token_id, prod_involved, state, reason, completed_at IS NOT NULL "
        "FROM duckdb_mcp.proposals WHERE id = 'nacos-prop-wait'"
    ) == [("token-9", False, "EXPIRED", "DEADLINE", True)]
    assert _query(
        "SELECT proposal_id, connection_id, connection_name, namespace_id, namespace_name, "
        '"group", data_id FROM duckdb_mcp.nacos_proposal_targets ORDER BY proposal_id'
    ) == old_nacos_targets

    module_rows.migrate_open_catalog()
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.connections") == [(3,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.proposals") == [(8,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_script_connections") == [(3,)]
    assert _query(
        f"SELECT name FROM {module_rows._MARKERS} ORDER BY name"
    ) == [(module_rows._CUTOVER_MARKER,)]
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    assert _query("SELECT state, reason FROM duckdb_mcp.proposals WHERE id = 'script-wait'") == [
        ("EXPIRED", "RESTART"),
    ]


def test_failed_cutover_rolls_back_and_can_be_retried(tmp_path, monkeypatch):
    path = tmp_path / "retry.duckdb"
    db = _connect(path)
    try:
        _create_legacy_tables(db)
        _insert_connection(
            db,
            id="retry-mysql",
            name="billing",
            username="root",
            host="db.example.com",
            port=3306,
            password_env="BILLING_PASSWORD",
            allowed_databases=_ALLOWED,
            default_schema="a",
            connection_type="mysql",
            created_at=_MYSQL_CREATED,
        )
        _insert_connection(
            db,
            id="retry-nacos",
            name="nacos_main",
            username="nacos_user",
            password_env="NACOS_PASSWORD",
            connection_type="nacos",
            endpoint=None,
            endpoint_revision="rev-1",
            created_at=_NACOS_CREATED,
        )
        db.execute(
            "INSERT INTO scripts (id, connection_ids, sql, state, token_id, created_at) "
            "VALUES ('retry-script', '[\"retry-mysql\"]', 'SELECT 1', 'APPROVED', NULL, ?)",
            ["2024-04-05 06:07:08"],
        )
    finally:
        db.close()

    _open(path)
    with pytest.raises(duckdb.ConstraintException):
        module_rows.migrate_open_catalog()
    assert "module_connections" not in _table_names()
    assert "migration_markers" not in _table_names()
    assert "proposals" not in _table_names()
    assert _query(
        "SELECT connection_type, endpoint FROM duckdb_mcp.connections WHERE id = 'retry-nacos'"
    ) == [("nacos", None)]

    catalog.execute(
        "UPDATE duckdb_mcp.connections SET endpoint = ? WHERE id = 'retry-nacos'",
        ["https://nacos.example.test/console"],
    )

    def fail_after_drop(db):
        tables = db.execute("""
            SELECT table_name FROM information_schema.tables WHERE table_catalog = 'duckdb_mcp'
        """).fetchall()
        assert _LEGACY_PROPOSAL_TABLES.isdisjoint(name for (name,) in tables)
        assert db.execute("SELECT id FROM duckdb_mcp.proposals").fetchall() == [("retry-script",)]
        assert db.execute(f"SELECT name FROM {module_rows._MARKERS}").fetchall() == [(module_rows._CUTOVER_MARKER,)]
        raise RuntimeError("recovery failed after the drop")

    with monkeypatch.context() as patch:
        patch.setattr(nacos_proposals, "recover", fail_after_drop)
        with pytest.raises(RuntimeError, match="recovery failed after the drop"):
            module_rows.migrate_open_catalog()

    catalog.get_connection().close()
    _open(path)
    assert _LEGACY_PROPOSAL_TABLES <= _table_names()
    assert "migration_markers" not in _table_names()
    assert "proposals" not in _table_names()
    assert _query("SELECT id, sql FROM duckdb_mcp.scripts") == [("retry-script", "SELECT 1")]

    module_rows.migrate_open_catalog()
    module_rows.migrate_open_catalog()
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    assert _query(
        "SELECT id, connection_type FROM duckdb_mcp.connections ORDER BY id"
    ) == [("retry-mysql", "database"), ("retry-nacos", "nacos")]
    assert _query(
        "SELECT id, token_id, completed_at IS NULL FROM duckdb_mcp.proposals"
    ) == [("retry-script", "", True)]
    assert _query(
        "SELECT connection_id FROM duckdb_mcp.database_script_connections"
    ) == [("retry-mysql",)]
    assert _query(f"SELECT COUNT(*) FROM {module_rows._MARKERS}") == [(1,)]


def test_two_open_catalogs_copy_separate_files(tmp_path):
    """The migration follows the open catalog and does not take a profile name."""
    live_path = tmp_path / "live.duckdb"
    debug_path = tmp_path / "debug.duckdb"
    _seed_named_connection(live_path, "live-conn", "live_db")
    _seed_named_connection(debug_path, "debug-conn", "debug_db")

    _open(live_path)
    module_rows.migrate_open_catalog()
    _open(debug_path)
    module_rows.migrate_open_catalog()

    assert _query(
        "SELECT id, name, connection_type FROM duckdb_mcp.connections"
    ) == [("debug-conn", "debug_db", "database")]
    _open(live_path)
    assert _query(
        "SELECT id, name, connection_type FROM duckdb_mcp.connections"
    ) == [("live-conn", "live_db", "database")]
    assert _query(
        "SELECT connection_type FROM duckdb_mcp.connections WHERE id = 'live-conn'"
    ) == [("database",)]


def test_fresh_catalog_saves_both_types_to_connections_and_proposals(tmp_path):
    _open(tmp_path / "fresh.duckdb")
    module_rows.migrate_open_catalog()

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
    nacos = nacos_settings.save_settings(
        "nacos_main", "https://nacos.example.test/console", "reader", "NACOS_PASSWORD",
        readonly=False, prod=False, namespaces={"public": "Public"},
    )
    token = catalog.create_token("writer")
    assert nacos_proposals.open_review(
        "prop-after", connection_id=nacos["id"], endpoint=nacos["endpoint"],
        endpoint_revision=nacos["endpoint_revision"], namespace_id="public",
        selection_id=nacos["allowed_namespaces"][0]["selection_id"], group="DEFAULT_GROUP",
        data_id="application.yaml", token_id=token["id"], wait_seconds=30,
    ) is None

    assert _query("SELECT COUNT(*) FROM duckdb_mcp.connections") == [(2,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.proposals") == [(2,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_connections") == [(1,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.nacos_connections") == [(1,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_scripts") == [(1,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.nacos_proposal_targets") == [(1,)]
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    assert catalog.get_connection_by_id(database["id"])["connection_type"] == "database"
    assert database["allowed_databases"] == ["a", "z"]
    assert database["default_schema"] == "a"
    assert nacos_settings.get_saved_connection(nacos["id"]) == nacos
    assert database_scripts.get(script["id"])["token_id"] is None
    assert nacos_proposals.get("prop-after")["state"] == "WAIT_FOR_APPROVAL"

    waiting = database_scripts.create([database["id"]], "UPDATE t SET a = 2", True, token["id"])
    completed = database_scripts.create([database["id"]], "UPDATE t SET a = 3", True, token["id"])
    database_scripts.decide(completed["id"], "REJECTED")
    renamed = catalog.rename_token(token["id"], "renamed-writer")
    assert database_scripts.get(waiting["id"])["token_id"] == renamed["id"]
    assert database_scripts.get(completed["id"])["token_id"] == renamed["id"]
    assert nacos_proposals.get("prop-after")["token_id"] == renamed["id"]

    catalog.revoke_token(renamed["id"])
    assert _query(
        "SELECT connection_type, state, reason FROM duckdb_mcp.proposals WHERE token_id = ? "
        "ORDER BY connection_type, state", [renamed["id"]],
    ) == [
        ("database", "EXPIRED", "TOKEN_REVOKED"),
        ("database", "REJECTED", None),
        ("nacos", "EXPIRED", "TOKEN_REVOKED"),
    ]


def test_startup_recovers_proposals_in_each_profile_catalog(monkeypatch, tmp_path):
    """Live and debug startups migrate the catalog file each process was given."""
    monkeypatch.setattr("uvicorn.run", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    live_path = tmp_path / "live.duckdb"
    debug_path = tmp_path / "debug.duckdb"
    _seed_named_connection(live_path, "live-conn", "live_db")
    _seed_waiting_recovery(debug_path)

    main(["--catalog", str(live_path), "--theme", "ruby", "--profile", "live"])
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    assert _query(
        "SELECT id FROM duckdb_mcp.connections"
    ) == [("live-conn",)]
    assert _query(
        "SELECT connection_type FROM duckdb_mcp.connections WHERE id = 'live-conn'"
    ) == [("database",)]

    main(["--catalog", str(debug_path), "--theme", "pebble", "--profile", "debug"])
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    assert _query(
        "SELECT id, connection_type FROM duckdb_mcp.connections ORDER BY id"
    ) == [("debug-mysql", "database"), ("debug-nacos", "nacos")]
    assert _query(
        "SELECT id FROM duckdb_mcp.connections WHERE id = 'live-conn'"
    ) == []
    assert _query(
        "SELECT state, reason, completed_at IS NOT NULL FROM duckdb_mcp.proposals WHERE id = 'debug-script'"
    ) == [("EXPIRED", "DEADLINE", True)]
    assert _query(
        "SELECT deadline_at = created_at + INTERVAL 900 SECOND FROM duckdb_mcp.proposals "
        "WHERE id = 'debug-script'"
    ) == [(True,)]
    recovered = _query(
        "SELECT id, state, reason, completed_at IS NOT NULL FROM duckdb_mcp.proposals "
        "WHERE connection_type = 'nacos' ORDER BY id"
    )
    assert recovered == [
        ("debug-future", "EXPIRED", "RESTART", True),
        ("debug-publishing", "OUTCOME_UNKNOWN", "RESTART", True),
        ("debug-waiting", "EXPIRED", "DEADLINE", True),
    ]
    assert _query(
        "SELECT CAST(deadline_at AS DATE)::TEXT FROM duckdb_mcp.proposals "
        "WHERE connection_type = 'nacos' ORDER BY id"
    ) == [
        ("2099-05-02",),
        ("2024-05-03",),
        ("2024-05-02",),
    ]
    assert _query(
        "SELECT connection_type FROM duckdb_mcp.connections WHERE id = 'debug-mysql'"
    ) == [("database",)]

    _open(live_path)
    assert _query("SELECT id FROM duckdb_mcp.connections") == [("live-conn",)]


def _seed_waiting_recovery(path: Path) -> None:
    db = _connect(path)
    try:
        _create_legacy_tables(db)
        _insert_connection(
            db,
            id="debug-mysql",
            name="billing",
            username="root",
            host="db.example.com",
            port=3306,
            password_env="BILLING_PASSWORD",
            allowed_databases=_ALLOWED,
            default_schema="a",
            connection_type="mysql",
            created_at=_MYSQL_CREATED,
        )
        _insert_connection(
            db,
            id="debug-nacos",
            name="nacos_main",
            username="nacos_user",
            password_env="NACOS_PASSWORD",
            connection_type="nacos",
            endpoint="https://nacos.example.test/console",
            endpoint_revision="rev-1",
            created_at=_NACOS_CREATED,
        )
        db.execute(
            "INSERT INTO scripts (id, connection_ids, sql, state, token_id, created_at) "
            "VALUES ('debug-script', '[\"debug-mysql\"]', 'SELECT 1', "
            "'WAIT_FOR_APPROVAL', 'token-1', ?)",
            ["2024-04-05 06:07:08.5"],
        )
        db.executemany(
            "INSERT INTO nacos_proposals ("
            "  id, connection_id, connection_name, namespace_id, namespace_name,"
            '  "group", data_id, token_id, prod_involved, state, created_at, deadline_at'
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "debug-future", "debug-nacos", "nacos_main", "public", "Public",
                    "DEFAULT_GROUP", "future.yaml", "token-1", False,
                    "WAIT_FOR_APPROVAL", "2024-05-02 00:00:00", "2099-05-02 01:00:00",
                ),
                (
                    "debug-waiting", "debug-nacos", "nacos_main", "public", "Public",
                    "DEFAULT_GROUP", "application.yaml", "token-1", True,
                    "WAIT_FOR_APPROVAL", "2024-05-02 00:00:00", "2024-05-02 01:00:00",
                ),
                (
                    "debug-publishing", "debug-nacos", "nacos_main", "public", "Public",
                    "DEFAULT_GROUP", "application.yaml", "token-1", False,
                    "PUBLISHING", "2024-05-03 00:00:00", "2024-05-03 01:00:00",
                ),
            ],
        )
    finally:
        db.close()


def test_first_start_refreshes_scripts_written_after_staged_copy(tmp_path, monkeypatch):
    path = tmp_path / "staged.duckdb"
    _seed_populated(path)
    _open(path)
    catalog.transaction(_stage_proposals)
    catalog.execute("""
        UPDATE duckdb_mcp.scripts SET state = 'EXPIRED', reason = 'CALL_CANCELLED'
        WHERE id = 'script-wait'
    """)
    catalog.execute("""
        INSERT INTO duckdb_mcp.scripts (id, connection_ids, sql, state, reason, executed_sql,
                                       prod_involved, token_id, created_at)
        VALUES ('later-waiting', '["mysql-1", "db-2"]', 'UPDATE t SET a = 2', 'WAIT_FOR_APPROVAL',
                NULL, NULL, true, NULL, now()),
               ('later-approved', '["db-2"]', 'UPDATE t SET a = 3', 'APPROVED',
                NULL, 'UPDATE t SET a = 3', false, 'writer-g', now())
    """)

    monkeypatch.setenv("UI_PASSWORD", "fixture")
    applications = []
    monkeypatch.setattr("uvicorn.run", lambda app, **_: applications.append(app))
    main(["--catalog", str(path), "--theme", "ruby", "--profile", "live"])
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    with TestClient(applications[-1]) as client:
        client.post("/api/login", json={"password": "fixture"}).raise_for_status()
        queue = {row["id"]: row for row in client.get("/api/approvals").raise_for_status().json()}
        pending = queue["later-waiting"]
        assert pending["state"] == "WAIT_FOR_APPROVAL"
        assert pending["sql"] == "UPDATE t SET a = 2"
        assert pending["connection_ids"] == ["mysql-1", "db-2"]
        assert pending["connection_names"] == ["billing", "archive"]
        assert pending["prod_involved"] is True
        assert pending["completed_at"] is None
        assert client.post("/api/scripts/later-waiting/ignore").status_code == 409
        assert client.post("/api/scripts/later-waiting/reject", json={"reason": "reviewed"}).json() == {
            "state": "REJECTED", "reason": "reviewed",
        }
        assert queue["later-approved"]["state"] == "APPROVED"
        assert queue["later-approved"]["executed_sql"] == "UPDATE t SET a = 3"
        assert queue["later-approved"]["completed_at"] is None
        assert queue["script-wait"]["state"] == "EXPIRED"
        assert queue["script-wait"]["reason"] == "CALL_CANCELLED"

    main(["--catalog", str(path), "--theme", "ruby", "--profile", "live"])
    assert database_scripts.get("later-waiting")["state"] == "REJECTED"
    assert database_scripts.get("later-approved")["token_id"] == "writer-g"


def test_first_start_refreshes_nacos_history_without_losing_staged_token_rename(tmp_path, monkeypatch):
    path = tmp_path / "staged-nacos.duckdb"
    _seed_populated(path)
    _open(path)
    published_token = catalog.create_token("publisher")
    catalog.execute("UPDATE duckdb_mcp.tokens SET created_at = '2024-01-01' WHERE id = ?", [published_token["id"]])
    catalog.execute("""
        UPDATE duckdb_mcp.nacos_proposals SET token_id = ? WHERE id = 'nacos-prop-published'
    """, [published_token["id"]])
    catalog.transaction(_stage_proposals)

    # The prior release updated the shared token ID on completed proposals.
    renamed = catalog.rename_token(published_token["id"], "renamed-publisher")
    assert _query("""
        SELECT token_id FROM duckdb_mcp.nacos_proposals WHERE id = 'nacos-prop-published'
    """) == [(published_token["id"],)]

    # An older release could only update the legacy token ID on a waiting proposal.
    catalog.execute("""
        UPDATE duckdb_mcp.nacos_proposals
        SET token_id = 'renamed-waiting-g', state = 'STALE', reason = 'BASELINE_MISMATCH',
            completed_at = '2024-05-02 00:05:00'
        WHERE id = 'nacos-prop-wait'
    """)
    catalog.execute("""
        INSERT INTO duckdb_mcp.nacos_proposals
        SELECT 'nacos-prop-later', connection_id, connection_name, namespace_id, namespace_name,
               "group", 'new.yaml', 'later-g', prod_involved, 'REJECTED', NULL,
               '2024-05-01 01:00:00', '2024-05-01 01:15:00', '2024-05-01 01:05:00'
        FROM duckdb_mcp.nacos_proposals WHERE id = 'nacos-prop-published'
    """)

    monkeypatch.setenv("UI_PASSWORD", "fixture")
    applications = []
    monkeypatch.setattr("uvicorn.run", lambda app, **_: applications.append(app))
    main(["--catalog", str(path), "--theme", "ruby", "--profile", "live"])
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    with TestClient(applications[-1]) as client:
        client.post("/api/login", json={"password": "fixture"}).raise_for_status()
        queue = {row["id"]: row for row in client.get("/api/approvals").raise_for_status().json()}
        assert queue["script-done"]["state"] == "APPROVED"
        assert queue["nacos-prop-wait"] == {
            "id": "nacos-prop-wait", "kind": "nacos", "token_id": "renamed-waiting-g",
            "connection_id": "nacos-1", "connection_name": "nacos_main",
            "namespace_id": "dev-ns", "namespace_name": "Development", "group": "OPS", "data_id": "other.yaml",
            "prod_involved": False, "state": "STALE", "reason": "BASELINE_MISMATCH",
            "created_at": "2024-05-02T00:00:00", "deadline_at": "2024-05-02T01:00:00",
            "completed_at": "2024-05-02T00:05:00",
        }
        assert queue["nacos-prop-published"]["token_id"] == renamed["id"]
        assert queue["nacos-prop-published"]["state"] == "PUBLISHED"
        assert queue["nacos-prop-later"]["state"] == "REJECTED"
        url = "/api/approvals/nacos/nacos-prop-later"
        assert client.get(url).raise_for_status().json() == {
            "id": "nacos-prop-later", "token_id": "later-g",
            "connection_id": "nacos-1", "connection_name": "nacos_main",
            "namespace_id": "public", "namespace_name": "Public", "group": "DEFAULT_GROUP", "data_id": "new.yaml",
            "prod_involved": True, "state": "REJECTED", "reason": None,
            "created_at": "2024-05-01T01:00:00", "deadline_at": "2024-05-01T01:15:00",
            "completed_at": "2024-05-01T01:05:00",
        }
        assert client.post(f"{url}/approve").raise_for_status().json() == {
            "proposal_id": "nacos-prop-later", "state": "REJECTED",
        }
        renamed = client.patch(f"/api/tokens/{renamed['id']}", json={
            "name": "publisher-history",
        }).raise_for_status().json()

    main(["--catalog", str(path), "--theme", "ruby", "--profile", "live"])
    assert nacos_proposals.get("nacos-prop-published")["token_id"] == renamed["id"]
    assert nacos_proposals.get("nacos-prop-later")["state"] == "REJECTED"


@pytest.mark.parametrize("shared_nacos", [False, True], ids=["database-marker", "both-markers"])
def test_cutover_preserves_served_rows_and_repairs_proven_nacos_token_reuse(tmp_path, shared_nacos):
    path = tmp_path / "served.duckdb"
    _seed_populated(path)
    _open(path)
    catalog.execute("UPDATE duckdb_mcp.scripts SET created_at = now() WHERE id = 'script-wait'")
    catalog.execute("""
        UPDATE duckdb_mcp.nacos_proposals SET state = 'REJECTED', completed_at = '2024-05-02 00:05:00'
        WHERE id = 'nacos-prop-wait'
    """)

    def stage(db):
        module_rows._migrate_connections(db)
        _stage_proposals(db)
        db.execute("INSERT INTO duckdb_mcp.migration_markers (name) VALUES ('serve_database_proposals')")
        if shared_nacos:
            db.execute("INSERT INTO duckdb_mcp.migration_markers (name) VALUES ('serve_nacos_proposals')")

    catalog.transaction(stage)
    database_scripts.decide("script-wait", "EXECUTING")
    database_scripts.finish_execution("script-wait", "APPROVED")
    decided = database_scripts.get("script-wait")
    assert decided["state"] == "APPROVED"
    assert decided["completed_at"] is not None

    unrelated = catalog.create_token("unrelated")
    catalog.execute("UPDATE duckdb_mcp.tokens SET created_at = '2024-06-01' WHERE id = ?", [unrelated["id"]])
    catalog.execute("""
        UPDATE duckdb_mcp.proposals SET token_id = ? WHERE id = 'nacos-prop-published'
    """, [unrelated["id"]])
    catalog.execute("""
        UPDATE duckdb_mcp.proposals SET token_id = 'absent-token-g' WHERE id = 'nacos-prop-wait'
    """)
    published = nacos_proposals.get("nacos-prop-published")
    historical = nacos_proposals.get("nacos-prop-wait")
    assert published["token_id"] != "token-1"

    if shared_nacos:
        # The legacy snapshot can differ from the state served by the module.
        catalog.execute("""
            UPDATE duckdb_mcp.nacos_proposals SET state = 'PUBLISHING', completed_at = NULL,
                data_id = 'old.yaml' WHERE id = 'nacos-prop-published'
        """)

    module_rows.migrate_open_catalog()
    assert _LEGACY_PROPOSAL_TABLES.isdisjoint(_table_names())
    assert database_scripts.get("script-wait") == decided
    assert nacos_proposals.get("nacos-prop-published") == {**published, "token_id": "token-1"}
    assert nacos_proposals.get("nacos-prop-wait") == historical
