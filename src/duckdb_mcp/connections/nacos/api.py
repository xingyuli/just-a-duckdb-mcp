"""Nacos operations registered with the shared browser workflows."""

from .. import ApprovalAction, ConnectionOperationError
from . import proposals
from .review import NacosApprovals, PublishOutcomeStorageError, outcome


def approval_detail(proposal_id: str, *, approvals: NacosApprovals) -> dict | None:
    proposal = approvals.detail(proposal_id)
    if proposal is None:
        return None

    actions = []
    if proposal["state"] == "WAIT_FOR_APPROVAL":
        actions.extend(("reject", "ignore"))
        if proposal["publish_available"]:
            actions.insert(0, "approve")
    return {**proposal, "available_actions": actions}


async def decide_approval(
    proposal_id: str, action: ApprovalAction, _reason: str | None, *, approvals: NacosApprovals,
) -> dict:
    if action == "approve":
        try:
            proposal = await approvals.approve(proposal_id)
        except PublishOutcomeStorageError as exc:
            raise ConnectionOperationError(str(exc), 503) from None
    else:
        state = "REJECTED" if action == "reject" else "IGNORED"
        proposal = approvals.finish(proposal_id, state)
        if proposal is None and proposals.get(proposal_id) is not None:
            raise ConnectionOperationError("The Nacos proposal is no longer waiting.", 409)

    if proposal is None:
        raise ConnectionOperationError("Nacos proposal not found", 404)
    return outcome(proposal)
