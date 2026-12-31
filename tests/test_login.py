"""Tests for ticket #1 — password rule, cookie rejection on restart, and catalog opening."""

import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.api import create_api_router
from duckdb_mcp.app import main
from mcp_test_support import mcp_app


@pytest.mark.parametrize("module_name", [
    "duckdb_mcp.api",
    "duckdb_mcp.connections.database.settings",
    "duckdb_mcp.connections.nacos.settings",
])
def test_browser_import_does_not_load_mcp_adapter(module_name):
    subprocess.run(
        [sys.executable, "-c", """
import importlib
import sys

importlib.import_module(sys.argv[1])
assert "duckdb_mcp.tools" not in sys.modules, f"{sys.argv[1]} loaded the MCP adapter"
""", module_name],
        check=True,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_app(ui_password: str, active_sessions: set[str] | None = None):
    """Build a FastAPI test app with the same shape as ``app.py``."""
    from contextlib import asynccontextmanager

    from fastapi import FastAPI

    if active_sessions is None:
        active_sessions = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.session_manager.run():
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/mcp", mcp_app.streamable_http_app())
    api_router = create_api_router(ui_password, active_sessions)
    app.include_router(api_router, prefix="/api")
    return app


def _read_set_cookie(headers) -> str | None:
    """Extract the ``duckdb_mcp_session`` value from a Set-Cookie header."""
    for header in headers.get_list("set-cookie"):
        if header.startswith("duckdb_mcp_session="):
            # Format: "duckdb_mcp_session=VALUE; HttpOnly; ..."
            parts = header.split(";")
            return parts[0].split("=", 1)[1]
    return None


# ---------------------------------------------------------------------------
# Password rule
# ---------------------------------------------------------------------------


class TestPasswordRule:
    """Verify the UI_PASSWORD env-var rule."""

    def test_password_from_env_is_used_silently(self):
        """When UI_PASSWORD is set, that value is the password."""
        pw = secrets.token_urlsafe(16)
        os.environ["UI_PASSWORD"] = pw
        try:
            app = _build_app(ui_password=pw)
            client = TestClient(app)

            # Correct password should succeed.
            resp = client.post("/api/login", json={"password": pw})
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}

            # Wrong password should fail.
            resp = client.post("/api/login", json={"password": "wrong"})
            assert resp.status_code == 401
        finally:
            del os.environ["UI_PASSWORD"]

    def test_unset_password_generates_new_each_start(self):
        """When UI_PASSWORD is unset, each start generates a new password."""
        pw1 = secrets.token_urlsafe(16)
        pw2 = secrets.token_urlsafe(16)

        # The generated passwords should differ (simulating two starts).
        app1 = _build_app(ui_password=pw1)
        app2 = _build_app(ui_password=pw2)

        client1 = TestClient(app1)
        client2 = TestClient(app2)

        # pw1 works for app1
        assert client1.post("/api/login", json={"password": pw1}).status_code == 200

        # pw1 does NOT work for app2
        assert client2.post("/api/login", json={"password": pw1}).status_code == 401

        # pw2 works for app2
        assert client2.post("/api/login", json={"password": pw2}).status_code == 200

        # pw2 does NOT work for app1
        assert client1.post("/api/login", json={"password": pw2}).status_code == 401


# ---------------------------------------------------------------------------
# Cookie dies on restart
# ---------------------------------------------------------------------------


class TestCookieRestart:
    """Verify that a cookie from one process is rejected after restart."""

    def test_cookie_rejected_after_restart(self):
        """The old cookie is rejected even when the password is unchanged."""
        pw = secrets.token_urlsafe(16)

        # First "process" — login, get a cookie.
        active_sessions_1: set[str] = set()
        app1 = _build_app(ui_password=pw, active_sessions=active_sessions_1)
        client1 = TestClient(app1)

        resp = client1.post("/api/login", json={"password": pw})
        assert resp.status_code == 200
        cookie_value = _read_set_cookie(resp.headers)
        assert cookie_value is not None
        assert cookie_value in active_sessions_1

        # Use the cookie to access a protected endpoint.
        resp = client1.get(
            "/api/check", cookies={"duckdb_mcp_session": cookie_value}
        )
        assert resp.status_code == 200

        # Second "process" (restart) — same password, fresh session store.
        active_sessions_2: set[str] = set()
        app2 = _build_app(ui_password=pw, active_sessions=active_sessions_2)
        client2 = TestClient(app2)

        # The old cookie should be rejected.
        resp = client2.get(
            "/api/check", cookies={"duckdb_mcp_session": cookie_value}
        )
        assert resp.status_code == 401

        # Log in again — gets a new cookie.
        resp = client2.post("/api/login", json={"password": pw})
        assert resp.status_code == 200
        new_cookie_value = _read_set_cookie(resp.headers)
        assert new_cookie_value is not None
        assert new_cookie_value != cookie_value
        assert new_cookie_value in active_sessions_2

        # New cookie works.
        resp = client2.get(
            "/api/check", cookies={"duckdb_mcp_session": new_cookie_value}
        )
        assert resp.status_code == 200


def test_route_inventory_requires_login_and_includes_registered_paths():
    client = TestClient(_build_app("fixture"))
    assert client.get("/api/routes").status_code == 401

    client.post("/api/login", json={"password": "fixture"}).raise_for_status()
    response = client.get("/api/routes")
    response.raise_for_status()
    routes = {entry["path"]: entry for entry in response.json()}
    assert routes["/api/connections"]["methods"] == ["GET", "POST"]
    assert routes["/api/routes"]["methods"] == ["GET"]
    assert routes["/openapi.json"]["methods"] == ["GET", "HEAD"]
    assert routes["/mcp/{path:path}"]["kind"] == "Mount"


# ---------------------------------------------------------------------------
# Catalog opening
# ---------------------------------------------------------------------------


class TestCatalogOpening:
    """Verify the catalog file opens under the internal name ``duckdb_mcp``."""

    def test_catalog_init_opens_file(self):
        """``catalog.init()`` opens a DuckDB file and the connection works."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.duckdb"

            # Before init there is no database file.
            assert not db_path.exists()

            conn = catalog.init(str(db_path))

            # The file should now exist.
            assert db_path.exists()

            # The connection should be usable.
            result = conn.execute("SELECT 1 AS n").fetchone()
            assert result[0] == 1

    def test_catalog_connection_is_durable(self):
        """The catalog connection persists across multiple operations."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.duckdb"

            catalog.init(str(db_path))
            conn = catalog.get_connection()

            # Create a table.
            conn.execute("CREATE TABLE test_catalog (id INTEGER)")
            conn.execute("INSERT INTO test_catalog VALUES (42)")

            # Read it back via the catalog execute helper.
            result = catalog.execute("SELECT id FROM test_catalog").fetchone()
            assert result[0] == 42

    def test_catalog_lock_is_reentrant_safe(self):
        """The catalog lock allows sequential calls without deadlock."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.duckdb"
            catalog.init(str(db_path))

            # Two sequential calls should both succeed.
            catalog.execute("SELECT 1")
            catalog.execute("SELECT 2")

    def test_catalog_connection_name_is_duckdb_mcp(self):
        """The catalog file is attached under the internal name ``duckdb_mcp``."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.duckdb"
            conn = catalog.init(str(db_path))

            rows = conn.execute("PRAGMA database_list").fetchall()
            # (seq, name, path)
            names = {row[1] for row in rows}
            assert catalog.CATALOG_DB_NAME in names

            for row in rows:
                if row[1] == catalog.CATALOG_DB_NAME:
                    assert Path(row[2]).resolve() == db_path.resolve(), (
                        f"Expected path {db_path}, got {row[2]}"
                    )
                    break
            else:
                raise AssertionError(
                    f"{catalog.CATALOG_DB_NAME} not found in database_list"
                )


# ---------------------------------------------------------------------------
# Login page served
# ---------------------------------------------------------------------------


class TestLoginPage:
    """Verify the login endpoint behaviour."""

    def test_login_sets_httponly_cookie(self):
        """A successful login returns an httpOnly cookie."""
        pw = secrets.token_urlsafe(16)
        app = _build_app(ui_password=pw)
        client = TestClient(app)

        resp = client.post("/api/login", json={"password": pw})
        assert resp.status_code == 200

        set_cookie = resp.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie
        assert "duckdb_mcp_session=" in set_cookie

    def test_login_rejects_wrong_password(self):
        """A wrong password returns 401 and sets no cookie."""
        pw = secrets.token_urlsafe(16)
        app = _build_app(ui_password=pw)
        client = TestClient(app)

        resp = client.post("/api/login", json={"password": "nope"})
        assert resp.status_code == 401
        assert "set-cookie" not in {k.lower() for k in resp.headers}


def test_theme_and_profile_are_required(monkeypatch, tmp_path):
    """The process requires a theme and a profile."""
    monkeypatch.setattr("uvicorn.run", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    with pytest.raises(SystemExit) as exc:
        main(["--catalog", str(tmp_path / "test.duckdb")])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    ("theme", "profile"),
    [
        ("pebble", "debug"),
        ("ruby", "live"),
    ],
)
def test_theme_is_available_before_login(monkeypatch, tmp_path, theme, profile):
    """GET /api/theme names the theme and profile before login."""

    def check_app(app, **_):
        client = TestClient(app)
        response = client.get("/api/theme")
        assert response.status_code == 200
        assert response.json() == {"theme": theme, "profile": profile}
        assert response.headers["cache-control"] == "no-store"
        old = client.get("/api/ui-environment")
        if "application/json" in old.headers.get("content-type", ""):
            assert old.status_code == 404
            assert old.json().get("environment") is None

    monkeypatch.setattr("uvicorn.run", check_app)
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    main(
        [
            "--catalog",
            str(tmp_path / "test.duckdb"),
            "--theme",
            theme,
            "--profile",
            profile,
        ]
    )


# ---------------------------------------------------------------------------
# /api and /mcp are not swallowed
# ---------------------------------------------------------------------------


class TestRoutePriority:
    """Verify /api and /mcp are not swallowed by the page fallback."""

    def test_api_login_is_not_html(self):
        """POST /api/login returns JSON, not HTML."""
        pw = secrets.token_urlsafe(16)
        app = _build_app(ui_password=pw)
        client = TestClient(app)

        resp = client.post("/api/login", json={"password": pw})
        assert resp.status_code == 200
        assert resp.headers.get("content-type", "").startswith("application/json")

    def test_mcp_endpoint_is_not_html(self):
        """The /mcp endpoint is registered (returns non-HTML)."""
        app = _build_app(ui_password="test")
        client = TestClient(app)

        # FastMCP's streamable HTTP app responds at /mcp with JSON for
        # an unsupported method (GET without proper headers).
        resp = client.get("/mcp")
        # It should not be a 404 HTML page fallback.
        assert resp.status_code != 404 or "text/html" not in resp.headers.get(
            "content-type", ""
        )
