"""MySQL connection settings and the public MCP resource scope."""

from pydantic import BaseModel

from duckdb_mcp import catalog


class CreateConnectionRequest(BaseModel):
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
    name: str | None = None
    username: str | None = None
    host: str | None = None
    port: int | None = None
    password_env: str | None = None
    allowed_databases: list[str] | None = None
    default_schema: str | None = None
    readonly: bool | None = None
    prod: bool | None = None


def stored_allowed_databases(names: list[str], default_schema: str | None) -> list[str]:
    """Validate names and return storage order: Default schema, then the rest sorted."""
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
    rest = sorted(name for name in names if name != default_schema)
    return [default_schema, *rest]


def describe_resources(connection: dict) -> dict:
    """Publish the database resource scope without any login settings."""
    return {
        "engine": "mysql",
        "allowed_databases": connection["allowed_databases"],
    }
