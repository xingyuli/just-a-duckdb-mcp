"""MySQL connection settings and the public MCP resource scope."""

from typing import Literal

from pydantic import BaseModel

from duckdb_mcp import catalog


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


def describe_resources(connection: dict) -> dict:
    """Publish the database resource scope without any login settings."""
    return {
        "engine": "mysql",
        "allowed_databases": connection["allowed_databases"],
    }
