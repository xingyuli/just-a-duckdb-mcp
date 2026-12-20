"""Catalog module — owns the .duckdb file on the `duckdb_mcp` connection."""

import threading

import duckdb

_conn: duckdb.DuckDBPyConnection | None = None
_lock = threading.Lock()


def init(path: str) -> duckdb.DuckDBPyConnection:
    """Open the catalog file once.

    The connection is kept as a module-level singleton. The caller is
    expected to call this exactly once at startup.
    """
    global _conn
    with _lock:
        _conn = duckdb.connect(path)
        return _conn


def get_connection() -> duckdb.DuckDBPyConnection:
    """Return the singleton catalog connection."""
    assert _conn is not None, "catalog not initialised"
    return _conn


def execute(sql: str, params: list | None = None) -> duckdb.DuckDBPyRelation:
    """Run SQL on the catalog connection under the shared lock."""
    with _lock:
        return _conn.execute(sql, params or [])