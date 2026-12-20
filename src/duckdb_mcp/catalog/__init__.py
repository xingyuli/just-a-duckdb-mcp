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


def ensure_tokens_table() -> None:
    """Create the tokens table if it does not exist."""
    execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.tokens ("
        "  id TEXT PRIMARY KEY,"
        "  name TEXT NOT NULL,"
        "  hash TEXT NOT NULL,"
        "  created_at TIMESTAMP NOT NULL DEFAULT now(),"
        "  last_used_at TIMESTAMP,"
        "  revoked_at TIMESTAMP"
        ")"
    )


def create_token(name: str) -> dict:
    """Create a token row and return id, name, secret, created_at."""
    import hashlib
    import secrets
    import uuid

    token_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(32)
    hash_value = hashlib.sha256(secret.encode()).hexdigest()

    execute(
        "INSERT INTO duckdb_mcp.tokens (id, name, hash) VALUES (?, ?, ?)",
        [token_id, name, hash_value],
    )

    row = execute(
        "SELECT created_at FROM duckdb_mcp.tokens WHERE id = ?",
        [token_id],
    ).fetchone()

    return {
        "id": token_id,
        "name": name,
        "secret": secret,
        "created_at": row[0],
    }


def list_tokens() -> list[dict]:
    """Return all token rows without hash or secret."""
    rows = execute(
        "SELECT id, name, created_at, last_used_at, revoked_at "
        "FROM duckdb_mcp.tokens ORDER BY created_at DESC"
    ).fetchall()

    return [
        {
            "id": row[0],
            "name": row[1],
            "created_at": row[2],
            "last_used_at": row[3],
            "revoked_at": row[4],
        }
        for row in rows
    ]


def revoke_token(token_id: str) -> dict | None:
    """Set revoked_at = now() and return the token row, or None if not found."""
    row = execute(
        "UPDATE duckdb_mcp.tokens "
        "SET revoked_at = now() "
        "WHERE id = ? "
        "RETURNING id, name, created_at, last_used_at, revoked_at",
        [token_id],
    ).fetchone()

    if row is None:
        return None

    return {
        "id": row[0],
        "name": row[1],
        "created_at": row[2],
        "last_used_at": row[3],
        "revoked_at": row[4],
    }