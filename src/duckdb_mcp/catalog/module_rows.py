"""Copy the current catalog rows into the module tables once.

The open catalog is the only input. Startup calls this after the existing
recovery so the copy matches those rows. Later tickets switch readers.
"""

import json

from duckdb_mcp import catalog

# #27 replaces duckdb_mcp.connections with this shared row.
MODULE_CONNECTIONS = "duckdb_mcp.module_connections"

_MARKERS = "duckdb_mcp.migration_markers"
COPY_MARKER = "copy_connections_and_proposals"
_NACOS_CONNECTIONS_MARKER = "serve_nacos_connections"


def migrate_open_catalog() -> None:
    """Copy connections and proposals from the open catalog, once.

    There is no profile name and no catalog path. The marker is written in
    the same transaction as the rows, so a crash leaves the next startup
    able to copy again and a second startup does not insert duplicates.
    """
    catalog.transaction(_copy_once)


def _copy_once(db) -> None:
    _ensure_module_tables(db)
    if _marker_recorded(db):
        return
    _copy_connections(db)
    _copy_scripts(db)
    _copy_nacos_proposals(db)
    db.execute(f"INSERT INTO {_MARKERS} (name) VALUES (?)", [COPY_MARKER])


def migrate_nacos_connections() -> None:
    """Bring the Nacos module rows up to date before they become authoritative."""
    def refresh(db):
        if _marker_recorded(db, _NACOS_CONNECTIONS_MARKER):
            return
        # Between the initial copy and this switch, Nacos saves only wrote the
        # wide row. Recopy those settings without touching namespace selections.
        db.execute("DELETE FROM duckdb_mcp.nacos_connections")
        db.execute(f"DELETE FROM {MODULE_CONNECTIONS} WHERE connection_type = 'nacos'")
        _copy_nacos_connections(db)
        db.execute(f"INSERT INTO {_MARKERS} (name) VALUES (?)", [_NACOS_CONNECTIONS_MARKER])

    catalog.transaction(refresh)


def _ensure_module_tables(db) -> None:
    db.execute(
        f"CREATE TABLE IF NOT EXISTS {MODULE_CONNECTIONS} ("
        "  id TEXT PRIMARY KEY,"
        "  name TEXT NOT NULL UNIQUE,"
        "  connection_type TEXT NOT NULL,"
        "  username TEXT NOT NULL DEFAULT '',"
        "  password_env TEXT,"
        "  readonly BOOLEAN NOT NULL DEFAULT false,"
        "  prod BOOLEAN NOT NULL DEFAULT false,"
        "  created_at TIMESTAMP NOT NULL DEFAULT now()"
        ")"
    )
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
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.database_connections ("
        "  connection_id TEXT PRIMARY KEY,"
        "  engine TEXT NOT NULL,"
        "  host TEXT NOT NULL,"
        "  port INTEGER NOT NULL,"
        "  allowed_databases TEXT NOT NULL,"
        "  default_schema TEXT NOT NULL"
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
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.nacos_connections ("
        "  connection_id TEXT PRIMARY KEY,"
        "  endpoint TEXT NOT NULL,"
        "  endpoint_revision TEXT NOT NULL"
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


def _marker_recorded(db, marker: str = COPY_MARKER) -> bool:
    return db.execute(
        f"SELECT 1 FROM {_MARKERS} WHERE name = ?", [marker],
    ).fetchone() is not None


def _copy_connections(db) -> None:
    if not catalog._table_exists(db, "connections"):
        return
    unknown = db.execute(
        "SELECT DISTINCT connection_type FROM duckdb_mcp.connections "
        "WHERE connection_type NOT IN ('mysql', 'database', 'nacos') "
        "ORDER BY connection_type"
    ).fetchall()
    if unknown:
        found = ", ".join(repr(row[0]) for row in unknown)
        raise RuntimeError(f"Cannot copy connection type {found}.")

    db.execute(
        f"INSERT INTO {MODULE_CONNECTIONS} ("
        "  id, name, connection_type, username, password_env, readonly, prod, created_at"
        ") "
        "SELECT id, name, 'database', username, password_env, readonly, prod, created_at "
        "FROM duckdb_mcp.connections "
        "WHERE connection_type IN ('mysql', 'database')"
    )
    db.execute(
        "INSERT INTO duckdb_mcp.database_connections ("
        "  connection_id, engine, host, port, allowed_databases, default_schema"
        ") "
        "SELECT id, 'mysql', host, port, allowed_databases, default_schema "
        "FROM duckdb_mcp.connections "
        "WHERE connection_type IN ('mysql', 'database')"
    )
    _copy_nacos_connections(db)


def _copy_nacos_connections(db) -> None:
    db.execute(
        f"INSERT INTO {MODULE_CONNECTIONS} ("
        "  id, name, connection_type, username, password_env, readonly, prod, created_at"
        ") "
        "SELECT id, name, 'nacos', username, password_env, readonly, prod, created_at "
        "FROM duckdb_mcp.connections "
        "WHERE connection_type = 'nacos'"
    )
    db.execute(
        "INSERT INTO duckdb_mcp.nacos_connections ("
        "  connection_id, endpoint, endpoint_revision"
        ") "
        "SELECT id, endpoint, endpoint_revision "
        "FROM duckdb_mcp.connections "
        "WHERE connection_type = 'nacos'"
    )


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
