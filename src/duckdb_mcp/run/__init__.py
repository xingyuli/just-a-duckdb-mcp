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
        # Disable persistent secrets.
        db.execute("SET allow_persistent_secrets = false")
        db.execute("SET secret_directory = ''")

        # Attach each connection.
        for conn in connections:
            password = os.environ[conn["password_env"]]
            secret_name = f"tmp_{conn['name']}"

            db.execute(
                f"CREATE SECRET {secret_name} ("
                f"TYPE mysql, "
                f"HOST '{_escape_sql_string(conn['host'])}', "
                f"USER '{_escape_sql_string(conn['username'])}', "
                f"PASSWORD '{_escape_sql_string(password)}', "
                f"TEMPORARY, "
                f"STORAGE memory"
                f")"
            )

            schema_str = ",".join(conn["allowed_databases"])
            flags = [f"TYPE mysql", f"SECRET {secret_name}", f"SCHEMA '{schema_str}'"]
            if conn.get("readonly", False):
                flags.append("READ_ONLY")

            attach_sql = f"ATTACH '' AS {conn['name']} ({', '.join(flags)})"
            db.execute(attach_sql)

        return _run_and_cap(db, sql)
    finally:
        db.close()