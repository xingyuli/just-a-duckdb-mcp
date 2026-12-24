"""Run module — owns a memory DuckDB run."""

import json as json_module
import os

import duckdb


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
    names = list(conn["allowed_databases"])
    default = conn.get("default_schema") or (names[0] if names else None)
    rest = sorted(name for name in names if name != default)
    if default is None:
        return rest
    return [default, *rest]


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
            result = db.execute(stmt.query)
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