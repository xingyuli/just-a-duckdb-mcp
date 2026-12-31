"""MySQL connection settings and the public MCP resource scope."""

import json
import uuid
from typing import Literal

import duckdb
from pydantic import BaseModel

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows

# Wide-table rows have no engine column. The one-time copy stores this value.
MYSQL_ENGINE = "mysql"

_SAVED_SQL = (
    "SELECT m.id, m.name, m.connection_type, m.username, m.password_env, "
    "m.readonly, m.prod, m.created_at, d.engine, d.host, d.port, "
    "d.allowed_databases, d.default_schema "
    f"FROM {module_rows.MODULE_CONNECTIONS} m "
    "JOIN duckdb_mcp.database_connections d ON d.connection_id = m.id "
    "WHERE m.connection_type = 'database' AND m.id = ?"
)


class CreateConnectionRequest(BaseModel):
    connection_type: Literal["database", "mysql"] = "mysql"
    name: str
    username: str = ""
    host: str
    port: int | None = None
    password_env: str
    allowed_databases: list[str]
    default_schema: str | None = None
    readonly: bool = False
    prod: bool = False


class UpdateConnectionRequest(BaseModel):
    connection_type: Literal["database", "mysql"] | None = None
    name: str | None = None
    username: str | None = None
    host: str | None = None
    port: int | None = None
    password_env: str | None = None
    allowed_databases: list[str] | None = None
    default_schema: str | None = None
    readonly: bool | None = None
    prod: bool | None = None


def _validate_name(name: str) -> None:
    if not catalog.is_plain_identifier(name):
        raise ValueError(
            "Connection name must be a plain identifier: "
            "a letter or underscore, then letters, digits, or underscores."
        )


def create_settings(request: CreateConnectionRequest) -> dict:
    """Prepare the same MySQL settings for Test and Create."""
    _validate_name(request.name)
    host = request.host.strip()
    password_env = request.password_env.strip()
    if not host:
        raise ValueError("host is required.")
    if not password_env:
        raise ValueError("password_env is required.")
    if not request.username.strip():
        raise ValueError("username is required.")
    _validate_allowed_databases(request.allowed_databases, request.default_schema)

    return {
        "name": request.name,
        "host": host,
        "port": request.port if request.port is not None else 3306,
        "password_env": password_env,
        "username": request.username,
        "allowed_databases": request.allowed_databases,
        "default_schema": request.default_schema,
        "readonly": request.readonly,
        "prod": request.prod,
    }


def update_settings(request: UpdateConnectionRequest, existing: dict) -> dict:
    """Prepare the fields supplied by a partial MySQL connection update."""
    fields = request.model_dump(exclude_none=True, exclude={"connection_type"})
    if request.name is not None:
        _validate_name(request.name)
    for field in ("host", "password_env"):
        if field in fields:
            fields[field] = fields[field].strip()
    if request.allowed_databases is not None or request.default_schema is not None:
        names = fields.get("allowed_databases", existing["allowed_databases"])
        default = fields.get("default_schema", existing["default_schema"])
        _validate_allowed_databases(names, default)
    return fields


def _validate_allowed_databases(names: list[str], default_schema: str | None) -> None:
    """Require a distinct set of allowed databases and an explicit default in it."""
    if not names:
        raise ValueError("At least one allowed database is required.")
    seen: set[str] = set()
    for db in names:
        if not catalog.is_plain_identifier(db):
            raise ValueError(
                f"Database name '{db}' must be a plain identifier: "
                "a letter or underscore, then letters, digits, or underscores.",
            )
        if db in seen:
            raise ValueError(
                f"Allowed database '{db}' is repeated.",
            )
        seen.add(db)
    if not isinstance(default_schema, str) or default_schema not in seen:
        raise ValueError("Default must be one of the allowed databases.")


def _saved_tables(db) -> bool:
    rows = db.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = 'duckdb_mcp' "
        "AND table_name IN ('module_connections', 'database_connections')"
    ).fetchall()
    return {row[0] for row in rows} == {"module_connections", "database_connections"}


def _saved_from_row(row) -> dict:
    return {
        "id": row[0],
        "name": row[1],
        "connection_type": row[2],
        "username": row[3],
        "password_env": row[4],
        "readonly": row[5],
        "prod": row[6],
        "created_at": row[7],
        "engine": row[8],
        "host": row[9],
        "port": row[10],
        "allowed_databases": sorted(json.loads(row[11])),
        "default_schema": row[12],
    }


def _read_saved(db, connection_id: str) -> dict | None:
    if not _saved_tables(db):
        return None
    row = db.execute(_SAVED_SQL, [connection_id]).fetchone()
    return _saved_from_row(row) if row is not None else None


def get_saved_connection(connection_id: str) -> dict | None:
    """Prefer the module rows. A wide-only database row is still returned.

    The wide table has no engine column, so that fallback uses the engine
    the one-time copy writes.
    """
    saved = catalog.transaction(lambda db: _read_saved(db, connection_id))
    if saved is not None:
        return saved
    wide = catalog.get_connection_by_id(connection_id)
    if wide is None or catalog.connection_type(wide) != "database":
        return None
    return {**wide, "engine": MYSQL_ENGINE}


def browser_connection(connection: dict) -> dict:
    """Settings for the Connections page. The wide row keeps its stored type."""
    saved = get_saved_connection(connection["id"]) or connection
    return _browser(saved, connection["connection_type"])


def _browser(saved: dict, stored_type: str) -> dict:
    return {
        "id": saved["id"],
        "name": saved["name"],
        "username": saved["username"],
        "host": saved["host"],
        "port": saved["port"],
        "password_env": saved["password_env"],
        "allowed_databases": saved["allowed_databases"],
        "default_schema": saved["default_schema"],
        "readonly": saved["readonly"],
        "prod": saved["prod"],
        "connection_type": stored_type,
        "created_at": saved["created_at"],
    }


def _name_taken(name: str) -> catalog.CatalogError:
    return catalog.CatalogError(f"A connection named '{name}' already exists.")


def _copy_wide_row(db, connection_id: str) -> None:
    """Backfill the module rows from the wide row just written, same id."""
    db.execute(
        f"INSERT INTO {module_rows.MODULE_CONNECTIONS} ("
        "  id, name, connection_type, username, password_env, readonly, prod, created_at"
        ") "
        "SELECT id, name, 'database', username, password_env, readonly, prod, created_at "
        "FROM duckdb_mcp.connections WHERE id = ?",
        [connection_id],
    )
    db.execute(
        "INSERT INTO duckdb_mcp.database_connections ("
        "  connection_id, engine, host, port, allowed_databases, default_schema"
        ") "
        "SELECT id, ?, host, port, allowed_databases, default_schema "
        "FROM duckdb_mcp.connections WHERE id = ?",
        [MYSQL_ENGINE, connection_id],
    )


def create_connection(settings: dict) -> dict:
    """Insert the wide row and the module rows in one catalog transaction."""
    module_rows.migrate_open_catalog()
    connection_id = str(uuid.uuid4())
    allowed_json = json.dumps(settings["allowed_databases"])

    def write(db):
        db.execute(
            "INSERT INTO duckdb_mcp.connections ("
            "  id, name, username, host, port, password_env, allowed_databases,"
            "  default_schema, readonly, prod"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                connection_id,
                settings["name"],
                settings["username"],
                settings["host"],
                settings["port"],
                settings["password_env"],
                allowed_json,
                settings["default_schema"],
                settings["readonly"],
                settings["prod"],
            ],
        )
        _copy_wide_row(db, connection_id)
        saved = _read_saved(db, connection_id)
        stored_type = db.execute(
            "SELECT connection_type FROM duckdb_mcp.connections WHERE id = ?",
            [connection_id],
        ).fetchone()[0]
        assert saved is not None
        return _browser(saved, stored_type)

    try:
        return catalog.transaction(write)
    except duckdb.ConstraintException:
        raise _name_taken(settings["name"]) from None


def update_connection(connection_id: str, fields: dict) -> dict | None:
    """Update a database connection on the wide row and the module rows."""
    wide = catalog.get_connection_by_id(connection_id)
    if wide is None or catalog.connection_type(wide) != "database":
        return None
    if not fields:
        return browser_connection(wide)

    module_rows.migrate_open_catalog()

    def write(db):
        sets: list[str] = []
        params: list = []
        for key in (
            "name", "username", "host", "port", "password_env",
            "allowed_databases", "default_schema", "readonly", "prod",
        ):
            if key not in fields:
                continue
            sets.append(f"{key} = ?")
            value = fields[key]
            if key == "allowed_databases":
                value = json.dumps(value)
            params.append(value)
        params.append(connection_id)
        updated = db.execute(
            f"UPDATE duckdb_mcp.connections SET {', '.join(sets)} "
            "WHERE id = ? AND connection_type IN ('mysql', 'database') "
            "RETURNING connection_type",
            params,
        ).fetchone()
        if updated is None:
            return None
        _update_module_rows(db, connection_id, fields)
        saved = _read_saved(db, connection_id)
        assert saved is not None
        return _browser(saved, updated[0])

    try:
        return catalog.transaction(write)
    except duckdb.ConstraintException:
        raise _name_taken(fields.get("name", "")) from None


def _update_module_rows(db, connection_id: str, fields: dict) -> None:
    identity = db.execute(
        f"SELECT 1 FROM {module_rows.MODULE_CONNECTIONS} "
        "WHERE id = ? AND connection_type = 'database'",
        [connection_id],
    ).fetchone()
    extension = db.execute(
        "SELECT 1 FROM duckdb_mcp.database_connections WHERE connection_id = ?",
        [connection_id],
    ).fetchone()
    if identity is None or extension is None:
        if identity is not None:
            db.execute(
                f"DELETE FROM {module_rows.MODULE_CONNECTIONS} "
                "WHERE id = ? AND connection_type = 'database'",
                [connection_id],
            )
        if extension is not None:
            db.execute(
                "DELETE FROM duckdb_mcp.database_connections WHERE connection_id = ?",
                [connection_id],
            )
        _copy_wide_row(db, connection_id)
        return

    identity_fields = [
        key for key in ("name", "username", "password_env", "readonly", "prod")
        if key in fields
    ]
    if identity_fields:
        assignments = ", ".join(f"{key} = ?" for key in identity_fields)
        db.execute(
            f"UPDATE {module_rows.MODULE_CONNECTIONS} SET {assignments} "
            "WHERE id = ? AND connection_type = 'database'",
            [fields[key] for key in identity_fields] + [connection_id],
        )
    setting_fields = [
        key for key in ("host", "port", "allowed_databases", "default_schema")
        if key in fields
    ]
    if setting_fields:
        assignments = ", ".join(f"{key} = ?" for key in setting_fields)
        values = [
            json.dumps(fields[key]) if key == "allowed_databases" else fields[key]
            for key in setting_fields
        ]
        db.execute(
            f"UPDATE duckdb_mcp.database_connections SET {assignments} "
            "WHERE connection_id = ?",
            values + [connection_id],
        )


def delete_connection(connection_id: str) -> bool:
    """Delete a database connection from the wide row and the module rows."""
    wide = catalog.get_connection_by_id(connection_id)
    saved = get_saved_connection(connection_id)
    if wide is None and saved is None:
        return False
    if wide is not None and catalog.connection_type(wide) != "database":
        raise catalog.CatalogError("Use the saved connection type when editing.", 400)

    def write(db):
        if _saved_tables(db):
            db.execute(
                "DELETE FROM duckdb_mcp.database_connections WHERE connection_id = ?",
                [connection_id],
            )
            db.execute(
                f"DELETE FROM {module_rows.MODULE_CONNECTIONS} "
                "WHERE id = ? AND connection_type = 'database'",
                [connection_id],
            )
        db.execute(
            "DELETE FROM duckdb_mcp.connections "
            "WHERE id = ? AND connection_type IN ('mysql', 'database')",
            [connection_id],
        )

    catalog.transaction(write)
    return True


def describe_resources(connection: dict) -> dict:
    """Publish the database resource scope from the stored module settings."""
    saved = get_saved_connection(connection["id"]) or connection
    connection_type = saved.get("connection_type", "database")
    if connection_type == "mysql":
        connection_type = "database"
    return {
        "name": saved["name"],
        "connection_type": connection_type,
        "readonly": saved["readonly"],
        "prod": saved["prod"],
        "engine": saved.get("engine", MYSQL_ENGINE),
        "allowed_databases": saved["allowed_databases"],
    }
