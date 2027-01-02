"""Database operations registered with the shared browser workflows."""

from duckdb_mcp.catalog.proposals import result as proposal_result

from .. import ApprovalAction, ConnectionOperationError
from . import settings, sql
from .review import DatabaseApprovals


async def test_connection(body: settings.CreateConnectionRequest) -> dict:
    try:
        sql.test_connection(settings.create_settings(body))
    except Exception as exc:
        raise ConnectionOperationError(str(exc)) from exc
    return {"ok": True}


def approval_detail(script: dict, *, approvals: DatabaseApprovals) -> dict:
    actions = []
    if script["status"] == "WAIT_FOR_APPROVAL":
        actions.extend(("approve", "reject"))
        if approvals.has_waiter(script["id"]):
            actions.append("ignore")
    return {**script, "available_actions": actions}


async def decide_approval(
    proposal_id: str, action: ApprovalAction, reason: str | None, *, approvals: DatabaseApprovals,
) -> dict:
    if action == "approve":
        saved = approvals.approve(proposal_id)
        if saved is None:
            raise ConnectionOperationError("Script not found", 404)
        return proposal_result(saved)

    if action == "ignore" and not approvals.has_waiter(proposal_id):
        raise ConnectionOperationError("Script is no longer waiting (event not found in registry)", 409)
    saved, changed = approvals.decline(
        proposal_id, "REJECTED" if action == "reject" else "IGNORED",
        detail=reason if action == "reject" else None,
    )
    if saved is None:
        raise ConnectionOperationError("Script not found", 404)
    if not changed:
        raise ConnectionOperationError("Script is no longer waiting.", 409)
    return proposal_result(saved)
