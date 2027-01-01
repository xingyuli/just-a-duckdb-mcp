"""Browser routes for Nacos Console settings and human review."""

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from . import proposals, settings
from .client import NacosError
from .review import NacosApprovals, PublishOutcomeStorageError, outcome


async def create_connection(body: settings.CreateNacosConnectionRequest) -> dict:
    try:
        return await settings.save_connection(body)
    except NacosError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


async def update_connection(connection_id: str, body: settings.UpdateNacosConnectionRequest) -> dict | None:
    previous = settings.get_saved_connection(connection_id)
    if previous is None:
        return None
    try:
        return await settings.save_connection(body, previous=previous)
    except NacosError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


def register_routes(
    router: APIRouter, check_cookie: Callable[[Request], None], approvals: NacosApprovals | None,
) -> None:
    @router.post("/connections/nacos/namespaces")
    async def discover_nacos_namespaces(
        body: settings.NamespaceDiscoveryRequest, request: Request
    ):
        """Discover namespaces using the draft Nacos Console settings."""
        check_cookie(request)
        try:
            return await settings.discover_namespaces(body)
        except NacosError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    @router.post("/connections/nacos/test")
    async def test_nacos_connection(body: settings.NamespaceDiscoveryRequest, request: Request):
        """Check the draft Console account and publishing compatibility without saving it."""
        check_cookie(request)
        try:
            return await settings.test_connection(body)
        except NacosError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    if approvals is not None:
        @router.get("/approvals/nacos/{proposal_id}")
        async def nacos_review(proposal_id: str, request: Request):
            """Get Nacos approval metadata and the content diff while it is waiting."""
            check_cookie(request)
            proposal = approvals.detail(proposal_id)
            if proposal is None:
                raise HTTPException(status_code=404, detail="Nacos proposal not found")
            return JSONResponse(jsonable_encoder(proposal), headers={"Cache-Control": "no-store"})

        @router.post("/approvals/nacos/{proposal_id}/approve")
        async def approve_nacos(proposal_id: str, request: Request):
            """Claim and publish a waiting Nacos proposal, or return its current outcome."""
            check_cookie(request)
            try:
                proposal = await approvals.approve(proposal_id)
            except PublishOutcomeStorageError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from None
            if proposal is None:
                raise HTTPException(status_code=404, detail="Nacos proposal not found")
            return outcome(proposal)

        def decline_nacos(proposal_id: str, state: str, request: Request) -> dict:
            check_cookie(request)
            proposal = approvals.finish(proposal_id, state)
            if proposal is None:
                if proposals.get(proposal_id) is None:
                    raise HTTPException(status_code=404, detail="Nacos proposal not found")
                raise HTTPException(status_code=409, detail="The Nacos proposal is no longer waiting.")
            return outcome(proposal)

        @router.post("/approvals/nacos/{proposal_id}/reject")
        async def reject_nacos(proposal_id: str, request: Request):
            """Reject a waiting Nacos proposal."""
            return decline_nacos(proposal_id, "REJECTED", request)

        @router.post("/approvals/nacos/{proposal_id}/ignore")
        async def ignore_nacos(proposal_id: str, request: Request):
            """Ignore a waiting Nacos proposal."""
            return decline_nacos(proposal_id, "IGNORED", request)
