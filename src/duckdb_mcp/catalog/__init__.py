"""Catalog module — owns the .duckdb file on the `duckdb_mcp` connection."""

import threading
from typing import Literal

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


def rename_token(token_id: str, name: str) -> dict | None:
    """Set the token name and return the row, or None if not found.

    The id, hash, and revocation timestamp stay as they are.
    """
    row = execute(
        "UPDATE duckdb_mcp.tokens "
        "SET name = ? "
        "WHERE id = ? "
        "RETURNING id, name, created_at, last_used_at, revoked_at",
        [name, token_id],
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


def delete_revoked_token(token_id: str) -> Literal["deleted", "active", "missing"]:
    """Permanently delete a revoked token and report the outcome."""
    with _lock:
        db = get_connection()
        deleted = db.execute(
            "DELETE FROM duckdb_mcp.tokens WHERE id = ? AND revoked_at IS NOT NULL RETURNING id",
            [token_id],
        ).fetchone()
        if deleted is not None:
            return "deleted"
        remaining = db.execute(
            "SELECT 1 FROM duckdb_mcp.tokens WHERE id = ?", [token_id]
        ).fetchone()
        return "active" if remaining is not None else "missing"


def validate_bearer_token(token: str) -> str | None:
    """Return the token id when *token* matches a non-revoked token, or None.

    Hashes the token with SHA-256, looks up the hash in ``duckdb_mcp.tokens``
    where ``revoked_at IS NULL``, and updates ``last_used_at`` on success.
    """
    import hashlib

    hash_value = hashlib.sha256(token.encode()).hexdigest()

    row = execute(
        "SELECT id FROM duckdb_mcp.tokens WHERE hash = ? AND revoked_at IS NULL",
        [hash_value],
    ).fetchone()

    if row is None:
        return None

    execute(
        "UPDATE duckdb_mcp.tokens SET last_used_at = now() WHERE id = ?",
        [row[0]],
    )
    return row[0]


# ---------------------------------------------------------------------------
# Plain-identifier validation
# ---------------------------------------------------------------------------


def is_plain_identifier(s: str) -> bool:
    """Return True when *s* matches ``[a-zA-Z_][a-zA-Z0-9_]*``."""
    if not s:
        return False
    if not (s[0].isalpha() or s[0] == "_"):
        return False
    return all(c.isalnum() or c == "_" for c in s)


# ---------------------------------------------------------------------------
# Connections CRUD
# ---------------------------------------------------------------------------


def ensure_connections_table() -> None:
    """Create the connections table if it does not exist."""
    execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.connections ("
        "  id TEXT PRIMARY KEY,"
        "  name TEXT NOT NULL UNIQUE,"
        "  username TEXT NOT NULL DEFAULT '',"
        "  host TEXT NOT NULL,"
        "  port INTEGER NOT NULL DEFAULT 3306,"
        "  password_env TEXT NOT NULL,"
        "  allowed_databases TEXT NOT NULL,"
        "  readonly BOOLEAN NOT NULL DEFAULT false,"
        "  prod BOOLEAN NOT NULL DEFAULT false,"
        "  connection_type TEXT NOT NULL DEFAULT 'mysql',"
        "  created_at TIMESTAMP NOT NULL DEFAULT now()"
        ")"
    )
    # Migration for existing tables from #3 that lack the username column.
    col_exists = execute(
        "SELECT COUNT(*) FROM information_schema.columns "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name = 'connections' "
        "AND column_name = 'username'"
    ).fetchone()[0] > 0

    if not col_exists:
        execute(
            "ALTER TABLE duckdb_mcp.connections "
            "ADD COLUMN username TEXT NOT NULL DEFAULT ''"
        )


def _row_to_connection(row) -> dict:
    """Convert a DuckDB row tuple into a connection dict."""
    import json

    allowed = json.loads(row[6])
    return {
        "id": row[0],
        "name": row[1],
        "username": row[2],
        "host": row[3],
        "port": row[4],
        "password_env": row[5],
        "allowed_databases": allowed,
        "default_schema": allowed[0],
        "readonly": row[7],
        "prod": row[8],
        "connection_type": row[9],
        "created_at": row[10],
    }


def create_connection(
    name: str,
    host: str,
    port: int,
    password_env: str,
    allowed_databases: list[str],
    username: str = "",
    readonly: bool = False,
    prod: bool = False,
) -> dict:
    """Insert a new connection row and return it."""
    import json
    import uuid

    conn_id = str(uuid.uuid4())
    allowed_json = json.dumps(allowed_databases)

    execute(
        "INSERT INTO duckdb_mcp.connections "
        "(id, name, username, host, port, password_env, allowed_databases, readonly, prod) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [conn_id, name, username, host, port, password_env, allowed_json, readonly, prod],
    )

    row = execute(
        "SELECT id, name, username, host, port, password_env, allowed_databases, "
        "readonly, prod, connection_type, created_at "
        "FROM duckdb_mcp.connections WHERE id = ?",
        [conn_id],
    ).fetchone()

    return _row_to_connection(row)


def list_connections() -> list[dict]:
    """Return all connection rows ordered by created_at DESC."""
    rows = execute(
        "SELECT id, name, username, host, port, password_env, allowed_databases, "
        "readonly, prod, connection_type, created_at "
        "FROM duckdb_mcp.connections ORDER BY created_at DESC"
    ).fetchall()

    return [_row_to_connection(row) for row in rows]


def get_connection_by_id(conn_id: str) -> dict | None:
    """Return a single connection by id, or None."""
    row = execute(
        "SELECT id, name, username, host, port, password_env, allowed_databases, "
        "readonly, prod, connection_type, created_at "
        "FROM duckdb_mcp.connections WHERE id = ?",
        [conn_id],
    ).fetchone()

    if row is None:
        return None

    return _row_to_connection(row)


def update_connection(
    conn_id: str,
    name: str | None = None,
    username: str | None = None,
    host: str | None = None,
    port: int | None = None,
    password_env: str | None = None,
    allowed_databases: list[str] | None = None,
    readonly: bool | None = None,
    prod: bool | None = None,
) -> dict | None:
    """Update fields on an existing connection. Returns the updated row or None."""
    import json

    sets: list[str] = []
    params: list = []

    if name is not None:
        sets.append("name = ?")
        params.append(name)
    if username is not None:
        sets.append("username = ?")
        params.append(username)
    if host is not None:
        sets.append("host = ?")
        params.append(host)
    if port is not None:
        sets.append("port = ?")
        params.append(port)
    if password_env is not None:
        sets.append("password_env = ?")
        params.append(password_env)
    if allowed_databases is not None:
        sets.append("allowed_databases = ?")
        params.append(json.dumps(allowed_databases))
    if readonly is not None:
        sets.append("readonly = ?")
        params.append(readonly)
    if prod is not None:
        sets.append("prod = ?")
        params.append(prod)

    if not sets:
        return get_connection_by_id(conn_id)

    params.append(conn_id)

    row = execute(
        f"UPDATE duckdb_mcp.connections SET {', '.join(sets)} WHERE id = ? "
        "RETURNING id, name, username, host, port, password_env, allowed_databases, "
        "readonly, prod, connection_type, created_at",
        params,
    ).fetchone()

    if row is None:
        return None

    return _row_to_connection(row)


# ---------------------------------------------------------------------------
# Scripts CRUD
# ---------------------------------------------------------------------------


def ensure_scripts_table() -> None:
    """Create the scripts table if it does not exist."""
    execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.scripts ("
        "  id TEXT PRIMARY KEY,"
        "  connection_ids TEXT NOT NULL,"
        "  sql TEXT NOT NULL,"
        "  state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',"
        "  reason TEXT,"
        "  executed_sql TEXT,"
        "  prod_involved BOOLEAN NOT NULL DEFAULT false,"
        "  token_id TEXT,"
        "  created_at TIMESTAMP NOT NULL DEFAULT now()"
        ")"
    )
    # Migration for existing tables from #9 that lack the token_id column.
    col_exists = execute(
        "SELECT COUNT(*) FROM information_schema.columns "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name = 'scripts' "
        "AND column_name = 'token_id'"
    ).fetchone()[0] > 0

    if not col_exists:
        execute(
            "ALTER TABLE duckdb_mcp.scripts "
            "ADD COLUMN token_id TEXT"
        )


def create_script(connection_ids: list[str], sql: str, prod_involved: bool, token_id: str | None = None) -> dict:
    """Insert a new script row and return id, state, created_at."""
    import json
    import uuid

    script_id = str(uuid.uuid4())
    conn_ids_json = json.dumps(connection_ids)

    execute(
        "INSERT INTO duckdb_mcp.scripts (id, connection_ids, sql, prod_involved, token_id) "
        "VALUES (?, ?, ?, ?, ?)",
        [script_id, conn_ids_json, sql, prod_involved, token_id],
    )

    row = execute(
        "SELECT id, state, created_at FROM duckdb_mcp.scripts WHERE id = ?",
        [script_id],
    ).fetchone()

    return {
        "id": row[0],
        "state": row[1],
        "created_at": row[2],
    }


def list_scripts() -> list[dict]:
    """Return all script rows ordered by created_at DESC."""
    rows = execute(
        "SELECT id, connection_ids, sql, state, reason, executed_sql, "
        "prod_involved, created_at "
        "FROM duckdb_mcp.scripts ORDER BY created_at DESC"
    ).fetchall()

    import json

    return [
        {
            "id": row[0],
            "connection_ids": json.loads(row[1]),
            "sql": row[2],
            "state": row[3],
            "reason": row[4],
            "executed_sql": row[5],
            "prod_involved": row[6],
            "created_at": row[7],
        }
        for row in rows
    ]


def get_script(script_id: str) -> dict | None:
    """Return a single script by id, or None."""
    import json

    row = execute(
        "SELECT id, connection_ids, sql, state, reason, executed_sql, "
        "prod_involved, created_at "
        "FROM duckdb_mcp.scripts WHERE id = ?",
        [script_id],
    ).fetchone()

    if row is None:
        return None

    return {
        "id": row[0],
        "connection_ids": json.loads(row[1]),
        "sql": row[2],
        "state": row[3],
        "reason": row[4],
        "executed_sql": row[5],
        "prod_involved": row[6],
        "created_at": row[7],
    }


def update_script_state(script_id: str, state: str, **kwargs) -> dict | None:
    """Update a script's state and optional fields. Returns the updated row or None."""
    import json

    sets = ["state = ?"]
    params = [state]

    for key in ("reason", "executed_sql"):
        if key in kwargs and kwargs[key] is not None:
            sets.append(f"{key} = ?")
            params.append(kwargs[key])

    params.append(script_id)

    row = execute(
        f"UPDATE duckdb_mcp.scripts SET {', '.join(sets)} WHERE id = ? "
        "RETURNING id, connection_ids, sql, state, reason, executed_sql, "
        "prod_involved, created_at",
        params,
    ).fetchone()

    if row is None:
        return None

    return {
        "id": row[0],
        "connection_ids": json.loads(row[1]),
        "sql": row[2],
        "state": row[3],
        "reason": row[4],
        "executed_sql": row[5],
        "prod_involved": row[6],
        "created_at": row[7],
    }


def expire_scripts_for_token(token_id: str) -> list[str]:
    """Set all WAIT_FOR_APPROVAL scripts for *token_id* to EXPIRED.

    Returns the list of script ids that were expired.
    """
    rows = execute(
        "UPDATE duckdb_mcp.scripts SET state = 'EXPIRED' "
        "WHERE state = 'WAIT_FOR_APPROVAL' AND token_id = ? "
        "RETURNING id",
        [token_id],
    ).fetchall()
    return [row[0] for row in rows]


def expire_all_waiting_scripts() -> None:
    """Set all WAIT_FOR_APPROVAL scripts to EXPIRED (for startup)."""
    execute(
        "UPDATE duckdb_mcp.scripts SET state = 'EXPIRED' "
        "WHERE state = 'WAIT_FOR_APPROVAL'"
    )
