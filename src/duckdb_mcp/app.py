"""Main entry point — builds the FastAPI host and starts the service."""

import argparse
import os
import re
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from duckdb_mcp import catalog, tools
from duckdb_mcp.api import create_api_router
from duckdb_mcp.catalog import module_rows, nacos_proposals
from duckdb_mcp.connections.database import mcp_tools as database_tools
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.database.sql import execute_approved_script
from duckdb_mcp.connections.nacos import mcp_tools as nacos_tools
from duckdb_mcp.connections.nacos import settings as nacos_settings
from duckdb_mcp.connections.nacos.baseline import BaselineCodec
from duckdb_mcp.connections.nacos.review import NacosApprovals

_PROFILE_NAME = re.compile(r"[a-z][a-z0-9-]*")


def _profile_name(value: str) -> str:
    """Require the profile name cli.sh accepts in profile.toml."""
    if _PROFILE_NAME.fullmatch(value) is None:
        raise argparse.ArgumentTypeError(
            "profile must start with a lowercase letter and then use "
            "lowercase letters, digits, or hyphens"
        )
    return value


def main(argv: list[str] | None = None) -> None:
    """Console-script entry point for ``duckdb-mcp``."""
    parser = argparse.ArgumentParser(
        prog="duckdb-mcp",
        description="A local service that runs SQL through DuckDB",
    )
    parser.add_argument(
        "--catalog",
        required=True,
        type=Path,
        help="Path to the catalog .duckdb file",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Listen port (default: 8000)",
    )
    parser.add_argument(
        "--theme",
        required=True,
        choices=("pebble", "ruby"),
        help="Web UI theme",
    )
    parser.add_argument(
        "--profile",
        required=True,
        type=_profile_name,
        help="Profile name shown in the Web UI",
    )
    args = parser.parse_args(argv)

    # --- UI password -----------------------------------------------------------
    ui_password: str
    password_from_env = os.environ.get("UI_PASSWORD")
    if password_from_env is not None:
        ui_password = password_from_env
    else:
        ui_password = secrets.token_urlsafe(16)
        print(ui_password, flush=True)

    # --- Catalog ---------------------------------------------------------------
    catalog.init(str(args.catalog))
    catalog.ensure_tokens_table()
    catalog.ensure_projects_table()
    catalog.ensure_connections_table()
    catalog.ensure_scripts_table()
    catalog.expire_all_waiting_scripts()
    nacos_proposals.initialize()
    # The copy sees rows after waiting-script expiry and Nacos restart recovery.
    module_rows.migrate_open_catalog()
    module_rows.migrate_nacos_connections()

    # --- In-memory state -------------------------------------------------------
    # The wait registry maps script ids -> threading.Event for approval flow.
    wait_registry: dict[str, threading.Event] = {}

    # Wait results maps script ids -> result data (rows, truncated) from approve.
    wait_results: dict[str, dict] = {}
    nacos_approvals = NacosApprovals()

    # Active browser sessions (cookie values).
    active_sessions: set[str] = set()

    # --- Wire wait state into modules ------------------------------------------
    tools.wait_registry = wait_registry
    tools.wait_results = wait_results

    # --- Built-in connection packages -----------------------------------------
    mcp_app = tools.create_mcp_server({
        "database": database_settings.describe_resources,
        "nacos": nacos_settings.describe_resources,
    })
    database_tools.register_tools(mcp_app)
    nacos_tools.register_tools(mcp_app, BaselineCodec(), nacos_approvals)
    api_router = create_api_router(
        ui_password,
        active_sessions,
        wait_registry,
        wait_results,
        execute_approved=execute_approved_script,
        nacos_approvals=nacos_approvals,
    )

    # --- FastAPI app with MCP lifespan -----------------------------------------
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.session_manager.run():
            try:
                yield
            finally:
                await nacos_approvals.drain()

    app = FastAPI(lifespan=lifespan)

    # /mcp and /api must be registered BEFORE the frontend fallback so that
    # the SPA catch-all does not swallow them.
    app.add_route(
        "/mcp",
        mcp_app.streamable_http_app(streamable_http_path="/mcp"),
        methods=["GET", "POST", "DELETE"],
        name="mcp",
    )
    app.include_router(api_router, prefix="/api")

    @app.get("/api/theme")
    async def theme():
        """Return the theme and profile name for the sign-in page and Web UI."""
        return JSONResponse(
            {"theme": args.theme, "profile": args.profile},
            headers={"Cache-Control": "no-store"},
        )

    # --- Frontend (Vite build) -------------------------------------------------
    dist_dir = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"

    if dist_dir.is_dir():
        # Serve static assets (JS, CSS, etc.) at /assets/...
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        index_html = dist_dir / "index.html"

        @app.get("/")
        async def root():
            if not index_html.is_file():
                return HTMLResponse(status_code=404, content="Not found")
            return FileResponse(index_html)

        # Catch-all SPA fallback: serve index.html for every unmatched GET.
        @app.get("/{full_path:path}")
        async def spa_fallback(full_path: str, request: Request):
            if not index_html.is_file():
                return HTMLResponse(status_code=404, content="Not found")
            return FileResponse(index_html)

    # --- Start ----------------------------------------------------------------
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1)


if __name__ == "__main__":
    main()
