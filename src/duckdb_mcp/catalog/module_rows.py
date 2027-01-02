"""Initialize the current catalog layout and recover approvals at startup."""

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals
from duckdb_mcp.connections import ConnectionModule, built_in_modules


def initialize_open_catalog(modules: tuple[ConnectionModule, ...] | None = None) -> None:
    """Set up the open catalog and recover approvals before serving requests."""
    catalog.transaction(_require_current_layout)
    catalog.ensure_tokens_table()
    catalog.ensure_projects_table()

    if modules is None:
        modules = built_in_modules()
    catalog.transaction(lambda db: _initialize(db, modules))


def _initialize(db, modules: tuple[ConnectionModule, ...]) -> None:
    catalog._ensure_connections_table(db)
    proposals.ensure_table(db)
    for module in modules:
        module.ensure_tables(db)
    for module in modules:
        module.proposal_store.recover(db)


def _require_current_layout(db) -> None:
    legacy_table = db.execute("""
        SELECT 1 FROM information_schema.tables
        WHERE table_catalog = 'duckdb_mcp' AND table_schema = 'main'
          AND table_name IN ('scripts', 'nacos_proposals', 'module_connections', 'legacy_connections')
        LIMIT 1
    """).fetchone()
    if legacy_table is not None or catalog._column_exists("connections", "host", db=db):
        raise RuntimeError("Legacy catalog layout. Upgrade it with commit 1546800 before opening it.")
