"""Upgrade connections and stage legacy proposals in the open catalog."""

from duckdb_mcp import catalog
from duckdb_mcp.connections.database import scripts
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.nacos import settings as nacos_settings

_MARKERS = "duckdb_mcp.migration_markers"
COPY_MARKER = "copy_connections_and_proposals"
_DATABASE_SCRIPTS_MARKER = "serve_database_proposals"


def migrate_open_catalog() -> None:
    """Migrate connection settings and stage the legacy proposal rows."""
    catalog.transaction(_migrate)


def _migrate(db) -> None:
    _migrate_connections(db)
    _ensure_proposal_tables(db)
    if _marker_recorded(db, COPY_MARKER):
        return
    scripts.copy_legacy(db)
    _copy_nacos_proposals(db)
    db.execute(f"INSERT INTO {_MARKERS} (name) VALUES (?)", [COPY_MARKER])


def initialize_database_proposals() -> None:
    """Refresh the old script snapshot once, then recover on subsequent starts."""
    def initialize(db):
        first_start = not _marker_recorded(db, _DATABASE_SCRIPTS_MARKER)
        if first_start:
            scripts.copy_legacy(db)
            db.execute(f"INSERT INTO {_MARKERS} (name) VALUES (?)", [_DATABASE_SCRIPTS_MARKER])
        scripts.recover(db, after_upgrade=first_start)

    catalog.transaction(initialize)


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
    scripts.ensure_tables(db)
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


def _marker_recorded(db, marker: str) -> bool:
    return db.execute(
        f"SELECT 1 FROM {_MARKERS} WHERE name = ?", [marker],
    ).fetchone() is not None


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
