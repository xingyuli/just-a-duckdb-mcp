"""Catalog module — owns the .duckdb file on the `duckdb_mcp` connection."""

import threading

import duckdb

_conn: duckdb.DuckDBPyConnection | None = None
_lock = threading.Lock()

CATALOG_DB_NAME = "duckdb_mcp"


def _is_attached(conn: duckdb.DuckDBPyConnection, name: str) -> bool:
    """Check whether a database with *name* is already attached."""
    rows = conn.execute("PRAGMA database_list").fetchall()
    return any(row[1] == name for row in rows)


def init(path: str) -> duckdb.DuckDBPyConnection:
    """Open the catalog file once.

    Opens an in-memory DuckDB connection and ATTACHes the catalog file
    under the internal name ``duckdb_mcp``.  The ATTACH is idempotent —
    if the database is already attached (e.g. because the caller
    re-initialised), it is not re-attached.

    The connection is kept as a module-level singleton. The caller is
    expected to call this exactly once at startup.
    """
    global _conn
    with _lock:
        _conn = duckdb.connect(":memory:")
        if not _is_attached(_conn, CATALOG_DB_NAME):
            _conn.execute(f"ATTACH '{path}' AS {CATALOG_DB_NAME}")
        return _conn


def get_connection() -> duckdb.DuckDBPyConnection:
    """Return the singleton catalog connection (in-memory)."""
    assert _conn is not None, "catalog not initialised"
    return _conn


def execute(sql: str, params: list | None = None) -> duckdb.DuckDBPyRelation:
    """Run SQL on the catalog connection under the shared lock."""
    with _lock:
        return _conn.execute(sql, params or [])