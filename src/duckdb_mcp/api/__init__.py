"""JSON API adapter — checks the browser cookie."""

import secrets
import threading
from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel
from starlette.routing import Mount

from duckdb_mcp import catalog
from duckdb_mcp.catalog import nacos_proposals
from duckdb_mcp.connections.database.settings import (
    CreateConnectionRequest,
    UpdateConnectionRequest,
    stored_allowed_databases,
)
from duckdb_mcp.connections.database.sql import (
    execute_approved_script,
    test_connection as test_database_connection,
)
from duckdb_mcp.connections.nacos import settings as nacos_settings
from duckdb_mcp.connections.nacos.client import NacosError
from duckdb_mcp.connections.nacos.review import NacosApprovals, outcome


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


def _stored_allowed_databases(names: list[str], default_schema: str | None) -> list[str]:
    try:
        return stored_allowed_databases(names, default_schema)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def create_api_router(
    ui_password: str,
    active_sessions: set[str],
    wait_registry: dict[str, threading.Event] | None = None,
    wait_results: dict[str, dict] | None = None,
    *,
    execute_approved: Callable[[dict], dict] = execute_approved_script,
    nacos_approvals: NacosApprovals | None = None,
) -> APIRouter:
    """Create the ``/api`` router wired to the login password and session store."""

    if wait_registry is None:
        wait_registry = {}
    if wait_results is None:
        wait_results = {}

    router = APIRouter()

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

        if nacos_approvals is not None:
            nacos_approvals.wake_completed()

        # Expire all waiting scripts for this token and unblock their events.
        expired_ids = catalog.expire_scripts_for_token(token_id)
        for sid in expired_ids:
            event = wait_registry.pop(sid, None)
            if event:
                event.set()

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

    @router.get("/connections")
    async def list_connections(request: Request):
        """List all connections. Includes ``password_env``, omits the password value."""
        _check_cookie(request)
        return [
            nacos_settings.browser_connection(connection)
            if catalog.connection_type(connection) == "nacos" else connection
            for connection in catalog.list_connections()
        ]

    @router.post("/connections")
    async def create_connection(
        body: CreateConnectionRequest | nacos_settings.CreateNacosConnectionRequest,
        request: Request,
    ):
        """Create a new connection. Returns 400 when validation rules are violated."""
        _check_cookie(request)

        if isinstance(body, nacos_settings.CreateNacosConnectionRequest):
            try:
                return await nacos_settings.save_connection(body)
            except (catalog.CatalogError, NacosError) as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

        # --- Validate plain identifiers -----------------------------------
        if not catalog.is_plain_identifier(body.name):
            raise HTTPException(
                status_code=400,
                detail="Connection name must be a plain identifier: "
                "a letter or underscore, then letters, digits, or underscores.",
            )

        # --- Required fields -----------------------------------------------
        if not body.host.strip():
            raise HTTPException(status_code=400, detail="host is required.")

        if not body.password_env.strip():
            raise HTTPException(status_code=400, detail="password_env is required.")

        if not body.username.strip():
            raise HTTPException(status_code=400, detail="username is required.")

        allowed_databases = _stored_allowed_databases(
            body.allowed_databases, body.default_schema
        )

        # --- Normalize port ------------------------------------------------
        port = body.port if body.port is not None else 3306

        # --- Unique name ---------------------------------------------------
        for existing in catalog.list_connections():
            if existing["name"] == body.name:
                raise HTTPException(
                    status_code=400,
                    detail=f"A connection named '{body.name}' already exists.",
                )

        try:
            conn = catalog.create_connection(
                name=body.name,
                host=body.host.strip(),
                port=port,
                password_env=body.password_env.strip(),
                allowed_databases=allowed_databases,
                username=body.username,
                readonly=body.readonly,
                prod=body.prod,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return conn

    @router.post("/connections/nacos/namespaces")
    async def discover_nacos_namespaces(
        body: nacos_settings.NamespaceDiscoveryRequest, request: Request
    ):
        """Discover namespaces using the draft Nacos Console settings."""
        _check_cookie(request)
        try:
            return await nacos_settings.discover_namespaces(body)
        except NacosError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    @router.post("/connections/test")
    async def test_connection(body: CreateConnectionRequest, request: Request):
        """Test a connection without saving it."""
        _check_cookie(request)

        # --- Validate plain identifiers -----------------------------------
        if not catalog.is_plain_identifier(body.name):
            raise HTTPException(
                status_code=400,
                detail="Connection name must be a plain identifier: "
                "a letter or underscore, then letters, digits, or underscores.",
            )

        # --- Required fields -----------------------------------------------
        if not body.host.strip():
            raise HTTPException(status_code=400, detail="host is required.")

        if not body.password_env.strip():
            raise HTTPException(status_code=400, detail="password_env is required.")

        if not body.username.strip():
            raise HTTPException(status_code=400, detail="username is required.")

        allowed_databases = _stored_allowed_databases(
            body.allowed_databases, body.default_schema
        )

        # --- Normalize port ------------------------------------------------
        port = body.port if body.port is not None else 3306

        # Build a temporary connection dict
        temp_conn = {
            "name": body.name,
            "host": body.host.strip(),
            "port": port,
            "username": body.username.strip(),
            "password_env": body.password_env.strip(),
            "allowed_databases": allowed_databases,
            "default_schema": allowed_databases[0],
            "readonly": body.readonly,
        }

        try:
            test_database_connection(temp_conn)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.patch("/connections/{conn_id}")
    async def update_connection(
        conn_id: str,
        body: UpdateConnectionRequest | nacos_settings.UpdateNacosConnectionRequest,
        request: Request,
    ):
        """Update (rename) a connection, keeping its id. Returns 400 on validation errors."""
        _check_cookie(request)

        existing = catalog.get_connection_by_id(conn_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Connection not found")

        is_nacos = catalog.connection_type(existing) == "nacos"
        if isinstance(body, nacos_settings.UpdateNacosConnectionRequest):
            if not is_nacos:
                raise HTTPException(status_code=400, detail="Use the saved connection type when editing.")
            try:
                saved = await nacos_settings.save_connection(body, previous=existing)
            except (catalog.CatalogError, NacosError) as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
            if nacos_approvals is not None:
                nacos_approvals.wake_completed()
            return saved
        if is_nacos:
            raise HTTPException(status_code=400, detail="Use the saved connection type when editing.")

        # --- Validate plain identifiers when provided ---------------------
        if body.name is not None and not catalog.is_plain_identifier(body.name):
            raise HTTPException(
                status_code=400,
                detail="Connection name must be a plain identifier: "
                "a letter or underscore, then letters, digits, or underscores.",
            )

        allowed_for_update = None
        if body.allowed_databases is not None or body.default_schema is not None:
            names = (
                body.allowed_databases
                if body.allowed_databases is not None
                else existing["allowed_databases"]
            )
            default = (
                body.default_schema
                if body.default_schema is not None
                else existing["default_schema"]
            )
            allowed_for_update = _stored_allowed_databases(names, default)

        # --- Unique name check when renaming ------------------------------
        if body.name is not None and body.name != existing["name"]:
            for conn in catalog.list_connections():
                if conn["name"] == body.name:
                    raise HTTPException(
                        status_code=400,
                        detail=f"A connection named '{body.name}' already exists.",
                    )

        try:
            updated = catalog.update_connection(
                conn_id=conn_id,
                name=body.name,
                username=body.username,
                host=body.host.strip() if body.host is not None else None,
                port=body.port,
                password_env=(
                    body.password_env.strip()
                    if body.password_env is not None
                    else None
                ),
                allowed_databases=allowed_for_update,
                readonly=body.readonly,
                prod=body.prod,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if updated is None:
            raise HTTPException(status_code=404, detail="Connection not found")

        return updated

    # ------------------------------------------------------------------
    # Scripts routes — all cookie-protected, bearer rejected
    # ------------------------------------------------------------------

    @router.get("/scripts")
    async def list_scripts(request: Request):
        """List all scripts ordered by created_at DESC."""
        _check_cookie(request)
        return catalog.list_scripts()

    @router.post("/scripts/{script_id}/approve")
    async def approve_script(script_id: str, request: Request):
        """Approve a waiting script and run its SQL against live connections."""
        _check_cookie(request)

        script = catalog.get_script(script_id)
        if script is None:
            raise HTTPException(status_code=404, detail="Script not found")

        if script["state"] != "WAIT_FOR_APPROVAL":
            raise HTTPException(
                status_code=409,
                detail=f"Script is in state {script['state']}, not WAIT_FOR_APPROVAL",
            )

        try:
            result = execute_approved(script)
        except Exception as exc:
            reason = str(exc)
            catalog.update_script_state(script_id, "FAILED", reason=reason)
            event = wait_registry.pop(script_id, None)
            if event:
                event.set()
            return {"state": "FAILED", "error": reason}

        # Store the result rows for the waiting execute tool.
        wait_results[script_id] = result

        catalog.update_script_state(
            script_id, "APPROVED", executed_sql=script["sql"]
        )

        event = wait_registry.pop(script_id, None)
        if event:
            event.set()

        if result.get("rows") is not None:
            return {
                "state": "APPROVED",
                "rows": result["rows"],
                "truncated": result.get("truncated", False),
            }
        return {"state": "APPROVED"}

    @router.post("/scripts/{script_id}/reject")
    async def reject_script(script_id: str, request: Request):
        """Reject a waiting script with a reason."""
        _check_cookie(request)

        body = await request.json()
        reason = body.get("reason", "")

        script = catalog.get_script(script_id)
        if script is None:
            raise HTTPException(status_code=404, detail="Script not found")

        if script["state"] != "WAIT_FOR_APPROVAL":
            raise HTTPException(
                status_code=409,
                detail=f"Script is in state {script['state']}, not WAIT_FOR_APPROVAL",
            )

        catalog.update_script_state(script_id, "REJECTED", reason=reason)

        event = wait_registry.pop(script_id, None)
        if event:
            event.set()

        return {"state": "REJECTED", "reason": reason}

    @router.post("/scripts/{script_id}/ignore")
    async def ignore_script(script_id: str, request: Request):
        """Ignore a waiting script. Only available while the execute call is open."""
        _check_cookie(request)

        # Ignore is only available while the call is open (event still in registry).
        event = wait_registry.get(script_id)
        if event is None:
            raise HTTPException(
                status_code=409,
                detail="Script is no longer waiting (event not found in registry)",
            )

        script = catalog.get_script(script_id)
        if script is None:
            raise HTTPException(status_code=404, detail="Script not found")

        if script["state"] != "WAIT_FOR_APPROVAL":
            raise HTTPException(
                status_code=409,
                detail=f"Script is in state {script['state']}, not WAIT_FOR_APPROVAL",
            )

        catalog.update_script_state(script_id, "IGNORED")

        wait_registry.pop(script_id, None)
        event.set()

        return {"state": "IGNORED"}

    @router.get("/approvals")
    async def list_approvals(request: Request):
        """List pending and completed approvals across connection types."""
        _check_cookie(request)
        names = {row["id"]: row["name"] for row in catalog.list_connections()}
        entries = [
            {"kind": "database", **script, "connection_names": [
                names.get(connection_id, connection_id) for connection_id in script["connection_ids"]
            ]}
            for script in catalog.list_scripts()
        ]
        if nacos_approvals is not None:
            entries.extend({"kind": "nacos", **proposal} for proposal in nacos_proposals.list_all())
        return sorted(entries, key=lambda entry: entry["created_at"], reverse=True)

    if nacos_approvals is not None:
        @router.get("/approvals/nacos/{proposal_id}")
        async def nacos_review(proposal_id: str, request: Request):
            """Get Nacos approval metadata and the content diff while it is waiting."""
            _check_cookie(request)
            proposal = nacos_approvals.detail(proposal_id)
            if proposal is None:
                raise HTTPException(status_code=404, detail="Nacos proposal not found")
            return JSONResponse(jsonable_encoder(proposal), headers={"Cache-Control": "no-store"})

        @router.post("/approvals/nacos/{proposal_id}/approve")
        async def approve_nacos(proposal_id: str, request: Request):
            """Claim and publish a waiting Nacos proposal, or return its current outcome."""
            _check_cookie(request)
            proposal = await nacos_approvals.approve(proposal_id)
            if proposal is None:
                raise HTTPException(status_code=404, detail="Nacos proposal not found")
            return outcome(proposal)

        def decline_nacos(proposal_id: str, state: str, request: Request) -> dict:
            _check_cookie(request)
            proposal = nacos_approvals.finish(proposal_id, state)
            if proposal is None:
                if nacos_proposals.get(proposal_id) is None:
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

    return router
