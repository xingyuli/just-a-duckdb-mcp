"""Upgrade connections and stage legacy proposals in the open catalog."""

import json

from duckdb_mcp import catalog
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.nacos import settings as nacos_settings

_MARKERS = "duckdb_mcp.migration_markers"
COPY_MARKER = "copy_connections_and_proposals"


def migrate_open_catalog() -> None:
    """Migrate the open catalog in one transaction after startup recovery."""
    catalog.transaction(_migrate)


def _migrate(db) -> None:
    _migrate_connections(db)
    _ensure_proposal_tables(db)
    if _marker_recorded(db):
        return
    _copy_scripts(db)
    _copy_nacos_proposals(db)
    db.execute(f"INSERT INTO {_MARKERS} (name) VALUES (?)", [COPY_MARKER])


def _migrate_connections(db) -> None:
    wide = catalog._column_exists("connections", "host", db=db)
    if wide:
        unknown = db.execute(
            "SELECT DISTINCT connection_type FROM duckdb_mcp.connections "
            "WHERE connection_type NOT IN ('mysql', 'database', 'nacos') "
            "ORDER BY connection_type"
        ).fetchall()
        if unknown:
            found = ", ".join(repr(row[0]) for row in unknown)
            raise RuntimeError(f"Cannot copy connection type {found}.")

        # The old parent was a one-time copy and may still have names the wide
        # rows no longer use. Rebuild from the current rows to keep those names
        # available, and refresh both extensions from that same snapshot.
        db.execute("ALTER TABLE duckdb_mcp.connections RENAME TO legacy_connections")
        db.execute("DROP TABLE IF EXISTS duckdb_mcp.module_connections")

    catalog._ensure_connections_table(db)
    if not wide:
        database_settings.ensure_settings_table(db)
        nacos_settings.ensure_settings_tables(db)
        return

    username = "username" if catalog._column_exists("legacy_connections", "username", db=db) else "''"
    db.execute(
        "INSERT INTO duckdb_mcp.connections "
        "(id, name, connection_type, username, password_env, readonly, prod, created_at) "
        "SELECT id, name, CASE WHEN connection_type = 'mysql' THEN 'database' ELSE connection_type END, "
        f"{username}, password_env, readonly, prod, created_at FROM duckdb_mcp.legacy_connections"
    )
    database_settings.migrate_legacy_settings(db)
    nacos_settings.migrate_legacy_settings(db)
    db.execute("DROP TABLE duckdb_mcp.legacy_connections")


def _ensure_proposal_tables(db) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.proposals ("
        "  id TEXT PRIMARY KEY,"
        "  connection_type TEXT NOT NULL,"
        "  token_id TEXT NOT NULL,"
        "  prod_involved BOOLEAN NOT NULL,"
        "  state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',"
        "  reason TEXT,"
        "  created_at TIMESTAMP NOT NULL DEFAULT now(),"
        "  deadline_at TIMESTAMP NOT NULL,"
        "  completed_at TIMESTAMP"
        ")"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.database_scripts ("
        "  proposal_id TEXT PRIMARY KEY,"
        "  sql TEXT NOT NULL,"
        "  executed_sql TEXT"
        ")"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.database_script_connections ("
        "  proposal_id TEXT NOT NULL,"
        "  connection_id TEXT NOT NULL,"
        "  PRIMARY KEY (proposal_id, connection_id)"
        ")"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.nacos_proposal_targets ("
        "  proposal_id TEXT PRIMARY KEY,"
        "  connection_id TEXT NOT NULL,"
        "  connection_name TEXT NOT NULL,"
        "  namespace_id TEXT NOT NULL,"
        "  namespace_name TEXT NOT NULL,"
        '  "group" TEXT NOT NULL,'
        "  data_id TEXT NOT NULL"
        ")"
    )
    db.execute(
        f"CREATE TABLE IF NOT EXISTS {_MARKERS} ("
        "  name TEXT PRIMARY KEY,"
        "  applied_at TIMESTAMP NOT NULL DEFAULT now()"
        ")"
    )


def _marker_recorded(db) -> bool:
    return db.execute(
        f"SELECT 1 FROM {_MARKERS} WHERE name = ?", [COPY_MARKER],
    ).fetchone() is not None


def _copy_scripts(db) -> None:
    if not catalog._table_exists(db, "scripts"):
        return
    # A script token can be null. proposals.token_id is NOT NULL, so store ''.
    # Copied scripts have no completion time. The deadline is created_at plus 900 seconds.
    db.execute(
        "INSERT INTO duckdb_mcp.proposals ("
        "  id, connection_type, token_id, prod_involved, state, reason,"
        "  created_at, deadline_at, completed_at"
        ") "
        "SELECT id, 'database', COALESCE(token_id, ''), prod_involved, state, reason,"
        "       created_at, created_at + INTERVAL 900 SECOND, NULL "
        "FROM duckdb_mcp.scripts"
    )
    db.execute(
        "INSERT INTO duckdb_mcp.database_scripts (proposal_id, sql, executed_sql) "
        "SELECT id, sql, executed_sql FROM duckdb_mcp.scripts"
    )
    rows = db.execute("SELECT id, connection_ids FROM duckdb_mcp.scripts").fetchall()
    links = [
        (script_id, connection_id)
        for script_id, raw in rows
        for connection_id in _script_connection_ids(raw)
    ]
    if links:
        db.executemany(
            "INSERT INTO duckdb_mcp.database_script_connections "
            "(proposal_id, connection_id) VALUES (?, ?)",
            links,
        )


def _script_connection_ids(raw: str | None) -> list[str]:
    """Return ids from a JSON list. An empty or unreadable value adds no rows."""
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []
    seen: set[str] = set()
    ids: list[str] = []
    for item in parsed:
        if isinstance(item, str) and item not in seen:
            seen.add(item)
            ids.append(item)
    return ids


def _copy_nacos_proposals(db) -> None:
    if not catalog._table_exists(db, "nacos_proposals"):
        return
    db.execute(
        "INSERT INTO duckdb_mcp.proposals ("
        "  id, connection_type, token_id, prod_involved, state, reason,"
        "  created_at, deadline_at, completed_at"
        ") "
        "SELECT id, 'nacos', token_id, prod_involved, state, reason,"
        "       created_at, deadline_at, completed_at "
        "FROM duckdb_mcp.nacos_proposals"
    )
    db.execute(
        "INSERT INTO duckdb_mcp.nacos_proposal_targets ("
        "  proposal_id, connection_id, connection_name, namespace_id,"
        "  namespace_name, \"group\", data_id"
        ") "
        "SELECT id, connection_id, connection_name, namespace_id,"
        "       namespace_name, \"group\", data_id "
        "FROM duckdb_mcp.nacos_proposals"
    )
