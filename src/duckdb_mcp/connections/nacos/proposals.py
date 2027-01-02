"""Durable Nacos targets and the catalog operations for approval and publishing."""

from dataclasses import dataclass

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals

from .baseline import Baseline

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


def _writable_target(db, target: Baseline):
    return db.execute("""
        SELECT c.name, c.prod, c.username, c.password_env, n.namespace_name
        FROM duckdb_mcp.connections c
        JOIN duckdb_mcp.nacos_connections e ON e.connection_id = c.id
        JOIN duckdb_mcp.nacos_namespace_selections n ON n.connection_id = c.id
        WHERE c.id = ? AND c.connection_type = 'nacos' AND NOT c.readonly
          AND e.endpoint = ? AND e.endpoint_revision = ?
          AND n.namespace_id = ? AND n.selection_id = ?
    """, [
        target.connection_id, target.endpoint, target.endpoint_revision, target.namespace_id, target.selection_id,
    ]).fetchone()


def open_review(proposal_id: str, target: Baseline, *, token_id: str, wait_seconds: float) -> str | None:
    """Record the review if the token and writable target still match."""
    def write(db):
        if not catalog.token_is_active(db, token_id):
            return "TOKEN_REVOKED"
        writable = _writable_target(db, target)
        if writable is None:
            return "TARGET_CHANGED"
        connection_name, prod, _, _, namespace_name = writable
        proposal_store.create(db, proposal_id, token_id, prod, wait_seconds, {
            "connection_id": target.connection_id, "connection_name": connection_name,
            "namespace_id": target.namespace_id, "namespace_name": namespace_name,
            "group": target.group, "data_id": target.data_id,
        })
        return None

    return catalog.transaction(write)


def _write_payload(db, proposal_id: str, payload: dict) -> None:
    db.execute("""
        INSERT INTO duckdb_mcp.nacos_proposal_targets (
            proposal_id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """, [proposal_id, *(payload[field] for field in _TARGET_FIELDS)])


def _read_payloads(db, proposal_ids: list[str]) -> dict[str, dict]:
    rows = db.execute("""
        SELECT proposal_id, connection_id, connection_name, namespace_id, namespace_name, "group", data_id
        FROM duckdb_mcp.nacos_proposal_targets
        WHERE proposal_id IN (SELECT unnest(?::TEXT[]))
    """, [proposal_ids]).fetchall()
    return {row[0]: dict(zip(_TARGET_FIELDS, row[1:])) for row in rows}


proposal_store = proposals.ProposalStore(
    connection_type=CONNECTION_TYPE,
    claim_state="PUBLISHING",
    restart_state="OUTCOME_UNKNOWN",
    restart_reason="RESTART",
    read_payloads=_read_payloads,
    write_payload=_write_payload,
    include_token_in_summary=True,
)


def invalidate_waiting(db, connection_id: str, *, all_namespaces: bool) -> list[dict]:
    """End waiting proposals whose binding changed in the settings transaction."""
    rows = db.execute("""
        SELECT p.id FROM duckdb_mcp.proposals p
        JOIN duckdb_mcp.nacos_proposal_targets t ON t.proposal_id = p.id
        WHERE t.connection_id = ? AND p.state = 'WAIT_FOR_APPROVAL' AND (? OR NOT EXISTS (
            SELECT 1 FROM duckdb_mcp.nacos_namespace_selections n
            WHERE n.connection_id = t.connection_id AND n.namespace_id = t.namespace_id
        ))
    """, [connection_id, all_namespaces]).fetchall()
    if not rows:
        return []
    return proposals.transition_waiting(
        db, CONNECTION_TYPE, "FAILED", "TARGET_CHANGED", proposal_ids=[row[0] for row in rows],
    )


def claim(proposal_id: str, baseline: Baseline | None) -> tuple[dict | None, ClaimedCredentials | None]:
    """Check and claim approval in one catalog transaction, returning pinned credentials if won."""
    def write(db):
        proposal = proposals.get(db, proposal_id, CONNECTION_TYPE)
        if proposal is None or proposal["state"] != "WAIT_FOR_APPROVAL":
            return proposal, None

        credentials = None
        if not catalog.token_is_active(db, proposal["token_id"]):
            state, reason = "EXPIRED", "TOKEN_REVOKED"
        elif baseline is None:
            state, reason = "FAILED", "REVIEW_UNAVAILABLE"
        else:
            target = proposal_store.details(db, [proposal])[0]
            matches = all(
                getattr(baseline, field) == target[field]
                for field in ("connection_id", "namespace_id", "group", "data_id")
            )
            writable = _writable_target(db, baseline) if matches else None
            if writable is None:
                state, reason = "FAILED", "TARGET_CHANGED"
            else:
                _, _, username, password_env, _ = writable
                credentials = ClaimedCredentials(username, password_env)
                state, reason = proposal_store.claim_state, None

        changed = proposal_store.transition(db, proposal_id, state, reason)
        assert changed is not None
        return changed, credentials if changed["state"] == proposal_store.claim_state else None

    return catalog.transaction(write)
