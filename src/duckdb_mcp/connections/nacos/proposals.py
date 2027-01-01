"""Durable Nacos targets and the catalog operations for approval and publishing."""

from dataclasses import dataclass

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals

CONNECTION_TYPE = "nacos"

_TARGET_FIELDS = (
    "connection_id", "connection_name", "namespace_id", "namespace_name", "group", "data_id",
)


@dataclass(frozen=True)
class ClaimedCredentials:
    username: str
    password_env: str


def ensure_tables(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS duckdb_mcp.nacos_proposal_targets (
            proposal_id TEXT PRIMARY KEY,
            connection_id TEXT NOT NULL,
            connection_name TEXT NOT NULL,
            namespace_id TEXT NOT NULL,
            namespace_name TEXT NOT NULL,
            "group" TEXT NOT NULL,
            data_id TEXT NOT NULL
        )
    """)


def repair_legacy_token_attribution(db) -> None:
    """Restore the recorded token ID where the staged token postdates the proposal."""
    db.execute("""
        UPDATE duckdb_mcp.proposals AS p
        SET token_id = n.token_id
        FROM duckdb_mcp.nacos_proposals n
        WHERE p.id = n.id AND p.connection_type = 'nacos' AND p.token_id <> n.token_id
          AND EXISTS (
              SELECT 1 FROM duckdb_mcp.tokens t
              WHERE t.id = p.token_id AND t.created_at > p.created_at
          )
    """)


def copy_legacy(db) -> None:
    """Import the target and metadata recorded by the legacy approval flow."""
    # Before shared token renames, only a waiting legacy row could get a
    # newer token ID. Keep a staged rename when its token predates submission.
    db.execute("""
        UPDATE duckdb_mcp.proposals AS p
        SET token_id = CASE WHEN p.state = 'WAIT_FOR_APPROVAL' AND NOT EXISTS (
                SELECT 1 FROM duckdb_mcp.tokens t
                WHERE t.id = p.token_id AND t.created_at <= n.created_at
            ) THEN n.token_id ELSE p.token_id END,
            prod_involved = n.prod_involved, state = n.state, reason = n.reason,
            created_at = n.created_at, deadline_at = n.deadline_at, completed_at = n.completed_at
        FROM duckdb_mcp.nacos_proposals n
        WHERE p.id = n.id AND p.connection_type = 'nacos'
    """)
    db.execute("""
        INSERT INTO duckdb_mcp.proposals (
            id, connection_type, token_id, prod_involved, state, reason,
            created_at, deadline_at, completed_at
        )
        SELECT id, 'nacos', token_id, prod_involved, state, reason,
               created_at, deadline_at, completed_at
        FROM duckdb_mcp.nacos_proposals n
        WHERE NOT EXISTS (
            SELECT 1 FROM duckdb_mcp.proposals p WHERE p.id = n.id AND p.connection_type = 'nacos'
        )
    """)
    db.execute("""
        INSERT OR REPLACE INTO duckdb_mcp.nacos_proposal_targets (
            proposal_id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id
        )
        SELECT id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id
        FROM duckdb_mcp.nacos_proposals
    """)


def recover(db) -> None:
    """Expire abandoned reviews and record unresolved publish attempts."""
    proposals.transition_waiting(db, CONNECTION_TYPE, "EXPIRED", "RESTART")
    proposals.finish_claimed(db, CONNECTION_TYPE, "PUBLISHING", "OUTCOME_UNKNOWN", "RESTART")


def _writable_target(
    db, *, connection_id: str, endpoint: str | None, endpoint_revision: str | None,
    namespace_id: str, selection_id: str | None,
):
    return db.execute("""
        SELECT c.name, c.prod, c.username, c.password_env, n.namespace_name
        FROM duckdb_mcp.connections c
        JOIN duckdb_mcp.nacos_connections e ON e.connection_id = c.id
        JOIN duckdb_mcp.nacos_namespace_selections n ON n.connection_id = c.id
        WHERE c.id = ? AND c.connection_type = 'nacos' AND NOT c.readonly
          AND e.endpoint = ? AND e.endpoint_revision = ?
          AND n.namespace_id = ? AND n.selection_id = ?
    """, [connection_id, endpoint, endpoint_revision, namespace_id, selection_id]).fetchone()


def _valid_token(db, token_id: str) -> bool:
    return db.execute("""
        SELECT 1 FROM duckdb_mcp.tokens WHERE id = ? AND revoked_at IS NULL
    """, [token_id]).fetchone() is not None


def open_review(
    proposal_id: str, *, connection_id: str, endpoint: str, endpoint_revision: str,
    namespace_id: str, selection_id: str, group: str, data_id: str, token_id: str, wait_seconds: float,
) -> str | None:
    """Record the review if the token and writable target still match."""
    def write(db):
        if not _valid_token(db, token_id):
            return "TOKEN_REVOKED"
        target = _writable_target(
            db, connection_id=connection_id, endpoint=endpoint, endpoint_revision=endpoint_revision,
            namespace_id=namespace_id, selection_id=selection_id,
        )
        if target is None:
            return "TARGET_CHANGED"
        connection_name, prod, _, _, namespace_name = target
        proposals.create(db, proposal_id, CONNECTION_TYPE, token_id, prod, wait_seconds)
        db.execute("""
            INSERT INTO duckdb_mcp.nacos_proposal_targets (
                proposal_id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, [proposal_id, connection_id, connection_name, namespace_id, namespace_name, group, data_id])
        return None

    return catalog.transaction(write)


def _details(db, rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    targets = db.execute("""
        SELECT proposal_id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id
        FROM duckdb_mcp.nacos_proposal_targets
        WHERE proposal_id IN (SELECT unnest(?::TEXT[]))
    """, [[row["id"] for row in rows]]).fetchall()
    by_id = {target[0]: dict(zip(_TARGET_FIELDS, target[1:])) for target in targets}
    return [
        {**{key: value for key, value in row.items() if key != "connection_type"}, **by_id[row["id"]]}
        for row in rows
    ]


def summaries(db, rows: list[dict]) -> list[dict]:
    return [{"kind": CONNECTION_TYPE, **proposal} for proposal in _details(db, rows)]


def get(proposal_id: str) -> dict | None:
    def read(db):
        proposal = proposals.get(db, proposal_id, CONNECTION_TYPE)
        return _details(db, [proposal])[0] if proposal is not None else None

    return catalog.transaction(read)


def finish_waiting(proposal_id: str, state: str, reason: str | None = None) -> dict | None:
    """Commit one transition from WAIT_FOR_APPROVAL, giving the deadline priority."""
    def write(db):
        changed = proposals.transition_waiting(
            db, CONNECTION_TYPE, state, reason, proposal_ids=[proposal_id],
        )
        return changed[0] if changed else None

    return catalog.transaction(write)


def invalidate_waiting(db, connection_id: str, *, all_namespaces: bool) -> None:
    """End waiting proposals whose binding changed in the settings transaction."""
    rows = db.execute("""
        SELECT p.id FROM duckdb_mcp.proposals p
        JOIN duckdb_mcp.nacos_proposal_targets t ON t.proposal_id = p.id
        WHERE t.connection_id = ? AND p.state = 'WAIT_FOR_APPROVAL' AND (? OR NOT EXISTS (
            SELECT 1 FROM duckdb_mcp.nacos_namespace_selections n
            WHERE n.connection_id = t.connection_id AND n.namespace_id = t.namespace_id
        ))
    """, [connection_id, all_namespaces]).fetchall()
    if rows:
        proposals.transition_waiting(
            db, CONNECTION_TYPE, "FAILED", "TARGET_CHANGED", proposal_ids=[row[0] for row in rows],
        )


def claim(
    proposal_id: str, *, endpoint: str | None, endpoint_revision: str | None,
    selection_id: str | None,
) -> tuple[dict | None, ClaimedCredentials | None]:
    """Check and claim approval in one catalog transaction, returning pinned credentials if won."""
    def write(db):
        proposal = proposals.get(db, proposal_id, CONNECTION_TYPE)
        if proposal is None or proposal["state"] != "WAIT_FOR_APPROVAL":
            return proposal, None

        credentials = None
        if not _valid_token(db, proposal["token_id"]):
            state, reason = "EXPIRED", "TOKEN_REVOKED"
        elif endpoint_revision is None:
            state, reason = "FAILED", "REVIEW_UNAVAILABLE"
        else:
            target = _details(db, [proposal])[0]
            writable = _writable_target(
                db, connection_id=target["connection_id"], endpoint=endpoint,
                endpoint_revision=endpoint_revision, namespace_id=target["namespace_id"],
                selection_id=selection_id,
            )
            if writable is None:
                state, reason = "FAILED", "TARGET_CHANGED"
            else:
                _, _, username, password_env, _ = writable
                credentials = ClaimedCredentials(username, password_env)
                state, reason = "PUBLISHING", None

        changed, = proposals.transition_waiting(
            db, CONNECTION_TYPE, state, reason, proposal_ids=[proposal_id],
            completing=state != "PUBLISHING",
        )
        return changed, credentials if changed["state"] == "PUBLISHING" else None

    return catalog.transaction(write)


def finish_publishing(proposal_id: str, state: str, reason: str | None) -> dict | None:
    """Persist the result of a claimed publish before its waiter is signaled."""
    def write(db):
        proposals.finish_claimed(
            db, CONNECTION_TYPE, "PUBLISHING", state, reason, proposal_id=proposal_id,
        )
        return proposals.get(db, proposal_id, CONNECTION_TYPE)

    return catalog.transaction(write)
