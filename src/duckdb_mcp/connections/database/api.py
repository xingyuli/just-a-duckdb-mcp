"""Browser handlers for database connection settings and script review."""

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request

from duckdb_mcp import catalog

from . import scripts, settings, sql
from .review import DatabaseApprovals


async def create_connection(body: settings.CreateConnectionRequest) -> dict:
    try:
        return settings.create_connection(settings.create_settings(body))
    except catalog.CatalogError:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def update_connection(connection_id: str, body: settings.UpdateConnectionRequest) -> dict | None:
    current = settings.get_saved_connection(connection_id)
    if current is None:
        return None

    try:
        return settings.update_connection(connection_id, settings.update_settings(body, current))
    except catalog.CatalogError:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def register_routes(
    router: APIRouter, check_cookie: Callable[[Request], None], approvals: DatabaseApprovals,
) -> None:
    @router.post("/connections/test")
    async def test_connection(body: settings.CreateConnectionRequest, request: Request):
        """Test a database connection without saving it."""
        check_cookie(request)
        try:
            sql.test_connection(settings.create_settings(body))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    def decision(result: dict | None, changed: bool) -> dict:
        if result is None:
            raise HTTPException(status_code=404, detail="Script not found")
        if not changed:
            raise HTTPException(
                status_code=409,
                detail=f"Script is in state {result['state']}, not WAIT_FOR_APPROVAL",
            )
        return result

    @router.get("/scripts")
    async def list_scripts(request: Request):
        """List all scripts ordered by created_at DESC."""
        check_cookie(request)
        return scripts.list_all()

    @router.post("/scripts/{script_id}/approve")
    async def approve_script(script_id: str, request: Request):
        """Approve a waiting script and run its SQL against live connections."""
        check_cookie(request)
        return decision(*approvals.approve(script_id))

    @router.post("/scripts/{script_id}/reject")
    async def reject_script(script_id: str, request: Request):
        """Reject a waiting script with a reason."""
        check_cookie(request)
        body = await request.json()
        return decision(*approvals.decline(script_id, "REJECTED", body.get("reason", "")))

    @router.post("/scripts/{script_id}/ignore")
    async def ignore_script(script_id: str, request: Request):
        """Ignore a waiting script while its submitting call is open."""
        check_cookie(request)
        if not approvals.has_waiter(script_id):
            raise HTTPException(
                status_code=409,
                detail="Script is no longer waiting (event not found in registry)",
            )
        return decision(*approvals.decline(script_id, "IGNORED"))
