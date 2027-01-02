"""Validate SQL and run it through short-lived DuckDB database attachments."""

import json as json_module
import os
import re

import duckdb

from duckdb_mcp import catalog
from duckdb_mcp.connections.database.settings import connection_store

_ADMIN_TYPES = frozenset({
    "ATTACH", "DETACH", "COPY", "COPY_DATABASE", "IMPORT_DATABASE",
    "CONNECT", "PRAGMA", "SET", "CALL",
    "INSTALL", "LOAD", "EXPORT",
})


class InvalidDatabaseRequest(ValueError):
    """The caller supplied invalid SQL or connection IDs."""


def _classify_statement(sql: str) -> str:
    """Classify a single SQL statement as 'read', 'admin', or 'write'."""
    stripped = sql.strip()
    upper = stripped.upper()

    if upper.startswith(("CREATE SECRET", "COPY_DATABASE", "IMPORT_DATABASE")):
        return "admin"

    first_word = stripped.split()[0].upper() if stripped else ""
    if first_word in ("SELECT", "EXPLAIN", "SHOW", "DESCRIBE", "FROM"):
        return "read"
    if first_word in _ADMIN_TYPES:
        return "admin"
    return "write"


def _classify_parsed_statement(statement: duckdb.Statement) -> str:
    kind = _classify_statement(statement.query)
    if kind == "write" and statement.type == duckdb.StatementType.SELECT:
        first_keyword = next(
            (offset for offset, token_kind in duckdb.tokenize(statement.query)
             if token_kind == duckdb.token_type.keyword),
            None,
        )
        # DuckDB returns UTF-8 byte offsets, including across comments.
        if first_keyword is not None and re.match(
            rb"WITH\b", statement.query.encode("utf-8")[first_keyword:], re.IGNORECASE
        ):
            return "read"
    return kind


def _get_connection(connection_id: str) -> dict:
    connection = connection_store.get(connection_id)
    if connection is not None:
        return connection
    if catalog.get_connection_by_id(connection_id) is None:
        raise InvalidDatabaseRequest(f"Connection {connection_id} not found")
    raise InvalidDatabaseRequest(f"Connection {connection_id} is not a database connection")


def _check_forbidden_functions(sql: str, tool_name: str) -> None:
    for forbidden in ("mysql_query", "mysql_execute"):
        if re.search(r"\b" + forbidden + r"\b", sql, re.IGNORECASE):
            raise InvalidDatabaseRequest(f"Use of {forbidden} is not allowed in {tool_name}")


def read_sql(sql: str, connection_ids: list[str], tool_name: str) -> dict:
    if not connection_ids:
        raise InvalidDatabaseRequest("At least one connection_id is required")
    connections = [_get_connection(connection_id) for connection_id in connection_ids]

    statements = duckdb.extract_statements(sql)
    if len(statements) > 1:
        raise InvalidDatabaseRequest(f"Only a single SQL statement is allowed in {tool_name}")

    _check_forbidden_functions(sql, tool_name)
    if not statements:
        raise InvalidDatabaseRequest(f"Only a single SQL statement is allowed in {tool_name}")
    statement = statements[0]
    if _classify_statement(statement.query) == "admin":
        raise InvalidDatabaseRequest(f"Admin statements are not allowed in {tool_name}")
    if statement.type not in (duckdb.StatementType.SELECT, duckdb.StatementType.EXPLAIN):
        raise InvalidDatabaseRequest(f"Only read statements are allowed in {tool_name}")

    if set(_extract_connection_names(sql)) != {c["name"] for c in connections}:
        raise InvalidDatabaseRequest(
            "Connection names in SQL must match the connection ids provided"
        )
    return run_query(sql, connections)


def validate_write_script(
    sql: str, connection_ids: list[str], tool_name: str, read_tool_name: str
) -> bool:
    """Validate a write script and return whether it involves production."""
    if not connection_ids:
        raise InvalidDatabaseRequest("At least one connection_id is required")
    connections = [_get_connection(connection_id) for connection_id in connection_ids]

    statements = duckdb.extract_statements(sql)
    if not statements:
        raise InvalidDatabaseRequest("No SQL statements found")

    kinds = {_classify_parsed_statement(statement) for statement in statements}
    if kinds == {"read"}:
        raise InvalidDatabaseRequest(
            f"Script contains only read statements. Use the {read_tool_name} tool for reads."
        )
    if "admin" in kinds:
        raise InvalidDatabaseRequest(
            f"Script contains admin statements which are not supported in {tool_name}."
        )
    _check_forbidden_functions(sql, tool_name)

    names = {
        name for statement in statements for name in _extract_connection_names(statement.query)
    }
    if names and names != {c["name"] for c in connections}:
        raise InvalidDatabaseRequest(
            "Connection names in SQL must match the connection ids provided"
        )
    if all(c.get("readonly", False) for c in connections):
        raise InvalidDatabaseRequest(
            "All connections are read-only. "
            "Writes cannot be sent to read-only connections."
        )

    return any(c.get("prod", False) for c in connections)


def _escape_sql_string(s: str) -> str:
    """Escape single quotes for safe SQL string embedding."""
    return s.replace("'", "''")


def _wrap_sql(sql: str) -> str:
    """Wrap a SQL statement for row capping."""
    return f"SELECT * FROM ({sql}) AS _cap LIMIT 1001"


def _extract_connection_names(sql: str) -> list[str]:
    """Extract ``catalog_name`` values from the SQL AST via ``json_serialize_sql``.

    Opens a throwaway in-memory DuckDB, serialises the statement, walks the
    JSON tree looking for ``catalog_name`` keys on ``BASE_TABLE`` and
    ``SHOW_REF`` nodes, and returns the deduplicated list.
    """
    db = duckdb.connect(":memory:")
    try:
        row = db.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()
        if row is None or row[0] is None:
            return []

        tree = json_module.loads(row[0])
        names: set[str] = set()

        def walk(node):
            if isinstance(node, dict):
                cn = node.get("catalog_name")
                if cn is not None and cn != "":
                    names.add(cn)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(tree)
        return list(names)
    finally:
        db.close()


def _run_and_cap(db: duckdb.DuckDBPyConnection, sql: str) -> dict:
    """Try the wrapped SQL first; fall back to *sql* if DuckDB rejects the wrap.

    Always stops fetching at 1001 rows.  Returns ``{rows, truncated, sql}``
    with at most 1000 rows.
    """
    wrapped = _wrap_sql(sql)
    try:
        result = db.execute(wrapped)
        rows = result.fetchmany(1001)
        truncated = len(rows) == 1001
        return {
            "rows": [list(row) for row in rows[:1000]],
            "truncated": truncated,
            "sql": wrapped,
        }
    except Exception:
        # Wrap rejected (e.g. EXPLAIN) — run the original text.
        result = db.execute(sql)
        rows = result.fetchmany(1001)
        truncated = len(rows) == 1001
        return {
            "rows": [list(row) for row in rows[:1000]],
            "truncated": truncated,
            "sql": sql,
        }


def _schema_names(conn: dict) -> list[str]:
    """Default schema first, then the other allowed databases in strict order."""
    names = conn["allowed_databases"]
    default = conn.get("default_schema")
    if default not in names:
        raise ValueError("Default must be one of the allowed databases.")
    return [default, *sorted(name for name in names if name != default)]


def _attach_connections(db: duckdb.DuckDBPyConnection, connections: list[dict]) -> None:
    """Attach each connection to the given DuckDB instance."""
    db.execute("SET allow_persistent_secrets = false")
    db.execute("SET secret_directory = ''")

    for conn in connections:
        password_env = conn["password_env"]
        password = os.environ.get(password_env)
        if password is None:
            raise ValueError(
                f"Password environment variable {password_env} is not set in the "
                "service process. Set it before starting the service."
            )
        secret_name = f"tmp_{conn['name']}"

        db.execute(
            f"CREATE TEMPORARY SECRET {secret_name} IN memory ("
            f"TYPE mysql, "
            f"HOST '{_escape_sql_string(conn['host'])}', "
            f"PORT {conn['port']}, "
            f"USER '{_escape_sql_string(conn['username'])}', "
            f"PASSWORD '{_escape_sql_string(password)}'"
            f")"
        )

        quoted_dbs = ", ".join(f"'{db}'" for db in _schema_names(conn))
        flags = [f"TYPE mysql", f"SECRET {secret_name}", f"SCHEMA [{quoted_dbs}]"]
        if conn.get("readonly", False):
            flags.append("READ_ONLY")

        attach_sql = f"ATTACH '' AS {conn['name']} ({', '.join(flags)})"
        db.execute(attach_sql)


def test_connection(connection: dict) -> None:
    """Open and close a DuckDB attachment for unsaved connection settings."""
    db = duckdb.connect(":memory:")
    try:
        _attach_connections(db, [connection])
    finally:
        db.close()


def run_query(sql: str, connections: list[dict]) -> dict:
    """Open a memory DuckDB, attach *connections*, run *sql*, and close.

    Persistent secrets are disabled.  Each connection is attached with a
    temporary MySQL secret whose password is read from the environment
    variable named by ``password_env``.  Read-only connections get the
    ``READ_ONLY`` flag.

    Returns ``{rows, truncated, sql}``.
    """
    db = duckdb.connect(":memory:")
    try:
        _attach_connections(db, connections)
        return _run_and_cap(db, sql)
    finally:
        db.close()


class ScriptNotApplied(RuntimeError):
    """Execution stopped before submitting any SQL statements."""


class ScriptOutcomeUnknown(RuntimeError):
    """A statement may have reached MySQL before communication failed."""


def execute_approved_script(script: dict) -> dict:
    """Execute the approved SQL using the connections pinned at claim time."""
    connections = []
    for connection_id, connection in script["connections"].items():
        if connection is None:
            raise ScriptNotApplied(f"Connection {connection_id} not found")
        password_env = connection["password_env"]
        if password_env not in os.environ:
            raise ScriptNotApplied(f"Password environment variable {password_env} is not set")
        connections.append(connection)
    return run_execute(script["sql"], connections)


def run_execute(sql: str, connections: list[dict]) -> dict:
    """Run multi-statement SQL on a memory DuckDB.

    Each statement runs in order via ``db.execute()``.  Later failure does
    not roll back earlier statements.  Only the last statement's rows are
    returned, capped at 1000.

    Returns ``{rows, truncated}`` when the last statement produces rows,
    or an empty dict when it does not.
    """
    db = duckdb.connect(":memory:")
    try:
        _attach_connections(db, connections)

        statements = duckdb.extract_statements(sql)
        if not statements:
            return {}

        last_result = None
        for i, stmt in enumerate(statements):
            try:
                result = db.execute(stmt.query)
            except (duckdb.IOException, duckdb.ConnectionException, ConnectionError, TimeoutError) as exc:
                raise ScriptOutcomeUnknown(str(exc)) from exc
            if i == len(statements) - 1:
                last_result = result

        if last_result is not None:
            try:
                rows = last_result.fetchmany(1001)
                if rows:
                    truncated = len(rows) == 1001
                    return {
                        "rows": [list(row) for row in rows[:1000]],
                        "truncated": truncated,
                    }
                # Empty result set — no rows to return.
                return {}
            except Exception:
                # Last statement produced no rows (e.g. INSERT/UPDATE/DELETE).
                return {}

        return {}
    finally:
        db.close()
