"""Nacos operations registered with the shared browser workflows."""

from duckdb_mcp.catalog.proposals import result as proposal_result

from .. import ApprovalAction, ConnectionOperationError
from .review import NacosApprovals


def approval_detail(saved: dict, *, approvals: NacosApprovals) -> dict:
    proposal = approvals.detail(saved)
    actions = []
    if proposal["status"] == "WAIT_FOR_APPROVAL":
        actions.extend(("reject", "ignore"))
        if proposal["publish_available"]:
            actions.insert(0, "approve")
    return {**proposal, "available_actions": actions}


async def decide_approval(
    proposal_id: str, action: ApprovalAction, _reason: str | None, *, approvals: NacosApprovals,
) -> dict:
    if action == "approve":
        proposal = approvals.approve(proposal_id)
    else:
        reason = "REJECTED" if action == "reject" else "IGNORED"
        proposal, changed = approvals.finish(proposal_id, reason)
        if proposal is not None and not changed:
            raise ConnectionOperationError("The Nacos proposal is no longer waiting.", 409)

    if proposal is None:
        raise ConnectionOperationError("Nacos proposal not found", 404)
    return proposal_result(proposal)
