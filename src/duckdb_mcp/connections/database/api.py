"""Database operations registered with the shared browser workflows."""

from duckdb_mcp import catalog

from .. import ApprovalAction, ConnectionOperationError
from . import scripts, settings, sql
from .review import DatabaseApprovals


async def create_connection(body: settings.CreateConnectionRequest) -> dict:
    try:
        return settings.create_connection(settings.create_settings(body))
    except catalog.CatalogError:
        raise
    except Exception as exc:
        raise ConnectionOperationError(str(exc)) from exc


async def update_connection(connection_id: str, body: settings.UpdateConnectionRequest) -> dict | None:
    current = settings.get_saved_connection(connection_id)
    if current is None:
        return None

    try:
        return settings.update_connection(connection_id, settings.update_settings(body, current))
    except catalog.CatalogError:
        raise
    except Exception as exc:
        raise ConnectionOperationError(str(exc)) from exc


async def test_connection(body: settings.CreateConnectionRequest) -> dict:
    try:
        sql.test_connection(settings.create_settings(body))
    except Exception as exc:
        raise ConnectionOperationError(str(exc)) from exc
    return {"ok": True}


def approval_detail(proposal_id: str, *, approvals: DatabaseApprovals) -> dict | None:
    script = scripts.get(proposal_id)
    if script is None:
        return None

    actions = []
    if script["state"] == "WAIT_FOR_APPROVAL":
        actions.extend(("approve", "reject"))
        if approvals.has_waiter(proposal_id):
            actions.append("ignore")
    return {**script, "available_actions": actions}


async def decide_approval(
    proposal_id: str, action: ApprovalAction, reason: str | None, *, approvals: DatabaseApprovals,
) -> dict:
    if action == "approve":
        result, changed = approvals.approve(proposal_id)
    elif action == "reject":
        result, changed = approvals.decline(proposal_id, "REJECTED", reason or "")
    else:
        if not approvals.has_waiter(proposal_id):
            raise ConnectionOperationError("Script is no longer waiting (event not found in registry)", 409)
        result, changed = approvals.decline(proposal_id, "IGNORED")

    if result is None:
        raise ConnectionOperationError("Script not found", 404)
    if not changed:
        raise ConnectionOperationError(f"Script is in state {result['state']}, not WAIT_FOR_APPROVAL", 409)
    return result
