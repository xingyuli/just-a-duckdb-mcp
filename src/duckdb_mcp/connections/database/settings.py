"""MySQL connection settings and the public MCP resource scope."""

import json
import uuid
from typing import Literal

import duckdb
from pydantic import BaseModel

from duckdb_mcp import catalog

MYSQL_ENGINE = "mysql"
_SETTING_FIELDS = ("host", "port", "allowed_databases", "default_schema")


def ensure_settings_table(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS duckdb_mcp.database_connections (
            connection_id TEXT PRIMARY KEY,
            engine TEXT NOT NULL,
            host TEXT NOT NULL,
            port INTEGER NOT NULL,
            allowed_databases TEXT NOT NULL,
            default_schema TEXT NOT NULL
        )
    """)


def migrate_legacy_settings(db) -> None:
    db.execute("DROP TABLE IF EXISTS duckdb_mcp.database_connections")
    ensure_settings_table(db)
    default_schema = (
        "default_schema"
        if catalog._column_exists("legacy_connections", "default_schema", db=db)
        else "json_extract_string(allowed_databases, '$[0]')"
    )
    db.execute(
        "INSERT INTO duckdb_mcp.database_connections "
        "(connection_id, engine, host, port, allowed_databases, default_schema) "
        f"SELECT id, ?, host, port, allowed_databases, {default_schema} "
        "FROM duckdb_mcp.legacy_connections WHERE connection_type IN ('mysql', 'database')",
        [MYSQL_ENGINE],
    )


class CreateConnectionRequest(BaseModel):
    connection_type: Literal["database", "mysql"] = "database"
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
    if "password_env" in fields and not fields["password_env"]:
        raise ValueError("password_env is required.")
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


def _read_settings(db, connection_id: str) -> dict | None:
    row = db.execute(
        "SELECT engine, host, port, allowed_databases, default_schema "
        "FROM duckdb_mcp.database_connections WHERE connection_id = ?",
        [connection_id],
    ).fetchone()
    if row is None:
        return None
    engine, host, port, allowed, default_schema = row
    return {
        "engine": engine,
        "host": host,
        "port": port,
        "allowed_databases": sorted(json.loads(allowed)),
        "default_schema": default_schema,
    }


def browser_connection(db, connection: dict) -> dict | None:
    settings = _read_settings(db, connection["id"])
    return {**connection, **settings} if settings is not None else None


def _read_saved(db, connection_id: str) -> dict | None:
    connection = catalog.get_connection_by_id(connection_id, db=db)
    if connection is None or connection["connection_type"] != "database":
        return None
    return browser_connection(db, connection)


def get_saved_connection(connection_id: str) -> dict | None:
    return catalog.transaction(lambda db: _read_saved(db, connection_id))


def _name_taken(name: str) -> catalog.CatalogError:
    return catalog.CatalogError(f"A connection named '{name}' already exists.")


def create_connection(settings: dict) -> dict:
    connection_id = str(uuid.uuid4())

    def write(db):
        catalog.insert_connection(db, connection_id, "database", settings)
        db.execute(
            "INSERT INTO duckdb_mcp.database_connections "
            "(connection_id, engine, host, port, allowed_databases, default_schema) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                connection_id,
                MYSQL_ENGINE,
                settings["host"],
                settings["port"],
                json.dumps(settings["allowed_databases"]),
                settings["default_schema"],
            ],
        )
        return _read_saved(db, connection_id)

    try:
        return catalog.transaction(write)
    except duckdb.ConstraintException:
        raise _name_taken(settings["name"]) from None


def update_connection(connection_id: str, fields: dict) -> dict | None:
    def write(db):
        current = _read_saved(db, connection_id)
        if current is None or not fields:
            return current

        catalog.update_connection(db, connection_id, fields)
        keys = [key for key in _SETTING_FIELDS if key in fields]
        if keys:
            assignments = ", ".join(f"{key} = ?" for key in keys)
            values = [
                json.dumps(fields[key]) if key == "allowed_databases" else fields[key]
                for key in keys
            ]
            db.execute(
                f"UPDATE duckdb_mcp.database_connections SET {assignments} WHERE connection_id = ?",
                [*values, connection_id],
            )
        return _read_saved(db, connection_id)

    try:
        return catalog.transaction(write)
    except duckdb.ConstraintException:
        raise _name_taken(fields.get("name", "")) from None


def delete_connection(connection_id: str) -> bool:
    def delete(db):
        connection = catalog.get_connection_by_id(connection_id, db=db)
        if connection is None:
            return False
        if connection["connection_type"] != "database":
            raise catalog.CatalogError("Use the saved connection type when editing.", 400)
        catalog.delete_connection(db, connection_id, "database")
        db.execute("DELETE FROM duckdb_mcp.database_connections WHERE connection_id = ?", [connection_id])
        return True

    return catalog.transaction(delete)


def describe_resources(db, connection: dict) -> dict | None:
    settings = _read_settings(db, connection["id"])
    if settings is None:
        return None
    return {
        "engine": settings["engine"],
        "allowed_databases": settings["allowed_databases"],
    }
