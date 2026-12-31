"""Catalog module — owns the .duckdb file on the `duckdb_mcp` connection."""

import re
import threading
import uuid
from typing import Literal

import duckdb

_TOKEN_NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")


class CatalogError(Exception):
    """A catalog rule rejected the change."""

    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code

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


def transaction(fn):
    """Run *fn* in one catalog transaction while holding the catalog lock.

    *fn* receives the DuckDB connection. It must use that connection and
    must not take the catalog lock. The transaction commits when *fn*
    returns and rolls back when *fn* raises.
    """
    with _lock:
        db = get_connection()
        db.execute("BEGIN TRANSACTION")
        try:
            result = fn(db)
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        return result


def _column_exists(
    table: str, column: str, *, db: duckdb.DuckDBPyConnection | None = None
) -> bool:
    """Return whether *column* is present on a catalog table."""
    run = execute if db is None else db.execute
    count = run(
        "SELECT COUNT(*) FROM information_schema.columns "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name = ? "
        "AND column_name = ?",
        [table, column],
    ).fetchone()[0]
    return count > 0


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
    if not _column_exists("tokens", "project_id"):
        execute("ALTER TABLE duckdb_mcp.tokens ADD COLUMN project_id TEXT")


def ensure_projects_table() -> None:
    """Create the projects table if it does not exist."""
    execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.projects ("
        "  id TEXT PRIMARY KEY,"
        "  path TEXT NOT NULL UNIQUE,"
        "  created_at TIMESTAMP NOT NULL DEFAULT now()"
        ")"
    )


def _token_name(name: str) -> str:
    """Return the stored stem, or reject a name that cannot be an id."""
    name = name.strip().lower()
    if not name:
        raise CatalogError("Token name is required.")
    if not _TOKEN_NAME.match(name) or name.endswith("-g") or name.endswith("-p"):
        raise CatalogError(
            "Token name must be a lowercase slug of at most 31 characters, "
            "starting with a letter, and must not end in -g or -p."
        )
    return name


def _public_token_id(name: str, project_id: str | None) -> str:
    """Build the public id for a stem and optional project."""
    if project_id is None:
        return f"{name}-g"
    return f"{name}-p-{project_id}"


def _normalize_path(path: str) -> str:
    """Trim a project path and require a leading slash."""
    path = path.strip()
    if not path.startswith("/"):
        raise CatalogError("Path must start with /.")
    return path


def _token_dict(row) -> dict:
    """Map a joined token row to the public fields."""
    return {
        "id": row[0],
        "name": row[1],
        "project_id": row[2],
        "project_path": row[3],
        "created_at": row[4],
        "last_used_at": row[5],
        "revoked_at": row[6],
    }


def _fetch_token(token_id: str) -> dict | None:
    """Return one token with its project path, or None."""
    ensure_tokens_table()
    ensure_projects_table()
    row = execute(
        "SELECT t.id, t.name, t.project_id, p.path, t.created_at, "
        "t.last_used_at, t.revoked_at "
        "FROM duckdb_mcp.tokens t "
        "LEFT JOIN duckdb_mcp.projects p ON p.id = t.project_id "
        "WHERE t.id = ?",
        [token_id],
    ).fetchone()
    if row is None:
        return None
    return _token_dict(row)


def create_token(name: str, project_id: str | None = None) -> dict:
    """Create a general or project token and return it with the secret."""
    import hashlib
    import secrets

    ensure_tokens_table()
    ensure_projects_table()
    name = _token_name(name)
    if project_id == "":
        project_id = None

    with _lock:
        db = get_connection()
        if project_id is not None:
            found = db.execute(
                "SELECT 1 FROM duckdb_mcp.projects WHERE id = ?",
                [project_id],
            ).fetchone()
            if found is None:
                raise CatalogError("Project not found.", 404)
        token_id = _public_token_id(name, project_id)
        taken = db.execute(
            "SELECT 1 FROM duckdb_mcp.tokens WHERE id = ?",
            [token_id],
        ).fetchone()
        if taken is not None:
            raise CatalogError("A token with this id already exists.", 409)
        secret = secrets.token_urlsafe(32)
        hash_value = hashlib.sha256(secret.encode()).hexdigest()
        db.execute(
            "INSERT INTO duckdb_mcp.tokens (id, name, hash, project_id) "
            "VALUES (?, ?, ?, ?)",
            [token_id, name, hash_value, project_id],
        )

    row = _fetch_token(token_id)
    assert row is not None
    row["secret"] = secret
    return row


def list_tokens() -> list[dict]:
    """Return all token rows without hash or secret."""
    ensure_tokens_table()
    ensure_projects_table()
    rows = execute(
        "SELECT t.id, t.name, t.project_id, p.path, t.created_at, "
        "t.last_used_at, t.revoked_at "
        "FROM duckdb_mcp.tokens t "
        "LEFT JOIN duckdb_mcp.projects p ON p.id = t.project_id "
        "ORDER BY t.created_at DESC"
    ).fetchall()
    return [_token_dict(row) for row in rows]


def _table_exists(db: duckdb.DuckDBPyConnection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name = ?",
        [table],
    ).fetchone() is not None


def rename_token(token_id: str, name: str) -> dict | None:
    """Rename a token, moving its public id when the new id is free.

    Rewrites ``scripts.token_id`` in the same change. A conflict leaves
    every row as it was. Returns None when the token does not exist.
    """
    ensure_tokens_table()
    ensure_projects_table()
    name = _token_name(name)
    with _lock:
        db = get_connection()
        current = db.execute(
            "SELECT project_id FROM duckdb_mcp.tokens WHERE id = ?",
            [token_id],
        ).fetchone()
        if current is None:
            return None
        new_id = _public_token_id(name, current[0])
        if new_id != token_id:
            taken = db.execute(
                "SELECT 1 FROM duckdb_mcp.tokens WHERE id = ?",
                [new_id],
            ).fetchone()
            if taken is not None:
                raise CatalogError("A token with this id already exists.", 409)
        db.execute("BEGIN TRANSACTION")
        try:
            db.execute(
                "UPDATE duckdb_mcp.tokens SET id = ?, name = ? WHERE id = ?",
                [new_id, name, token_id],
            )
            if _table_exists(db, "scripts"):
                db.execute(
                    "UPDATE duckdb_mcp.scripts SET token_id = ? WHERE token_id = ?",
                    [new_id, token_id],
                )
            if _table_exists(db, "nacos_proposals"):
                db.execute(
                    "UPDATE duckdb_mcp.nacos_proposals SET token_id = ? "
                    "WHERE token_id = ? AND state = 'WAIT_FOR_APPROVAL'",
                    [new_id, token_id],
                )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    return _fetch_token(new_id)


def revoke_token(token_id: str) -> dict | None:
    """Set revoked_at = now() and return the token row, or None if not found."""
    ensure_tokens_table()
    ensure_projects_table()
    with _lock:
        db = get_connection()
        db.execute("BEGIN TRANSACTION")
        try:
            row = db.execute(
                "UPDATE duckdb_mcp.tokens SET revoked_at = now() WHERE id = ? RETURNING id",
                [token_id],
            ).fetchone()
            if row is not None and _table_exists(db, "nacos_proposals"):
                db.execute(
                    "UPDATE duckdb_mcp.nacos_proposals "
                    "SET state = 'EXPIRED', reason = 'TOKEN_REVOKED', completed_at = now() "
                    "WHERE token_id = ? AND state = 'WAIT_FOR_APPROVAL'",
                    [token_id],
                )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    if row is None:
        return None
    return _fetch_token(token_id)


def _project_dict(row) -> dict:
    return {
        "id": row[0],
        "path": row[1],
        "token_count": row[2],
        "created_at": row[3],
    }


def _fetch_project(project_id: str) -> dict | None:
    row = execute(
        "SELECT p.id, p.path, "
        "(SELECT COUNT(*) FROM duckdb_mcp.tokens t WHERE t.project_id = p.id), "
        "p.created_at "
        "FROM duckdb_mcp.projects p WHERE p.id = ?",
        [project_id],
    ).fetchone()
    if row is None:
        return None
    return _project_dict(row)


def list_projects() -> list[dict]:
    """Return every project with how many tokens name it."""
    ensure_projects_table()
    ensure_tokens_table()
    rows = execute(
        "SELECT p.id, p.path, "
        "(SELECT COUNT(*) FROM duckdb_mcp.tokens t WHERE t.project_id = p.id), "
        "p.created_at "
        "FROM duckdb_mcp.projects p ORDER BY p.created_at DESC"
    ).fetchall()
    return [_project_dict(row) for row in rows]


def create_project(path: str) -> dict:
    """Record a project path and assign a 6-character id."""
    import secrets
    import string

    ensure_projects_table()
    path = _normalize_path(path)
    alphabet = string.ascii_lowercase + string.digits
    with _lock:
        db = get_connection()
        taken = db.execute(
            "SELECT 1 FROM duckdb_mcp.projects WHERE path = ?",
            [path],
        ).fetchone()
        if taken is not None:
            raise CatalogError("A project with this path already exists.", 409)
        project_id = None
        for _ in range(20):
            candidate = "".join(secrets.choice(alphabet) for _ in range(6))
            exists = db.execute(
                "SELECT 1 FROM duckdb_mcp.projects WHERE id = ?",
                [candidate],
            ).fetchone()
            if exists is None:
                project_id = candidate
                break
        if project_id is None:
            raise CatalogError("Could not assign a project id.", 500)
        db.execute(
            "INSERT INTO duckdb_mcp.projects (id, path) VALUES (?, ?)",
            [project_id, path],
        )
    row = _fetch_project(project_id)
    assert row is not None
    return row


def update_project_path(project_id: str, path: str) -> dict | None:
    """Replace a project's reminder path. The id stays. None if missing."""
    ensure_projects_table()
    path = _normalize_path(path)
    with _lock:
        db = get_connection()
        current = db.execute(
            "SELECT 1 FROM duckdb_mcp.projects WHERE id = ?",
            [project_id],
        ).fetchone()
        if current is None:
            return None
        other = db.execute(
            "SELECT 1 FROM duckdb_mcp.projects WHERE path = ? AND id <> ?",
            [path, project_id],
        ).fetchone()
        if other is not None:
            raise CatalogError("A project with this path already exists.", 409)
        db.execute(
            "UPDATE duckdb_mcp.projects SET path = ? WHERE id = ?",
            [path, project_id],
        )
    return _fetch_project(project_id)


def delete_project(project_id: str) -> Literal["deleted", "has_tokens", "missing"]:
    """Delete a project that no token names."""
    ensure_projects_table()
    ensure_tokens_table()
    with _lock:
        db = get_connection()
        current = db.execute(
            "SELECT 1 FROM duckdb_mcp.projects WHERE id = ?",
            [project_id],
        ).fetchone()
        if current is None:
            return "missing"
        count = db.execute(
            "SELECT COUNT(*) FROM duckdb_mcp.tokens WHERE project_id = ?",
            [project_id],
        ).fetchone()[0]
        if count:
            return "has_tokens"
        db.execute("DELETE FROM duckdb_mcp.projects WHERE id = ?", [project_id])
        return "deleted"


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


def _migrate_default_schema() -> None:
    """Backfill the explicit default once from catalogs that stored it first."""
    with _lock:
        db = get_connection()
        if _column_exists("connections", "default_schema", db=db):
            return

        db.execute("BEGIN TRANSACTION")
        try:
            db.execute("ALTER TABLE duckdb_mcp.connections ADD COLUMN default_schema TEXT")
            db.execute(
                "UPDATE duckdb_mcp.connections "
                "SET default_schema = json_extract_string(allowed_databases, '$[0]') "
                "WHERE connection_type IN ('mysql', 'database')"
            )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise


def ensure_connections_table() -> None:
    """Create the connections table if it does not exist."""
    execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.connections ("
        "  id TEXT PRIMARY KEY,"
        "  name TEXT NOT NULL UNIQUE,"
        "  username TEXT NOT NULL DEFAULT '',"
        "  host TEXT,"
        "  port INTEGER DEFAULT 3306,"
        "  password_env TEXT NOT NULL,"
        "  allowed_databases TEXT,"
        "  default_schema TEXT,"
        "  readonly BOOLEAN NOT NULL DEFAULT false,"
        "  prod BOOLEAN NOT NULL DEFAULT false,"
        "  connection_type TEXT NOT NULL DEFAULT 'mysql',"
        "  endpoint TEXT,"
        "  endpoint_revision TEXT,"
        "  created_at TIMESTAMP NOT NULL DEFAULT now()"
        ")"
    )
    if not _column_exists("connections", "username"):
        execute(
            "ALTER TABLE duckdb_mcp.connections "
            "ADD COLUMN username TEXT NOT NULL DEFAULT ''"
        )
    if not _column_exists("connections", "endpoint"):
        execute("ALTER TABLE duckdb_mcp.connections ADD COLUMN endpoint TEXT")
    if not _column_exists("connections", "endpoint_revision"):
        execute("ALTER TABLE duckdb_mcp.connections ADD COLUMN endpoint_revision TEXT")
    _migrate_default_schema()
    for (column,) in execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_catalog = 'duckdb_mcp' AND table_name = 'connections' "
        "AND column_name IN ('host', 'port', 'allowed_databases') AND is_nullable = 'NO'"
    ).fetchall():
        execute(f"ALTER TABLE duckdb_mcp.connections ALTER COLUMN {column} DROP NOT NULL")
    execute(
        "CREATE TABLE IF NOT EXISTS duckdb_mcp.nacos_namespace_selections ("
        "  connection_id TEXT NOT NULL,"
        "  namespace_id TEXT NOT NULL,"
        "  namespace_name TEXT NOT NULL,"
        "  selection_id TEXT NOT NULL,"
        "  PRIMARY KEY (connection_id, namespace_id)"
        ")"
    )


_CONNECTION_SELECT = """
    SELECT id, name, username, host, port, password_env, allowed_databases,
           readonly, prod, connection_type, created_at, default_schema, endpoint, endpoint_revision,
           (
               SELECT list(struct_pack(
                   namespace_id := n.namespace_id,
                   namespace_name := n.namespace_name,
                   selection_id := n.selection_id
               ) ORDER BY n.namespace_id)
               FROM duckdb_mcp.nacos_namespace_selections n
               WHERE n.connection_id = c.id
           )
    FROM duckdb_mcp.connections c
"""


def _row_to_connection(row) -> dict:
    """Convert a DuckDB row tuple into a connection dict."""
    import json

    if row[9] == "nacos":
        return {
            "id": row[0],
            "name": row[1],
            "username": row[2],
            "password_env": row[5],
            "readonly": row[7],
            "prod": row[8],
            "connection_type": row[9],
            "created_at": row[10],
            "endpoint": row[12],
            "endpoint_revision": row[13],
            "allowed_namespaces": row[14] or [],
        }

    return {
        "id": row[0],
        "name": row[1],
        "username": row[2],
        "host": row[3],
        "port": row[4],
        "password_env": row[5],
        "allowed_databases": sorted(json.loads(row[6])),
        "default_schema": row[11],
        "readonly": row[7],
        "prod": row[8],
        "connection_type": row[9],
        "created_at": row[10],
    }


def connection_type(connection: dict) -> str:
    """Resolve the connection package for a catalog row."""
    stored_type = connection["connection_type"]
    return "database" if stored_type == "mysql" else stored_type


def create_connection(
    name: str,
    host: str,
    port: int,
    password_env: str,
    allowed_databases: list[str],
    username: str = "",
    readonly: bool = False,
    prod: bool = False,
    *,
    default_schema: str,
) -> dict:
    """Insert a new connection row and return it."""
    import json

    conn_id = str(uuid.uuid4())
    allowed_json = json.dumps(allowed_databases)

    execute(
        "INSERT INTO duckdb_mcp.connections "
        "(id, name, username, host, port, password_env, allowed_databases, default_schema, readonly, prod) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [conn_id, name, username, host, port, password_env, allowed_json, default_schema, readonly, prod],
    )

    connection = get_connection_by_id(conn_id)
    assert connection is not None
    return connection


def list_connections() -> list[dict]:
    """Return all connection rows ordered by created_at DESC."""
    with _lock:
        rows = get_connection().execute(_CONNECTION_SELECT + " ORDER BY created_at DESC").fetchall()
    return [_row_to_connection(row) for row in rows]


def get_connection_by_id(conn_id: str) -> dict | None:
    """Return a single connection by id, or None."""
    with _lock:
        return _get_connection_by_id(get_connection(), conn_id)


def _get_connection_by_id(db: duckdb.DuckDBPyConnection, conn_id: str) -> dict | None:
    row = db.execute(_CONNECTION_SELECT + " WHERE id = ?", [conn_id]).fetchone()
    return _row_to_connection(row) if row is not None else None


def save_nacos_connection(
    name: str,
    endpoint: str,
    username: str,
    password_env: str,
    readonly: bool,
    prod: bool,
    namespaces: dict[str, str],
    *,
    previous: dict | None = None,
) -> dict:
    """Save connection settings and namespace selections as one catalog change."""
    conn_id = previous["id"] if previous else str(uuid.uuid4())
    with _lock:
        db = get_connection()
        current = _get_connection_by_id(db, conn_id)
        if current != previous:
            raise CatalogError("The connection changed. Reload it and try again.", 409)

        endpoint_revision = str(uuid.uuid4())
        selections = {}
        if current:
            if all(current[key] == value for key, value in (
                ("endpoint", endpoint), ("username", username), ("password_env", password_env),
            )):
                endpoint_revision = current["endpoint_revision"]
            if current["endpoint"] == endpoint:
                selections = {row["namespace_id"]: row for row in current["allowed_namespaces"]}

        db.execute("BEGIN TRANSACTION")
        try:
            values = [name, endpoint, username, password_env, readonly, prod, endpoint_revision, conn_id]
            if current is None:
                db.execute(
                    "INSERT INTO duckdb_mcp.connections "
                    "(name, endpoint, username, password_env, readonly, prod, endpoint_revision, id, "
                    "connection_type, port) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'nacos', NULL)",
                    values,
                )
            else:
                db.execute(
                    "UPDATE duckdb_mcp.connections SET name = ?, endpoint = ?, username = ?, "
                    "password_env = ?, readonly = ?, prod = ?, endpoint_revision = ? WHERE id = ?",
                    values,
                )
                db.execute(
                    "DELETE FROM duckdb_mcp.nacos_namespace_selections WHERE connection_id = ?",
                    [conn_id],
                )
            if namespaces:
                db.executemany(
                    "INSERT INTO duckdb_mcp.nacos_namespace_selections VALUES (?, ?, ?, ?)",
                    [
                        (
                            conn_id, namespace_id, namespace_name,
                            selections[namespace_id]["selection_id"]
                            if namespace_id in selections else str(uuid.uuid4()),
                        )
                        for namespace_id, namespace_name in namespaces.items()
                    ],
                )
            saved = _get_connection_by_id(db, conn_id)
            if current and _table_exists(db, "nacos_proposals"):
                db.execute(
                    "UPDATE duckdb_mcp.nacos_proposals AS p "
                    "SET state = 'FAILED', reason = 'TARGET_CHANGED', completed_at = now() "
                    "WHERE p.connection_id = ? AND p.state = 'WAIT_FOR_APPROVAL' "
                    "AND p.deadline_at > now() AND (? OR NOT EXISTS ("
                    "  SELECT 1 FROM duckdb_mcp.nacos_namespace_selections AS n "
                    "  WHERE n.connection_id = p.connection_id AND n.namespace_id = p.namespace_id"
                    "))",
                    [conn_id, readonly or current["endpoint_revision"] != endpoint_revision],
                )
            db.execute("COMMIT")
        except duckdb.ConstraintException:
            db.execute("ROLLBACK")
            raise CatalogError("A connection with this name already exists.") from None
        except Exception:
            db.execute("ROLLBACK")
            raise
        assert saved is not None
        return saved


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
    *,
    default_schema: str | None = None,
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
    if default_schema is not None:
        sets.append("default_schema = ?")
        params.append(default_schema)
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
        "readonly, prod, connection_type, created_at, default_schema",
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
        "prod_involved, token_id, created_at "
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
        "token_id": row[7],
        "created_at": row[8],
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
