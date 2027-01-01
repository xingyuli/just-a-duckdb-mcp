"""Upgrade the open catalog to the connection modules and recover approvals."""

from duckdb_mcp import catalog
from duckdb_mcp.connections import ConnectionModule, built_in_modules
from duckdb_mcp.connections.database import scripts
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.nacos import proposals as nacos_proposals
from duckdb_mcp.connections.nacos import settings as nacos_settings

_MARKERS = "duckdb_mcp.migration_markers"
_CUTOVER_MARKER = "drop_legacy_proposal_tables"
_DATABASE_SCRIPTS_MARKER = "serve_database_proposals"
_NACOS_PROPOSALS_MARKER = "serve_nacos_proposals"


def migrate_open_catalog(modules: tuple[ConnectionModule, ...] | None = None) -> None:
    """Upgrade the catalog and recover approvals after the token table is ready."""
    if modules is None:
        modules = built_in_modules()
    catalog.transaction(lambda db: _migrate(db, modules))


def _migrate(db, modules: tuple[ConnectionModule, ...]) -> None:
    db.execute(
        f"CREATE TABLE IF NOT EXISTS {_MARKERS} ("
        "  name TEXT PRIMARY KEY,"
        "  applied_at TIMESTAMP NOT NULL DEFAULT now()"
        ")"
    )
    has_legacy_catalog = not _marker_recorded(db, _CUTOVER_MARKER)
    if has_legacy_catalog:
        _migrate_connections(db)
        _ensure_proposals_table(db)

    for module in modules:
        module.ensure_tables(db)

    recovered = _finish_legacy_upgrade(db) if has_legacy_catalog else set()
    for module in modules:
        if module.connection_type not in recovered:
            module.recover_approvals(db)


def _finish_legacy_upgrade(db) -> set[str]:
    first_database_start = not _marker_recorded(db, _DATABASE_SCRIPTS_MARKER)
    _drop_legacy_proposal_tables(db, first_database_start=first_database_start)
    db.execute(f"INSERT INTO {_MARKERS} (name) VALUES (?)", [_CUTOVER_MARKER])
    if first_database_start:
        # Unexpired write scripts from the original queue can still be decided.
        scripts.recover(db, after_upgrade=True)
        return {scripts.CONNECTION_TYPE}
    return set()

def _drop_legacy_proposal_tables(db, *, first_database_start: bool) -> None:
    # Each serve marker means its old table stopped receiving updates.
    if catalog._table_exists(db, "scripts"):
        if first_database_start:
            scripts.copy_legacy(db)
        db.execute("DROP TABLE duckdb_mcp.scripts")

    if catalog._table_exists(db, "nacos_proposals"):
        nacos_proposals.repair_legacy_token_attribution(db)
        if not _marker_recorded(db, _NACOS_PROPOSALS_MARKER):
            nacos_proposals.copy_legacy(db)
        db.execute("DROP TABLE duckdb_mcp.nacos_proposals")


def _migrate_connections(db) -> None:
    if not catalog._column_exists("connections", "host", db=db):
        catalog._ensure_connections_table(db)
        return

    unknown = db.execute(
        "SELECT DISTINCT connection_type FROM duckdb_mcp.connections "
        "WHERE connection_type NOT IN ('mysql', 'database', 'nacos') "
        "ORDER BY connection_type"
    ).fetchall()
    if unknown:
        found = ", ".join(repr(row[0]) for row in unknown)
        raise RuntimeError(f"Cannot copy connection type {found}.")

    # Rebuild from the current rows and refresh both historical extensions
    # from the same snapshot so the staging copy cannot reserve old names.
    db.execute("ALTER TABLE duckdb_mcp.connections RENAME TO legacy_connections")
    db.execute("DROP TABLE IF EXISTS duckdb_mcp.module_connections")
    catalog._ensure_connections_table(db)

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


def _ensure_proposals_table(db) -> None:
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


def _marker_recorded(db, marker: str) -> bool:
    return db.execute(
        f"SELECT 1 FROM {_MARKERS} WHERE name = ?", [marker],
    ).fetchone() is not None
