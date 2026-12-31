"""Tests for ticket #24 — copy connections and proposals beside the current tables."""

import inspect
from pathlib import Path

import duckdb
import pytest

from duckdb_mcp import catalog
from duckdb_mcp.app import main
from duckdb_mcp.catalog import module_rows, nacos_proposals

_MYSQL_CREATED = "2024-01-02 03:04:05.123456"
_DATABASE_CREATED = "2024-02-03 04:05:06"
_NACOS_CREATED = "2024-03-04 05:06:07"
_ALLOWED = '["z", "a"]'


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


def _create_current_tables(db: duckdb.DuckDBPyConnection) -> None:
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
        _create_current_tables(db)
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
        _create_current_tables(db)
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


def test_fixture_catalog_is_copied_once_and_keeps_ids(tmp_path):
    """A catalog that already has the old tables is copied without changing them."""
    path = tmp_path / "populated.duckdb"
    _seed_populated(path)
    _open(path)
    assert inspect.signature(module_rows.migrate_open_catalog).parameters == {}

    old_connections = _query(
        "SELECT id, name, connection_type, username, host, port, password_env, "
        "allowed_databases, default_schema, readonly, prod, endpoint, endpoint_revision, "
        "created_at FROM duckdb_mcp.connections ORDER BY id"
    )
    old_selections = _query(
        "SELECT connection_id, namespace_id, namespace_name, selection_id "
        "FROM duckdb_mcp.nacos_namespace_selections "
        "ORDER BY connection_id, namespace_id"
    )
    old_scripts = _query(
        "SELECT id, connection_ids, sql, state, reason, executed_sql, prod_involved, "
        "token_id, created_at FROM duckdb_mcp.scripts ORDER BY id"
    )
    old_nacos = _query(
        "SELECT id, connection_id, connection_name, namespace_id, namespace_name, "
        '"group", data_id, token_id, prod_involved, state, reason, created_at, '
        "deadline_at, completed_at FROM duckdb_mcp.nacos_proposals ORDER BY id"
    )

    module_rows.migrate_open_catalog()

    assert _query(
        "SELECT id, name, connection_type, username, host, port, password_env, "
        "allowed_databases, default_schema, readonly, prod, endpoint, endpoint_revision, "
        "created_at FROM duckdb_mcp.connections ORDER BY id"
    ) == old_connections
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
        "SELECT id, connection_ids, sql, state, reason, executed_sql, prod_involved, "
        "token_id, created_at FROM duckdb_mcp.scripts ORDER BY id"
    ) == old_scripts
    assert _query(
        "SELECT token_id FROM duckdb_mcp.scripts WHERE id = 'script-notoken'"
    ) == [(None,)]
    assert _query(
        "SELECT id, connection_id, connection_name, namespace_id, namespace_name, "
        '"group", data_id, token_id, prod_involved, state, reason, created_at, '
        "deadline_at, completed_at FROM duckdb_mcp.nacos_proposals ORDER BY id"
    ) == old_nacos
    assert _query(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name LIKE '%selection%'"
    ) == [("nacos_namespace_selections",)]

    assert _query(
        f"SELECT id, connection_type FROM {module_rows.MODULE_CONNECTIONS} ORDER BY id"
    ) == [
        ("db-2", "database"),
        ("mysql-1", "database"),
        ("nacos-1", "nacos"),
    ]
    assert _query(
        "SELECT connection_type FROM duckdb_mcp.connections WHERE id = 'mysql-1'"
    ) == [("mysql",)]
    assert catalog.get_connection_by_id("mysql-1")["connection_type"] == "mysql"
    assert catalog.get_connection_by_id("mysql-1")["allowed_databases"] == ["a", "z"]

    assert _query(
        "SELECT connection_id, engine, host, port, allowed_databases, default_schema "
        "FROM duckdb_mcp.database_connections ORDER BY connection_id"
    ) == [
        ("db-2", "mysql", "archive.example.com", 3307, '["archive"]', "archive"),
        ("mysql-1", "mysql", "db.example.com", 3306, _ALLOWED, "a"),
    ]
    assert _query(
        f"SELECT m.id, m.name, m.username, m.password_env, m.readonly, m.prod, "
        f"m.created_at = c.created_at "
        f"FROM {module_rows.MODULE_CONNECTIONS} m "
        f"JOIN duckdb_mcp.connections c ON c.id = m.id "
        f"WHERE m.id = 'mysql-1'"
    ) == [("mysql-1", "billing", "root", "BILLING_PASSWORD", False, True, True)]
    assert _query(
        f"SELECT username, password_env, readonly, prod FROM {module_rows.MODULE_CONNECTIONS} "
        "WHERE id = 'db-2'"
    ) == [("reader", "ARCHIVE_PASSWORD", True, False)]
    assert _query(
        "SELECT connection_id, endpoint, endpoint_revision FROM duckdb_mcp.nacos_connections"
    ) == [("nacos-1", "https://nacos.example.test/console", "rev-1")]
    assert _query(
        f"SELECT id, name, username, password_env, readonly, prod "
        f"FROM {module_rows.MODULE_CONNECTIONS} WHERE id = 'nacos-1'"
    ) == [(
        "nacos-1", "nacos_main", "nacos_user", "NACOS_PASSWORD", False, True,
    )]

    assert _query(
        "SELECT id, connection_type, token_id, prod_involved, state, reason, completed_at "
        "FROM duckdb_mcp.proposals WHERE connection_type = 'database' ORDER BY id"
    ) == [
        ("script-badlinks", "database", "token-2", False, "FAILED", "boom", None),
        ("script-done", "database", "token-1", False, "APPROVED", None, None),
        ("script-ignored", "database", "token-2", True, "IGNORED", None, None),
        ("script-notoken", "database", "", False, "EXPIRED", "DEADLINE", None),
        ("script-rejected", "database", "token-2", False, "REJECTED", "no", None),
        ("script-wait", "database", "token-1", True, "WAIT_FOR_APPROVAL", None, None),
    ]
    assert _query(
        "SELECT COUNT(*) FROM duckdb_mcp.proposals p "
        "JOIN duckdb_mcp.scripts s ON s.id = p.id "
        "WHERE p.created_at = s.created_at "
        "AND p.deadline_at = s.created_at + INTERVAL 900 SECOND "
        "AND p.completed_at IS NULL"
    ) == [(6,)]
    assert _query(
        "SELECT proposal_id, sql, executed_sql FROM duckdb_mcp.database_scripts "
        "WHERE proposal_id = 'script-done'"
    ) == [("script-done", "UPDATE t SET a = 1", "UPDATE t SET a = 1")]
    assert set(_query(
        "SELECT proposal_id, connection_id FROM duckdb_mcp.database_script_connections"
    )) == {
        ("script-wait", "mysql-1"),
        ("script-wait", "db-2"),
        ("script-done", "mysql-1"),
    }

    assert _query(
        "SELECT p.id, p.connection_type, p.token_id, p.prod_involved, p.state, p.reason, "
        "p.deadline_at = n.deadline_at, p.completed_at IS NOT DISTINCT FROM n.completed_at, "
        "p.created_at = n.created_at "
        "FROM duckdb_mcp.proposals p "
        "JOIN duckdb_mcp.nacos_proposals n ON n.id = p.id "
        "ORDER BY p.id"
    ) == [
        ("nacos-prop-published", "nacos", "token-1", True, "PUBLISHED", None, True, True, True),
        ("nacos-prop-wait", "nacos", "token-9", False, "WAIT_FOR_APPROVAL", None, True, True, True),
    ]
    assert _query(
        "SELECT proposal_id, connection_id, connection_name, namespace_id, namespace_name, "
        '"group", data_id FROM duckdb_mcp.nacos_proposal_targets ORDER BY proposal_id'
    ) == [
        (
            "nacos-prop-published", "nacos-1", "nacos_main", "public", "Public",
            "DEFAULT_GROUP", "application.yaml",
        ),
        (
            "nacos-prop-wait", "nacos-1", "nacos_main", "dev-ns", "Development",
            "OPS", "other.yaml",
        ),
    ]

    module_rows.migrate_open_catalog()
    assert _query(f"SELECT COUNT(*) FROM {module_rows.MODULE_CONNECTIONS}") == [(3,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.proposals") == [(8,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_script_connections") == [(3,)]
    assert _query(
        f"SELECT name FROM {module_rows._MARKERS} ORDER BY name"
    ) == [(module_rows.COPY_MARKER,)]


def test_failed_copy_rolls_back_and_can_be_retried(tmp_path):
    """A mid-copy failure leaves no marker and no copied rows, so the next call can finish."""
    path = tmp_path / "retry.duckdb"
    db = _connect(path)
    try:
        _create_current_tables(db)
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
    module_rows.migrate_open_catalog()
    module_rows.migrate_open_catalog()
    assert _query(
        f"SELECT id, connection_type FROM {module_rows.MODULE_CONNECTIONS} ORDER BY id"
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
        f"SELECT id, name, connection_type FROM {module_rows.MODULE_CONNECTIONS}"
    ) == [("debug-conn", "debug_db", "database")]
    _open(live_path)
    assert _query(
        f"SELECT id, name, connection_type FROM {module_rows.MODULE_CONNECTIONS}"
    ) == [("live-conn", "live_db", "database")]
    assert _query(
        "SELECT connection_type FROM duckdb_mcp.connections WHERE id = 'live-conn'"
    ) == [("mysql",)]


def test_fresh_catalog_and_later_saves_stay_on_the_old_tables(tmp_path):
    """Empty tables are created once, and saves after that copy are not written twice."""
    _open(tmp_path / "fresh.duckdb")
    catalog.ensure_tokens_table()
    catalog.ensure_connections_table()
    catalog.ensure_scripts_table()
    nacos_proposals.initialize()
    module_rows.migrate_open_catalog()

    assert _query(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name = 'module_connections' "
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
    assert _query(f"SELECT COUNT(*) FROM {module_rows.MODULE_CONNECTIONS}") == [(0,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.proposals") == [(0,)]
    assert "nacos_namespace_selections" in _table_names()
    assert not any(name.startswith("nacos_namespace_selections_") for name in _table_names())

    database = catalog.create_connection(
        name="billing",
        host="db.example.com",
        port=3306,
        password_env="BILLING_PASSWORD",
        allowed_databases=["z", "a"],
        default_schema="a",
        username="root",
        prod=True,
    )
    catalog.create_script([database["id"]], "SELECT 1", True, None)
    catalog.execute(
        "INSERT INTO duckdb_mcp.connections "
        "(id, name, connection_type, endpoint, endpoint_revision, username, password_env) "
        "VALUES ('nacos-after', 'nacos_main', 'nacos', 'https://nacos.example.test/console', "
        "'rev-after', 'reader', 'NACOS_PASSWORD')"
    )
    catalog.execute(
        "INSERT INTO duckdb_mcp.nacos_namespace_selections VALUES ('nacos-after', 'public', 'Public', 'sel-after')"
    )
    token = catalog.create_token("writer")
    catalog.execute(
        "INSERT INTO duckdb_mcp.nacos_proposals "
        '(id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id, '
        "token_id, prod_involved, deadline_at) "
        "VALUES ('prop-after', 'nacos-after', 'nacos_main', 'public', 'Public', 'DEFAULT_GROUP', "
        "'application.yaml', ?, false, now() + INTERVAL 30 SECOND)",
        [token["id"]],
    )

    module_rows.migrate_open_catalog()
    assert _query(f"SELECT COUNT(*) FROM {module_rows.MODULE_CONNECTIONS}") == [(0,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.proposals") == [(0,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_connections") == [(0,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.nacos_connections") == [(0,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.database_scripts") == [(0,)]
    assert _query("SELECT COUNT(*) FROM duckdb_mcp.nacos_proposal_targets") == [(0,)]
    listed = {row["id"]: row for row in catalog.list_connections()}
    assert listed[database["id"]]["connection_type"] == "mysql"
    assert listed[database["id"]]["allowed_databases"] == ["a", "z"]
    assert listed[database["id"]]["default_schema"] == "a"
    assert listed["nacos-after"]["connection_type"] == "nacos"
    assert listed["nacos-after"]["allowed_namespaces"] == [{
        "namespace_id": "public",
        "namespace_name": "Public",
        "selection_id": "sel-after",
    }]
    assert catalog.get_script(catalog.list_scripts()[0]["id"])["token_id"] is None
    assert nacos_proposals.get("prop-after")["state"] == "WAIT_FOR_APPROVAL"


def test_startup_copies_each_profile_catalog_after_recovery(monkeypatch, tmp_path):
    """Live and debug startups migrate the catalog file each process was given."""
    monkeypatch.setattr("uvicorn.run", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    live_path = tmp_path / "live.duckdb"
    debug_path = tmp_path / "debug.duckdb"
    _seed_named_connection(live_path, "live-conn", "live_db")
    _seed_waiting_recovery(debug_path)

    main(["--catalog", str(live_path), "--theme", "ruby", "--profile", "live"])
    assert _query(
        f"SELECT id FROM {module_rows.MODULE_CONNECTIONS}"
    ) == [("live-conn",)]
    assert _query(
        "SELECT connection_type FROM duckdb_mcp.connections WHERE id = 'live-conn'"
    ) == [("mysql",)]

    main(["--catalog", str(debug_path), "--theme", "pebble", "--profile", "debug"])
    assert _query(
        f"SELECT id, connection_type FROM {module_rows.MODULE_CONNECTIONS} ORDER BY id"
    ) == [("debug-mysql", "database"), ("debug-nacos", "nacos")]
    assert _query(
        "SELECT id FROM duckdb_mcp.module_connections WHERE id = 'live-conn'"
    ) == []
    assert _query(
        "SELECT state, completed_at IS NULL FROM duckdb_mcp.proposals WHERE id = 'debug-script'"
    ) == [("EXPIRED", True)]
    assert _query(
        "SELECT deadline_at = created_at + INTERVAL 900 SECOND FROM duckdb_mcp.proposals "
        "WHERE id = 'debug-script'"
    ) == [(True,)]
    assert _query(
        "SELECT state FROM duckdb_mcp.scripts WHERE id = 'debug-script'"
    ) == [("EXPIRED",)]
    recovered = _query(
        "SELECT id, state, reason, completed_at IS NOT NULL FROM duckdb_mcp.proposals "
        "WHERE connection_type = 'nacos' ORDER BY id"
    )
    assert recovered == [
        ("debug-publishing", "OUTCOME_UNKNOWN", "RESTART", True),
        ("debug-waiting", "EXPIRED", "RESTART", True),
    ]
    assert _query(
        "SELECT p.state, p.reason, p.completed_at IS NOT DISTINCT FROM n.completed_at, "
        "p.deadline_at = n.deadline_at "
        "FROM duckdb_mcp.proposals p "
        "JOIN duckdb_mcp.nacos_proposals n ON n.id = p.id "
        "ORDER BY p.id"
    ) == [
        ("OUTCOME_UNKNOWN", "RESTART", True, True),
        ("EXPIRED", "RESTART", True, True),
    ]
    assert _query(
        "SELECT connection_type FROM duckdb_mcp.connections WHERE id = 'debug-mysql'"
    ) == [("mysql",)]

    _open(live_path)
    assert _query(f"SELECT id FROM {module_rows.MODULE_CONNECTIONS}") == [("live-conn",)]


def _seed_waiting_recovery(path: Path) -> None:
    db = _connect(path)
    try:
        _create_current_tables(db)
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
