"""Nacos operations registered with the shared browser workflows."""

from .. import ApprovalAction, ConnectionOperationError
from . import proposals, settings
from .review import NacosApprovals, PublishOutcomeStorageError, outcome


async def create_connection(body: settings.CreateNacosConnectionRequest) -> dict:
    return await settings.save_connection(body)


async def update_connection(connection_id: str, body: settings.UpdateNacosConnectionRequest) -> dict | None:
    previous = settings.get_saved_connection(connection_id)
    if previous is None:
        return None
    return await settings.save_connection(body, previous=previous)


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
