"""Tests for ticket #3 — Person saves a connection."""

import json
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import duckdb
from fastapi import FastAPI
from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.api import create_api_router
from duckdb_mcp.connections.database import settings as database_settings
from mcp_test_support import mcp_app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_app(
    ui_password: str,
    active_sessions: set[str] | None = None,
    catalog_path: str | None = None,
):
    """Build a FastAPI test app with catalog initialised and all tables."""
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


_VALID_CONN = {
    "name": "my_conn",
    "username": "root",
    "host": "db.example.com",
    "port": 3306,
    "password_env": "DB_PASSWORD",
    "allowed_databases": ["mydb"],
    "default_schema": "mydb",
    "readonly": False,
    "prod": False,
}


# ---------------------------------------------------------------------------
# Valid save
# ---------------------------------------------------------------------------


class TestCreateConnection:
    """Creating a connection stores it and returns the full row."""

    def test_create_connection_stores_and_returns(self):
        """POST /api/connections returns the connection with all fields."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            resp = client.post(
                "/api/connections",
                json=_VALID_CONN,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()

            assert data["name"] == "my_conn"
            assert data["username"] == "root"
            assert data["host"] == "db.example.com"
            assert data["port"] == 3306
            assert data["password_env"] == "DB_PASSWORD"
            assert data["allowed_databases"] == ["mydb"]
            assert data["default_schema"] == data["allowed_databases"][0]
            assert data["readonly"] is False
            assert data["prod"] is False
            assert data["connection_type"] == "database"
            assert data["engine"] == "mysql"
            assert "id" in data
            assert "created_at" in data
            # Password value is never present.
            assert "password" not in data

    def test_create_connection_empty_port_defaults_to_3306(self):
        """An omitted port is stored as 3306."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            del payload["port"]

            resp = client.post(
                "/api/connections",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["port"] == 3306

    def test_connection_appears_in_list(self):
        """After creation, the connection shows up in GET /api/connections."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            client.post(
                "/api/connections",
                json=_VALID_CONN,
                cookies={"duckdb_mcp_session": cookie},
            )

            list_resp = client.get(
                "/api/connections",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert list_resp.status_code == 200
            connections = list_resp.json()
            assert len(connections) == 1
            assert connections[0]["name"] == "my_conn"
            assert connections[0]["username"] == "root"
            assert connections[0]["password_env"] == "DB_PASSWORD"
            assert connections[0]["default_schema"] == connections[0]["allowed_databases"][0]
            assert "password" not in connections[0]


# ---------------------------------------------------------------------------
# Rejected save (writes nothing)
# ---------------------------------------------------------------------------


class TestRejectedSave:
    """Invalid connection data returns 400 and writes nothing to the catalog."""

    def _count_connections(self) -> int:
        return len(catalog.list_connections())

    def test_rejects_invalid_name(self):
        """A connection name that is not a plain identifier returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            payload["name"] = "1invalid"

            before = self._count_connections()

            resp = client.post(
                "/api/connections",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400, resp.text

            # Nothing was written.
            assert self._count_connections() == before

    def test_rejects_invalid_database_name(self):
        """An allowed database name that is not a plain identifier returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            payload["allowed_databases"] = ["valid", "123bad"]

            before = self._count_connections()

            resp = client.post(
                "/api/connections",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400, resp.text

            assert self._count_connections() == before

    def test_rejects_duplicate_name(self):
        """Creating a second connection with the same name returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            # Create first connection.
            resp = client.post(
                "/api/connections",
                json=_VALID_CONN,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200

            # Duplicate name should be rejected.
            before = self._count_connections()

            resp = client.post(
                "/api/connections",
                json=_VALID_CONN,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400

            assert self._count_connections() == before

    def test_rejects_missing_allowed_databases(self):
        """An empty allowed_databases list returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            payload["allowed_databases"] = []

            before = self._count_connections()

            resp = client.post(
                "/api/connections",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400

            assert self._count_connections() == before

    def test_rejects_missing_host(self):
        """An empty host returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            payload["host"] = "   "

            before = self._count_connections()

            resp = client.post(
                "/api/connections",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400

            assert self._count_connections() == before

    def test_rejects_empty_username(self):
        """An empty username returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            payload["username"] = "   "

            before = self._count_connections()

            resp = client.post(
                "/api/connections",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400

            assert self._count_connections() == before


# ---------------------------------------------------------------------------
# Allowed database order and Default schema (ticket #14)
# ---------------------------------------------------------------------------

_QIMIOLAB = [
    "qimiolab_uc_prod",
    "qimiolab_interaction_prod",
    "qimiolab_production_prod",
    "qimiolab_device_prod",
]
_QIMIOLAB_SORTED = [
    "qimiolab_device_prod",
    "qimiolab_interaction_prod",
    "qimiolab_production_prod",
    "qimiolab_uc_prod",
]


class TestAllowedDatabaseOrder:
    """The returned list is strict order. default_schema names the engine default."""

    def _client(self):
        pw = secrets.token_urlsafe(16)
        tmpdir = tempfile.TemporaryDirectory()
        db_path = str(Path(tmpdir.name) / "test.duckdb")
        app = _build_app(pw, set(), catalog_path=db_path)
        client = TestClient(app)
        _login(client, pw)
        return tmpdir, client

    def test_get_returns_strict_order_and_named_default(self):
        """Create stores the submitted list and the default independently."""
        tmpdir, client = self._client()
        try:
            payload = dict(
                _VALID_CONN,
                allowed_databases=list(_QIMIOLAB),
                default_schema="qimiolab_production_prod",
            )
            created = client.post("/api/connections", json=payload)
            assert created.status_code == 200, created.text
            body = created.json()
            assert body["allowed_databases"] == _QIMIOLAB_SORTED
            assert body["default_schema"] == payload["default_schema"]
            stored, default = catalog.execute(
                "SELECT allowed_databases, default_schema FROM duckdb_mcp.database_connections WHERE connection_id = ?",
                [body["id"]],
            ).fetchone()
            assert json.loads(stored) == payload["allowed_databases"]
            assert default == payload["default_schema"]

            listed = client.get("/api/connections")
            assert listed.status_code == 200
            row = listed.json()[0]
            assert row["allowed_databases"] == _QIMIOLAB_SORTED
            assert row["default_schema"] == payload["default_schema"]
        finally:
            tmpdir.cleanup()

    def test_case_sensitive_order_keeps_distinct_names(self):
        """Metrics sorts before metrics, and MyDB and mydb are both kept."""
        tmpdir, client = self._client()
        try:
            payload = dict(
                _VALID_CONN,
                allowed_databases=[
                    "sales",
                    "metrics",
                    "Metrics",
                    "mydb",
                    "MyDB",
                    "audit",
                    "_audit",
                ],
                default_schema="metrics",
            )
            resp = client.post("/api/connections", json=payload)
            assert resp.status_code == 200, resp.text
            assert resp.json()["allowed_databases"] == [
                "Metrics",
                "MyDB",
                "_audit",
                "audit",
                "metrics",
                "mydb",
                "sales",
            ]
            assert resp.json()["default_schema"] == "metrics"
        finally:
            tmpdir.cleanup()

    def test_patch_default_schema_only(self):
        """Changing the default and reordering the list are independent updates."""
        tmpdir, client = self._client()
        try:
            created = client.post(
                "/api/connections",
                json=dict(
                    _VALID_CONN,
                    allowed_databases=list(_QIMIOLAB),
                    default_schema="qimiolab_uc_prod",
                ),
            )
            assert created.status_code == 200, created.text
            conn_id = created.json()["id"]

            patched = client.patch(
                f"/api/connections/{conn_id}",
                json={"default_schema": "qimiolab_device_prod"},
            )
            assert patched.status_code == 200, patched.text
            body = patched.json()
            assert body["allowed_databases"] == _QIMIOLAB_SORTED
            assert body["default_schema"] == "qimiolab_device_prod"
            assert body["name"] == "my_conn"
            stored, default = catalog.execute(
                "SELECT allowed_databases, default_schema FROM duckdb_mcp.database_connections WHERE connection_id = ?",
                [conn_id],
            ).fetchone()
            assert json.loads(stored) == _QIMIOLAB
            assert default == "qimiolab_device_prod"

            reordered = list(reversed(_QIMIOLAB))
            patched = client.patch(f"/api/connections/{conn_id}", json={"allowed_databases": reordered})
            assert patched.raise_for_status().json()["default_schema"] == default
            stored = catalog.execute(
                "SELECT allowed_databases FROM duckdb_mcp.database_connections WHERE connection_id = ?", [conn_id]
            ).fetchone()[0]
            assert json.loads(stored) == reordered
        finally:
            tmpdir.cleanup()

    def test_rejects_repeated_allowed_database(self):
        """A repeated allowed database returns 400 and writes nothing."""
        tmpdir, client = self._client()
        try:
            before = len(catalog.list_connections())
            resp = client.post(
                "/api/connections",
                json=dict(
                    _VALID_CONN,
                    allowed_databases=["alpha", "alpha"],
                    default_schema="alpha",
                ),
            )
            assert resp.status_code == 400
            assert resp.json()["detail"] == "Allowed database 'alpha' is repeated."
            assert len(catalog.list_connections()) == before
        finally:
            tmpdir.cleanup()

    def test_rejects_default_outside_the_list(self):
        """A Default that is not an allowed database returns 400."""
        tmpdir, client = self._client()
        try:
            resp = client.post(
                "/api/connections",
                json=dict(
                    _VALID_CONN,
                    allowed_databases=["alpha", "zebra"],
                    default_schema="mid",
                ),
            )
            assert resp.status_code == 400
            assert resp.json()["detail"] == (
                "Default must be one of the allowed databases."
            )
        finally:
            tmpdir.cleanup()

    def test_attach_leads_with_the_default_schema(self, monkeypatch):
        """SCHEMA lists the Default schema first, then the other names in strict order."""
        monkeypatch.setenv(_VALID_CONN["password_env"], "secret")
        tmpdir, client = self._client()
        try:
            payload = dict(
                _VALID_CONN,
                allowed_databases=list(_QIMIOLAB),
                default_schema="qimiolab_uc_prod",
            )
            with patch("duckdb.connect") as connect:
                db = connect.return_value
                db.execute.side_effect = duckdb.extract_statements
                resp = client.post("/api/connections/test", json=payload)
            assert resp.status_code == 200, resp.text
            attach_sql = db.execute.call_args_list[-1].args[0]
            assert (
                "SCHEMA ['qimiolab_uc_prod', 'qimiolab_device_prod', "
                "'qimiolab_interaction_prod', 'qimiolab_production_prod']"
                in attach_sql
            )
        finally:
            tmpdir.cleanup()


def test_catalog_migrates_legacy_default_schema_once(tmp_path):
    catalog.init(str(tmp_path / "legacy.duckdb"))
    catalog.execute("""
        CREATE TABLE duckdb_mcp.connections (
            id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, username TEXT NOT NULL,
            host TEXT, port INTEGER, password_env TEXT NOT NULL, allowed_databases TEXT,
            readonly BOOLEAN DEFAULT false, prod BOOLEAN DEFAULT false,
            connection_type TEXT NOT NULL, endpoint TEXT, endpoint_revision TEXT,
            created_at TIMESTAMP DEFAULT now()
        )
    """)
    stored = '["z_default", "a_archive", "b_current"]'
    catalog.execute("""
        INSERT INTO duckdb_mcp.connections
            (id, name, username, password_env, host, port, allowed_databases,
             connection_type, endpoint, endpoint_revision)
        VALUES ('mysql-id', 'mysql_fixture', 'reader', 'DB_PASSWORD', 'db.example.com', 3306, ?,
                'mysql', NULL, NULL),
               ('nacos-id', 'nacos_fixture', 'reader', 'NACOS_PASSWORD', NULL, NULL, NULL,
                'nacos', 'https://nacos.example.test/console', 'old-revision')
    """, [stored])

    module_rows.migrate_open_catalog()
    mysql = database_settings.get_saved_connection("mysql-id")
    assert mysql["default_schema"] == "z_default"
    assert mysql["allowed_databases"] == ["a_archive", "b_current", "z_default"]
    assert catalog.execute(
        "SELECT default_schema FROM duckdb_mcp.database_connections WHERE connection_id = 'nacos-id'"
    ).fetchone() is None

    database_settings.update_connection("mysql-id", {"default_schema": "b_current"})
    module_rows.migrate_open_catalog()
    assert catalog.execute("""
        SELECT allowed_databases, default_schema FROM duckdb_mcp.database_connections WHERE connection_id = 'mysql-id'
    """).fetchone() == (stored, "b_current")
    assert database_settings.get_saved_connection("mysql-id")["default_schema"] == "b_current"


# ---------------------------------------------------------------------------
# Rename (keeps id)
# ---------------------------------------------------------------------------


class TestRenameKeepsId:
    """Updating a connection via PATCH keeps the original id."""

    def test_rename_keeps_id(self):
        """PATCH /api/connections/{id} with a new name keeps the same id."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            # Create a connection.
            create_resp = client.post(
                "/api/connections",
                json=_VALID_CONN,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert create_resp.status_code == 200
            original = create_resp.json()
            original_id = original["id"]

            # Rename it.
            patch_resp = client.patch(
                f"/api/connections/{original_id}",
                json={"name": "renamed_conn"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert patch_resp.status_code == 200, patch_resp.text
            updated = patch_resp.json()

            # The id must be unchanged.
            assert updated["id"] == original_id
            assert updated["name"] == "renamed_conn"

            # All other fields are preserved.
            assert updated["host"] == original["host"]
            assert updated["port"] == original["port"]
            assert updated["password_env"] == original["password_env"]
            assert updated["allowed_databases"] == original["allowed_databases"]
            assert updated["default_schema"] == original["default_schema"]
            assert updated["username"] == original["username"]

    def test_update_username(self):
        """PATCH /api/connections/{id} can change the username."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            # Create a connection with an initial username.
            create_resp = client.post(
                "/api/connections",
                json=_VALID_CONN,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert create_resp.status_code == 200
            original = create_resp.json()
            assert original["username"] == "root"

            # Update the username.
            patch_resp = client.patch(
                f"/api/connections/{original['id']}",
                json={"username": "admin"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert patch_resp.status_code == 200, patch_resp.text
            updated = patch_resp.json()
            assert updated["username"] == "admin"

            # The id must be unchanged.
            assert updated["id"] == original["id"]

    def test_patch_nonexistent_returns_404(self):
        """PATCHing a non-existent connection returns 404."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            resp = client.patch(
                "/api/connections/nonexistent-id",
                json={"name": "anything"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 404

    def test_rename_to_duplicate_is_rejected(self):
        """Renaming to an already-taken name returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            # Create two connections.
            r1 = client.post(
                "/api/connections",
                json=_VALID_CONN,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert r1.status_code == 200

            r2 = client.post(
                "/api/connections",
                json={**_VALID_CONN, "name": "second_conn"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert r2.status_code == 200
            r2_id = r2.json()["id"]

            # Try to rename second to first's name.
            resp = client.patch(
                f"/api/connections/{r2_id}",
                json={"name": _VALID_CONN["name"]},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400

            # Verify the second connection still has its original name.
            second = catalog.get_connection_by_id(r2_id)
            assert second["name"] == "second_conn"


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


class TestConnectionAuth:
    """All connection routes reject requests without the login cookie."""

    def test_list_connections_rejects_unauth(self):
        """GET /api/connections without a cookie returns 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            resp = client.get("/api/connections")
            assert resp.status_code == 401

    def test_create_connection_rejects_unauth(self):
        """POST /api/connections without a cookie returns 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            resp = client.post("/api/connections", json=_VALID_CONN)
            assert resp.status_code == 401

    def test_patch_connection_rejects_unauth(self):
        """PATCH /api/connections/{id} without a cookie returns 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            resp = client.patch(
                "/api/connections/some-id", json={"name": "x"}
            )
            assert resp.status_code == 401

    def test_connection_routes_reject_wrong_cookie(self):
        """Connection routes reject a made-up cookie value with 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            fake_cookie = {"duckdb_mcp_session": "not-a-real-session"}

            assert (
                client.get(
                    "/api/connections", cookies=fake_cookie
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/api/connections",
                    json=_VALID_CONN,
                    cookies=fake_cookie,
                ).status_code
                == 401
            )
            assert (
                client.patch(
                    "/api/connections/some-id",
                    json={"name": "x"},
                    cookies=fake_cookie,
                ).status_code
                == 401
            )


# ---------------------------------------------------------------------------
# Plain identifier helper
# ---------------------------------------------------------------------------


class TestPlainIdentifier:
    """Unit tests for the is_plain_identifier helper."""

    def test_valid_identifiers(self):
        assert catalog.is_plain_identifier("a")
        assert catalog.is_plain_identifier("_leading")
        assert catalog.is_plain_identifier("A1_b2_C3")
        assert catalog.is_plain_identifier("my_conn")
        assert catalog.is_plain_identifier("Z")

    def test_invalid_identifiers(self):
        assert not catalog.is_plain_identifier("")
        assert not catalog.is_plain_identifier("1leading")
        assert not catalog.is_plain_identifier("has-dash")
        assert not catalog.is_plain_identifier("has.dot")
        assert not catalog.is_plain_identifier("has space")


# ---------------------------------------------------------------------------
# Test connection (POST /api/connections/test)
# ---------------------------------------------------------------------------


class TestTestConnection:
    """POST /api/connections/test tries to connect without saving."""

    def test_test_connection_accepts_valid_payload(self, monkeypatch):
        """The test route uses the same MySQL settings that Create saves."""
        monkeypatch.setenv(_VALID_CONN["password_env"], "test'password")
        payload = dict(
            _VALID_CONN,
            port=13306,
            username=" test_user ",
            allowed_databases=["mydb", "otherdb"],
            default_schema="otherdb",
            readonly=True,
        )
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            with patch("duckdb.connect") as connect:
                db = connect.return_value
                db.execute.side_effect = duckdb.extract_statements
                resp = client.post(
                    "/api/connections/test",
                    json=payload,
                    cookies={"duckdb_mcp_session": cookie},
                )

            assert resp.status_code == 200, resp.text
            assert resp.json() == {"ok": True}
            secret_sql = db.execute.call_args_list[-2].args[0]
            attach_sql = db.execute.call_args_list[-1].args[0]
            created = client.post(
                "/api/connections",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            ).raise_for_status().json()
            assert created["username"] == " test_user "
            assert f"USER '{created['username']}'" in secret_sql
            assert f"PORT {created['port']}" in secret_sql
            assert created["allowed_databases"] == ["mydb", "otherdb"]
            assert created["default_schema"] == "otherdb"
            assert f"SCHEMA ['{created['default_schema']}', 'mydb']" in attach_sql
            assert "READ_ONLY" in attach_sql

    def test_test_connection_explains_missing_password_env(self, monkeypatch):
        password_env = _VALID_CONN["password_env"]
        monkeypatch.delenv(password_env, raising=False)
        pw = secrets.token_urlsafe(16)
        client = TestClient(_build_app(pw))
        _login(client, pw)

        resp = client.post("/api/connections/test", json=_VALID_CONN)

        assert resp.status_code == 400
        assert resp.json() == {
            "detail": (
                f"Password environment variable {password_env} is not set in the "
                "service process. Set it before starting the service."
            )
        }

    def test_test_connection_rejects_invalid_name(self):
        """POST /api/connections/test with an invalid name returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            payload["name"] = "1invalid"

            resp = client.post(
                "/api/connections/test",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400, resp.text
            data = resp.json()
            assert "detail" in data

    def test_test_connection_rejects_empty_allowed_databases(self):
        """POST /api/connections/test with empty allowed_databases returns 400."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            active_sessions: set[str] = set()
            app = _build_app(pw, active_sessions, catalog_path=db_path)
            client = TestClient(app)

            cookie = _login(client, pw)

            payload = dict(_VALID_CONN)
            payload["allowed_databases"] = []

            resp = client.post(
                "/api/connections/test",
                json=payload,
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 400, resp.text
            data = resp.json()
            assert "detail" in data

    def test_test_connection_rejects_unauth(self):
        """POST /api/connections/test without a cookie returns 401."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            app = _build_app(pw, catalog_path=db_path)
            client = TestClient(app)

            resp = client.post("/api/connections/test", json=_VALID_CONN)
            assert resp.status_code == 401
