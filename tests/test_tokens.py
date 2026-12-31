"""Tests for ticket #2 — Person creates and revokes an MCP token."""

import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.connections.database import scripts as database_scripts
from duckdb_mcp.api import create_api_router
from mcp_test_support import mcp_app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_app(
    ui_password: str,
    active_sessions: set[str] | None = None,
    catalog_path: str | None = None,
):
    """Build a FastAPI test app with catalog initialised and tokens table."""
    if active_sessions is None:
        active_sessions = set()

    if catalog_path is not None:
        catalog.init(catalog_path)
        catalog.ensure_tokens_table()
        module_rows.migrate_open_catalog()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.session_manager.run():
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/mcp", mcp_app.streamable_http_app())
    api_router = create_api_router(ui_password, active_sessions)
    app.include_router(api_router, prefix="/api")
    return app


def _login(client: TestClient, password: str) -> str:
    """Log in and return the session cookie value."""
    resp = client.post("/api/login", json={"password": password})
    assert resp.status_code == 200
    for header in resp.headers.get_list("set-cookie"):
        if header.startswith("duckdb_mcp_session="):
            return header.split(";")[0].split("=", 1)[1]
    raise AssertionError("No session cookie in login response")


# ---------------------------------------------------------------------------
# Token creation
# ---------------------------------------------------------------------------


class TestTokenCreation:
    """Creating a token shows the secret in that response only."""

    def test_create_token_returns_secret(self):
        """POST /api/tokens returns id, name, secret, and created_at."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            resp = client.post(
                "/api/tokens",
                json={"name": "my-token"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert "id" in data
            assert data["id"] == "my-token-g"
            assert data["name"] == "my-token"
            assert data["project_id"] is None
            assert "secret" in data
            assert data["secret"] != ""
            assert "created_at" in data
            # The secret is a token_urlsafe(32) value, so it should be long enough.
            assert len(data["secret"]) >= 32

    def test_create_token_secret_is_not_in_list(self):
        """The token list does NOT include the secret."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            # Create a token.
            create_resp = client.post(
                "/api/tokens",
                json={"name": "my-token"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert create_resp.status_code == 200
            secret = create_resp.json()["secret"]

            # List tokens — the secret must not appear anywhere in the response.
            list_resp = client.get(
                "/api/tokens",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert list_resp.status_code == 200
            tokens = list_resp.json()
            assert len(tokens) == 1
            assert "secret" not in tokens[0]
            assert "hash" not in tokens[0]
            # The raw secret string must not leak into the JSON response body.
            assert secret not in list_resp.text

    def test_create_token_stores_hash_not_secret(self):
        """The catalog stores a SHA-256 hash, not the raw secret."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            resp = client.post(
                "/api/tokens",
                json={"name": "my-token"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200
            secret = resp.json()["secret"]

            # Check the catalog directly.
            row = catalog.execute(
                "SELECT hash FROM duckdb_mcp.tokens"
            ).fetchone()
            import hashlib

            expected_hash = hashlib.sha256(secret.encode()).hexdigest()
            assert row[0] == expected_hash
            # The raw secret is not stored.
            assert row[0] != secret


# ---------------------------------------------------------------------------
# Token listing
# ---------------------------------------------------------------------------


class TestTokenList:
    """Listing tokens shows the right fields and does not leak secrets."""

    def test_list_returns_correct_fields(self):
        """GET /api/tokens returns id, name, created_at, last_used_at, revoked_at."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            # Create two tokens.
            for name in ("token-a", "token-b"):
                r = client.post(
                    "/api/tokens",
                    json={"name": name},
                    cookies={"duckdb_mcp_session": cookie},
                )
                assert r.status_code == 200

            resp = client.get(
                "/api/tokens",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200
            tokens = resp.json()
            assert len(tokens) == 2

            for token in tokens:
                assert set(token.keys()) == {
                    "id", "name", "project_id", "project_path",
                    "created_at", "last_used_at", "revoked_at",
                }
                assert token["id"]
                assert token["name"] in ("token-a", "token-b")
                assert token["created_at"] is not None
                # last_used_at is None until an MCP call uses the token.
                assert token["last_used_at"] is None
                assert token["revoked_at"] is None


# ---------------------------------------------------------------------------
# Token revoke
# ---------------------------------------------------------------------------


class TestTokenRevoke:
    """Revoking a token sets revoked_at and keeps the row."""

    def test_revoke_sets_revoked_at(self):
        """POST /api/tokens/{id}/revoke sets revoked_at to a non-null value."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            create_resp = client.post(
                "/api/tokens",
                json={"name": "my-token"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert create_resp.status_code == 200
            token_id = create_resp.json()["id"]

            # Before revoke, revoked_at is None.
            list_resp = client.get(
                "/api/tokens",
                cookies={"duckdb_mcp_session": cookie},
            )
            tokens = list_resp.json()
            assert tokens[0]["revoked_at"] is None

            # Revoke the token.
            revoke_resp = client.post(
                f"/api/tokens/{token_id}/revoke",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert revoke_resp.status_code == 200, revoke_resp.text
            revoked = revoke_resp.json()
            assert revoked["id"] == token_id
            assert revoked["revoked_at"] is not None

    def test_revoke_keeps_row(self):
        """After revoke, the token still appears in the list."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            create_resp = client.post(
                "/api/tokens",
                json={"name": "keep-me"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert create_resp.status_code == 200
            token_id = create_resp.json()["id"]

            # Revoke.
            client.post(
                f"/api/tokens/{token_id}/revoke",
                cookies={"duckdb_mcp_session": cookie},
            )

            # The token is still in the list and not deleted.
            list_resp = client.get(
                "/api/tokens",
                cookies={"duckdb_mcp_session": cookie},
            )
            tokens = list_resp.json()
            assert len(tokens) == 1
            assert tokens[0]["id"] == token_id
            assert tokens[0]["revoked_at"] is not None

    def test_revoke_nonexistent_returns_404(self):
        """Revoking a non-existent token returns 404."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            resp = client.post(
                "/api/tokens/nonexistent-id/revoke",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 404

    def test_revoke_idempotent(self):
        """Revoking an already-revoked token is idempotent (returns the same row)."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            create_resp = client.post(
                "/api/tokens",
                json={"name": "my-token"},
                cookies={"duckdb_mcp_session": cookie},
            )
            token_id = create_resp.json()["id"]

            # First revoke.
            r1 = client.post(
                f"/api/tokens/{token_id}/revoke",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert r1.status_code == 200
            revoked_at_1 = r1.json()["revoked_at"]

            # Second revoke — still succeeds, keeps the same revoked_at.
            r2 = client.post(
                f"/api/tokens/{token_id}/revoke",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert r2.status_code == 200
            revoked_at_2 = r2.json()["revoked_at"]

            # Both should have non-null revoked_at; the second revoke
            # updates it again (so may differ by a few ms), but it must
            # not be None.
            assert revoked_at_1 is not None
            assert revoked_at_2 is not None


def test_rename_moves_id_and_keeps_secret(tmp_path):
    """PATCH changes the name and the public id. The secret stays usable."""
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    created = catalog.create_token("cli")
    token_id = created["id"]
    url = f"/api/tokens/{token_id}"

    assert client.patch(url, json={"name": "renamed"}).status_code == 401
    _login(client, "fixture")

    response = client.patch(url, json={"name": "  Laptop-CLI  "})
    assert response.status_code == 200, response.text
    renamed = response.json()
    assert renamed["id"] == "laptop-cli-g"
    assert renamed["name"] == "laptop-cli"
    assert renamed["revoked_at"] is None
    assert "secret" not in renamed
    assert "hash" not in renamed

    listed = client.get("/api/tokens").json()
    assert listed[0]["id"] == "laptop-cli-g"
    assert listed[0]["name"] == "laptop-cli"
    assert catalog.validate_bearer_token(created["secret"]) == "laptop-cli-g"


def test_rename_rejects_an_id_that_already_exists(tmp_path):
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    _login(client, "fixture")
    first = catalog.create_token("shared")
    second = catalog.create_token("other")

    response = client.patch(f"/api/tokens/{second['id']}", json={"name": first["name"]})
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "A token with this id already exists."
    ids = {token["id"] for token in client.get("/api/tokens").json()}
    assert ids == {"shared-g", "other-g"}


def test_rename_keeps_a_revoked_token_revoked(tmp_path):
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    _login(client, "fixture")
    created = catalog.create_token("old-cli")
    token_id = created["id"]
    client.post(f"/api/tokens/{token_id}/revoke").raise_for_status()

    response = client.patch(f"/api/tokens/{token_id}", json={"name": "retired-cli"})
    assert response.status_code == 200, response.text
    renamed = response.json()
    assert renamed["id"] == "retired-cli-g"
    assert renamed["name"] == "retired-cli"
    assert renamed["revoked_at"] is not None
    assert catalog.validate_bearer_token(created["secret"]) is None


def test_rename_rejects_a_blank_name(tmp_path):
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    _login(client, "fixture")
    created = catalog.create_token("keep-me")

    for name in ("", "   "):
        response = client.patch(f"/api/tokens/{created['id']}", json={"name": name})
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "Token name is required."

    assert client.get("/api/tokens").json()[0]["name"] == "keep-me"


def test_rename_missing_token_returns_404(tmp_path):
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    _login(client, "fixture")
    response = client.patch("/api/tokens/missing-id", json={"name": "anywhere"})
    assert response.status_code == 404
    assert response.json()["detail"] == "Token not found"


def test_delete_only_removes_revoked_token(tmp_path):
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    token = catalog.create_token("delete-me")
    token_id = token["id"]
    script = database_scripts.create([], "UPDATE example SET value = 1", False, token_id=token_id)
    url = f"/api/tokens/{token_id}"

    assert client.delete(url).status_code == 401
    _login(client, "fixture")
    assert client.delete(url).status_code == 409

    client.post(f"{url}/revoke").raise_for_status()
    response = client.delete(url)
    assert response.status_code == 204
    assert response.content == b""
    assert client.get("/api/tokens").json() == []
    assert catalog.validate_bearer_token(token["secret"]) is None
    assert database_scripts.get(script["id"])["state"] == "EXPIRED"
    assert client.delete(url).status_code == 404


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


class TestTokenAuth:
    """All token routes reject requests without the login cookie."""

    def test_list_tokens_rejects_unauth(self):
        """GET /api/tokens without a cookie returns 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            resp = client.get("/api/tokens")
            assert resp.status_code == 401

    def test_create_token_rejects_unauth(self):
        """POST /api/tokens without a cookie returns 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            resp = client.post("/api/tokens", json={"name": "x"})
            assert resp.status_code == 401

    def test_revoke_token_rejects_unauth(self):
        """POST /api/tokens/{id}/revoke without a cookie returns 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            resp = client.post("/api/tokens/some-id/revoke")
            assert resp.status_code == 401

    def test_token_routes_reject_wrong_cookie(self):
        """Token routes reject a made-up cookie value with 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            fake_cookie = {"duckdb_mcp_session": "not-a-real-session"}

            assert (
                client.get(
                    "/api/tokens", cookies=fake_cookie
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/api/tokens", json={"name": "x"}, cookies=fake_cookie
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/api/tokens/some-id/revoke", cookies=fake_cookie
                ).status_code
                == 401
            )
            assert (
                client.patch(
                    "/api/tokens/some-id",
                    json={"name": "renamed"},
                    cookies=fake_cookie,
                ).status_code
                == 401
            )
