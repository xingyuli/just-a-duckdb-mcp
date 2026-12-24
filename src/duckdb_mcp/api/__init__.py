"""JSON API adapter — checks the browser cookie."""

import os
import secrets
import threading

from fastapi import APIRouter, HTTPException, Request
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel
from starlette.routing import Mount

from duckdb_mcp import catalog
from duckdb_mcp.run import run_execute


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


class CreateConnectionRequest(BaseModel):
    name: str
    username: str = ""
    host: str
    port: int | None = None
    password_env: str
    allowed_databases: list[str]
    default_schema: str | None = None
    readonly: bool = False
    prod: bool = False


class UpdateConnectionRequest(BaseModel):
    name: str | None = None
    username: str | None = None
    host: str | None = None
    port: int | None = None
    password_env: str | None = None
    allowed_databases: list[str] | None = None
    default_schema: str | None = None
    readonly: bool | None = None
    prod: bool | None = None


def _stored_allowed_databases(names: list[str], default_schema: str | None) -> list[str]:
    """Validate names and return storage order: Default schema, then the rest sorted."""
    if not names:
        raise HTTPException(
            status_code=400, detail="At least one allowed database is required."
        )
    seen: set[str] = set()
    for db in names:
        if not catalog.is_plain_identifier(db):
            raise HTTPException(
                status_code=400,
                detail=f"Database name '{db}' must be a plain identifier: "
                "a letter or underscore, then letters, digits, or underscores.",
            )
        if db in seen:
            raise HTTPException(
                status_code=400,
                detail=f"Allowed database '{db}' is repeated.",
            )
        seen.add(db)
    if not isinstance(default_schema, str) or default_schema not in seen:
        raise HTTPException(
            status_code=400,
            detail="Default must be one of the allowed databases.",
        )
    rest = sorted(name for name in names if name != default_schema)
    return [default_schema, *rest]


def create_api_router(
    ui_password: str,
    active_sessions: set[str],
    wait_registry: dict[str, threading.Event] | None = None,
    wait_results: dict[str, dict] | None = None,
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

        Also expires every ``WAIT_FOR_APPROVAL`` script parked on this token
        and pops their events so any open execute calls unblock.
        """
        _check_cookie(request)

        row = catalog.revoke_token(token_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")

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

    # Stub routes for later tickets — protected by cookie check.
    @router.get("/connections")
    async def list_connections(request: Request):
        """List all connections. Includes ``password_env``, omits the password value."""
        _check_cookie(request)
        return catalog.list_connections()

    @router.post("/connections")
    async def create_connection(body: CreateConnectionRequest, request: Request):
        """Create a new connection. Returns 400 when validation rules are violated."""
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

        # Try to connect
        from duckdb_mcp.run import _attach_connections
        import duckdb

        db = duckdb.connect(":memory:")
        try:
            _attach_connections(db, [temp_conn])
            return {"ok": True}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            db.close()

    @router.patch("/connections/{conn_id}")
    async def update_connection(
        conn_id: str, body: UpdateConnectionRequest, request: Request
    ):
        """Update (rename) a connection, keeping its id. Returns 400 on validation errors."""
        _check_cookie(request)

        existing = catalog.get_connection_by_id(conn_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Connection not found")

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

        # Reload connection rows from catalog (live values).
        connections: list[dict] = []
        for cid in script["connection_ids"]:
            conn = catalog.get_connection_by_id(cid)
            if conn is None:
                reason = f"Connection {cid} not found"
                catalog.update_script_state(script_id, "FAILED", reason=reason)
                event = wait_registry.pop(script_id, None)
                if event:
                    event.set()
                return {"state": "FAILED", "error": reason}

            # Check password_env is set in environment.
            if conn["password_env"] not in os.environ:
                reason = (
                    f"Password environment variable {conn['password_env']} "
                    f"is not set"
                )
                catalog.update_script_state(script_id, "FAILED", reason=reason)
                event = wait_registry.pop(script_id, None)
                if event:
                    event.set()
                return {"state": "FAILED", "error": reason}

            connections.append(conn)

        # Run the stored SQL unchanged.
        try:
            result = run_execute(script["sql"], connections)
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

    return router
