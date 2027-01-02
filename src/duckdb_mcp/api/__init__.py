"""JSON API adapter — checks the browser cookie."""

import asyncio
import secrets
from contextlib import asynccontextmanager
from typing import Union

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.routing import Mount

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals
from duckdb_mcp.catalog.connections import list_saved
from duckdb_mcp.connections import (
    ApprovalAction, ConnectionModule, ConnectionOperationError, DraftOperation, built_in_modules,
)


class LoginRequest(BaseModel):
    password: str


class CreateTokenRequest(BaseModel):
    name: str
    project_id: str | None = None


class RenameTokenRequest(BaseModel):
    name: str


class CreateProjectRequest(BaseModel):
    path: str


class UpdateProjectRequest(BaseModel):
    path: str


class ApprovalDecisionRequest(BaseModel):
    action: ApprovalAction
    reason: str | None = None


def _draft_handler(connection_types: set[str], operations: dict[str, DraftOperation]):
    by_request = {operation.request: operation for operation in operations.values()}
    adapter = TypeAdapter(Union[tuple(by_request)]) if by_request else None

    async def run(body: dict) -> dict | list[dict]:
        connection_type = body.get("connection_type")
        known_type = isinstance(connection_type, str) and connection_type in connection_types
        if adapter is None or (known_type and connection_type not in operations):
            raise HTTPException(status_code=400, detail="This connection type does not support this operation.")

        try:
            if known_type:
                operation = operations[connection_type]
                draft = operation.request.model_validate(body)
            else:
                draft = adapter.validate_python(body)
                operation = by_request[type(draft)]
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_context=False, include_url=False)
            raise HTTPException(status_code=422, detail=errors) from exc

        try:
            return await operation.run(draft)
        except ConnectionOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return run


def create_api_router(
    ui_password: str,
    active_sessions: set[str],
    *,
    modules: tuple[ConnectionModule, ...] | None = None,
) -> APIRouter:
    """Create the ``/api`` router for the session store and registered modules."""

    if modules is None:
        modules = built_in_modules()
    modules_by_type = {module.connection_type: module for module in modules}
    connection_stores = {module.connection_type: module.connection_store for module in modules}
    proposal_stores = {module.connection_type: module.proposal_store for module in modules}
    modules_by_create_request = {module.create_request: module for module in modules}
    CreateConnection = Union[tuple(modules_by_create_request)]
    UpdateConnection = Union[tuple(module.update_request for module in modules)]
    connection_types = set(modules_by_type)
    test_draft = _draft_handler(connection_types, {
        module.connection_type: module.test_draft for module in modules if module.test_draft is not None
    })
    discover_draft = _draft_handler(connection_types, {
        module.connection_type: module.discover_draft_resources
        for module in modules if module.discover_draft_resources is not None
    })

    @asynccontextmanager
    async def lifespan(_app):
        loop = asyncio.get_running_loop()

        def schedule_wakeup(connection_type: str, proposal_id: str) -> None:
            module = modules_by_type.get(connection_type)
            if module is not None:
                loop.call_soon_threadsafe(module.wake_waiter, proposal_id)

        with proposals.watch_invalidations(schedule_wakeup):
            yield

    router = APIRouter(lifespan=lifespan)

    def _check_cookie(request: Request) -> None:
        """Reject requests that lack a valid session cookie."""
        session_id = request.cookies.get("duckdb_mcp_session")
        if session_id is None or session_id not in active_sessions:
            raise HTTPException(status_code=401, detail="Not authenticated")

    @router.post("/login")
    async def login(body: LoginRequest):
        """Validate the UI password and issue a session cookie."""
        from fastapi.responses import JSONResponse

        if body.password != ui_password:
            raise HTTPException(status_code=401, detail="Invalid password")

        session_id = secrets.token_urlsafe(32)
        active_sessions.add(session_id)

        response = JSONResponse(content={"ok": True})
        response.set_cookie(
            key="duckdb_mcp_session",
            value=session_id,
            httponly=True,
            samesite="lax",
        )
        return response

    @router.post("/logout")
    async def logout(request: Request):
        """Remove the session cookie from memory."""
        from fastapi.responses import JSONResponse

        session_id = request.cookies.get("duckdb_mcp_session")
        if session_id:
            active_sessions.discard(session_id)

        response = JSONResponse(content={"ok": True})
        response.delete_cookie(key="duckdb_mcp_session")
        return response

    @router.get("/check")
    async def check_session(request: Request):
        """Return whether the current session is valid."""
        _check_cookie(request)
        return {"ok": True}

    @router.get("/routes")
    async def list_routes(request: Request):
        """Return the registered server paths and their HTTP methods."""
        _check_cookie(request)
        routes: dict[tuple[str, str], set[str]] = {}
        for route in iter_route_contexts(request.app.routes):
            if route.path is None:
                continue
            path = route.path
            kind = "HTTP"
            if isinstance(route.original_route, Mount):
                path += "/{path:path}"
                kind = "Mount"
            routes.setdefault((path, kind), set()).update(route.methods or ())

        return [
            {"path": path, "methods": sorted(methods), "kind": kind}
            for (path, kind), methods in sorted(routes.items())
        ]

    # ------------------------------------------------------------------
    # Token routes — all cookie-protected
    # ------------------------------------------------------------------

    @router.get("/tokens")
    async def list_tokens(request: Request):
        """List all tokens. Does not expose the secret or hash."""
        _check_cookie(request)
        return catalog.list_tokens()

    @router.post("/tokens")
    async def create_token(body: CreateTokenRequest, request: Request):
        """Create a general or project token. The secret is shown only here."""
        _check_cookie(request)
        try:
            return catalog.create_token(body.name, body.project_id)
        except catalog.CatalogError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/tokens/{token_id}/revoke")
    async def revoke_token(token_id: str, request: Request):
        """Revoke a token, keeping the row and setting ``revoked_at``.

        Also expires this token's waiting approvals and wakes their MCP calls.
        """
        _check_cookie(request)

        row = catalog.revoke_token(token_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")

        return row

    @router.patch("/tokens/{token_id}")
    async def rename_token(token_id: str, body: RenameTokenRequest, request: Request):
        """Rename a token. The public id changes with the name when it is free."""
        _check_cookie(request)
        try:
            row = catalog.rename_token(token_id, body.name)
        except catalog.CatalogError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")
        return row

    @router.get("/projects")
    async def list_projects(request: Request):
        """List projects with the number of tokens that name each one."""
        _check_cookie(request)
        return catalog.list_projects()

    @router.post("/projects")
    async def create_project(body: CreateProjectRequest, request: Request):
        """Record a project path and assign its id."""
        _check_cookie(request)
        try:
            return catalog.create_project(body.path)
        except catalog.CatalogError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.patch("/projects/{project_id}")
    async def update_project(project_id: str, body: UpdateProjectRequest, request: Request):
        """Replace a project's path. The id stays the same."""
        _check_cookie(request)
        try:
            row = catalog.update_project_path(project_id, body.path)
        except catalog.CatalogError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if row is None:
            raise HTTPException(status_code=404, detail="Project not found")
        return row

    @router.delete("/projects/{project_id}", status_code=204)
    async def delete_project(project_id: str, request: Request) -> None:
        """Delete a project that no token names."""
        _check_cookie(request)
        outcome = catalog.delete_project(project_id)
        if outcome == "has_tokens":
            raise HTTPException(
                status_code=409,
                detail="Delete the tokens for this project first.",
            )
        if outcome == "missing":
            raise HTTPException(status_code=404, detail="Project not found")

    @router.delete("/tokens/{token_id}", status_code=204)
    async def delete_token(token_id: str, request: Request) -> None:
        """Permanently delete a revoked MCP token."""
        _check_cookie(request)
        outcome = catalog.delete_revoked_token(token_id)
        if outcome == "active":
            raise HTTPException(status_code=409, detail="Revoke this token before deleting it.")
        if outcome == "missing":
            raise HTTPException(status_code=404, detail="Token not found")

    @router.post("/connections/test")
    async def test_connection(body: dict, request: Request):
        """Test draft settings through the registered connection type."""
        _check_cookie(request)
        return await test_draft(body)

    @router.post("/connections/resources")
    async def discover_connection_resources(body: dict, request: Request):
        """Discover selectable resources without saving the draft connection."""
        _check_cookie(request)
        return await discover_draft(body)

    @router.get("/connections")
    async def list_connections(request: Request):
        """List all connections. Includes ``password_env``, omits the password value."""
        _check_cookie(request)
        def read(db):
            return [
                modules_by_type[saved["connection_type"]].browser_connection(saved)
                for saved in list_saved(db, connection_stores)
            ]

        return catalog.transaction(read)

    @router.post("/connections")
    async def create_connection(body: CreateConnection, request: Request):
        """Create a new connection. Returns 400 when validation rules are violated."""
        _check_cookie(request)

        module = modules_by_create_request[type(body)]
        try:
            fields = await module.prepare_settings(body, None)
            saved = module.connection_store.create(fields)
        except (catalog.CatalogError, ConnectionOperationError) as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return module.browser_connection(saved)

    @router.patch("/connections/{conn_id}")
    async def update_connection(
        conn_id: str,
        body: UpdateConnection,
        request: Request,
    ):
        """Update (rename) a connection, keeping its id. Returns 400 on validation errors."""
        _check_cookie(request)

        def read(db):
            parent = catalog.get_connection_by_id(conn_id, db=db)
            if parent is None:
                raise HTTPException(status_code=404, detail="Connection not found")
            module = modules_by_type.get(parent["connection_type"])
            if module is None or not isinstance(body, module.update_request):
                raise HTTPException(status_code=400, detail="Use the saved connection type when editing.")
            return module, module.connection_store.load(db, parent)

        module, previous = catalog.transaction(read)
        if previous is None:
            raise HTTPException(status_code=404, detail="Connection not found")

        try:
            fields = await module.prepare_settings(body, previous)
            updated = module.connection_store.update(conn_id, fields, expected=previous)
        except (catalog.CatalogError, ConnectionOperationError) as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

        return module.browser_connection(updated)

    @router.delete("/connections/{conn_id}", status_code=204)
    async def delete_connection(conn_id: str, request: Request) -> None:
        """Delete a saved connection using its connection module."""
        _check_cookie(request)
        existing = catalog.get_connection_by_id(conn_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Connection not found")
        module = modules_by_type.get(existing["connection_type"])
        if module is None:
            raise HTTPException(status_code=400, detail="Use the saved connection type when editing.")
        try:
            deleted = module.connection_store.delete(conn_id)
        except catalog.CatalogError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Connection not found")

    @router.get("/approvals")
    async def list_approvals(request: Request):
        """List pending and completed approvals across connection types."""
        _check_cookie(request)
        return catalog.transaction(lambda db: proposals.list_summaries(db, proposal_stores))

    def approval_lookup(db, proposal_id: str) -> tuple[ConnectionModule, dict]:
        proposal = proposals.get(db, proposal_id)
        module = modules_by_type.get(proposal["connection_type"]) if proposal is not None else None
        if module is None:
            raise HTTPException(status_code=404, detail="Proposal not found")
        return module, proposal

    @router.get("/approvals/{proposal_id}")
    async def approval_detail(proposal_id: str, request: Request, response: Response):
        """Get a proposal's type-specific review details from the shared queue."""
        _check_cookie(request)
        def read(db):
            module, parent = approval_lookup(db, proposal_id)
            return module, module.proposal_store.details(db, [parent])[0]

        module, saved = catalog.transaction(read)
        response.headers["Cache-Control"] = "no-store"
        return {**module.approval_detail(saved), "kind": module.connection_type}

    @router.post(
        "/approvals/{proposal_id}/decision",
        responses={202: {"description": "Approval recorded and execution in progress"}},
    )
    async def decide_approval(proposal_id: str, body: ApprovalDecisionRequest, request: Request, response: Response):
        """Resolve the proposal's stored type, then apply the requested decision."""
        _check_cookie(request)
        module, _ = catalog.transaction(lambda db: approval_lookup(db, proposal_id))
        try:
            result = await module.decide_approval(proposal_id, body.action, body.reason)
            if result["status"] == "RUNNING":
                response.status_code = 202
            return result
        except ConnectionOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return router
