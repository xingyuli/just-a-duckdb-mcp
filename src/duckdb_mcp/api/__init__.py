"""JSON API adapter — checks the browser cookie."""

import secrets

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from duckdb_mcp import catalog


class LoginRequest(BaseModel):
    password: str


class LoginResponse(BaseModel):
    ok: bool


class CreateTokenRequest(BaseModel):
    name: str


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

    @router.post("/login", response_model=LoginResponse)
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
        _check_cookie(request)
        return []

    @router.get("/scripts")
    async def list_scripts(request: Request):
        _check_cookie(request)
        return []

    return router