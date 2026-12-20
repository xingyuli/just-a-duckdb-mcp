"""JSON API adapter — checks the browser cookie."""

import secrets

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from duckdb_mcp import catalog


class LoginRequest(BaseModel):
    password: str


class CreateTokenRequest(BaseModel):
    name: str


class CreateConnectionRequest(BaseModel):
    name: str
    username: str = ""
    host: str
    port: int | None = None
    password_env: str
    allowed_databases: list[str]
    readonly: bool = False
    prod: bool = False


class UpdateConnectionRequest(BaseModel):
    name: str | None = None
    username: str | None = None
    host: str | None = None
    port: int | None = None
    password_env: str | None = None
    allowed_databases: list[str] | None = None
    readonly: bool | None = None
    prod: bool | None = None


def create_api_router(
    ui_password: str,
    active_sessions: set[str],
) -> APIRouter:
    """Create the ``/api`` router wired to the login password and session store."""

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
        """Create a new MCP token. The secret is shown only in this response."""
        _check_cookie(request)
        return catalog.create_token(body.name)

    @router.post("/tokens/{token_id}/revoke")
    async def revoke_token(token_id: str, request: Request):
        """Revoke a token, keeping the row and setting ``revoked_at``."""
        _check_cookie(request)

        row = catalog.revoke_token(token_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Token not found")
        return row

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

        for db in body.allowed_databases:
            if not catalog.is_plain_identifier(db):
                raise HTTPException(
                    status_code=400,
                    detail=f"Database name '{db}' must be a plain identifier: "
                    "a letter or underscore, then letters, digits, or underscores.",
                )

        # --- Required fields -----------------------------------------------
        if not body.host.strip():
            raise HTTPException(status_code=400, detail="host is required.")

        if not body.password_env.strip():
            raise HTTPException(status_code=400, detail="password_env is required.")

        if not body.username.strip():
            raise HTTPException(status_code=400, detail="username is required.")

        if not body.allowed_databases:
            raise HTTPException(
                status_code=400, detail="At least one allowed database is required."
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
                allowed_databases=body.allowed_databases,
                username=body.username,
                readonly=body.readonly,
                prod=body.prod,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return conn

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

        if body.allowed_databases is not None:
            if not body.allowed_databases:
                raise HTTPException(
                    status_code=400,
                    detail="At least one allowed database is required.",
                )
            for db in body.allowed_databases:
                if not catalog.is_plain_identifier(db):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Database name '{db}' must be a plain identifier: "
                        "a letter or underscore, then letters, digits, or underscores.",
                    )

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
                allowed_databases=body.allowed_databases,
                readonly=body.readonly,
                prod=body.prod,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if updated is None:
            raise HTTPException(status_code=404, detail="Connection not found")

        return updated

    @router.get("/scripts")
    async def list_scripts(request: Request):
        _check_cookie(request)
        return []

    return router