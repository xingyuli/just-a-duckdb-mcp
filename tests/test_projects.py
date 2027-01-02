"""Tests for ticket #13 — projects and project tokens."""

from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.connections.database import scripts as database_scripts
from test_tokens import _build_app, _login


def _client(tmp_path):
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    _login(client, "fixture")
    return client


def test_project_path_rules(tmp_path):
    authed = _client(tmp_path)
    created = authed.post("/api/projects", json={"path": "  /tmp/checkout  "})
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["path"] == "/tmp/checkout"
    assert len(body["id"]) == 6
    assert all(character.islower() or character.isdigit() for character in body["id"])
    assert body["token_count"] == 0

    rejected = authed.post("/api/projects", json={"path": "relative/path"})
    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "Path must start with /."

    tilde = authed.post("/api/projects", json={"path": "~/proj"})
    assert tilde.status_code == 400

    duplicate = authed.post("/api/projects", json={"path": "/tmp/checkout"})
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "A project with this path already exists."

    other = authed.post("/api/projects", json={"path": "/tmp/checkout/"})
    assert other.status_code == 200
    assert other.json()["id"] != body["id"]
    assert other.json()["path"] == "/tmp/checkout/"


def test_projects_require_login(tmp_path):
    client = TestClient(_build_app("fixture", catalog_path=str(tmp_path / "test.duckdb")))
    assert client.get("/api/projects").status_code == 401
    assert client.post("/api/projects", json={"path": "/tmp/checkout"}).status_code == 401


def test_edit_path_keeps_id_and_delete_waits_for_tokens(tmp_path):
    client = _client(tmp_path)
    project = client.post("/api/projects", json={"path": "/work/qimiolab"}).json()
    project_id = project["id"]

    edited = client.patch(f"/api/projects/{project_id}", json={"path": "/work/qimiolab-moved"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["id"] == project_id
    assert edited.json()["path"] == "/work/qimiolab-moved"

    token = client.post(
        "/api/tokens",
        json={"name": "Codex", "project_id": project_id},
    )
    assert token.status_code == 200, token.text
    assert token.json()["id"] == f"codex-p-{project_id}"
    assert token.json()["project_id"] == project_id
    assert token.json()["project_path"] == "/work/qimiolab-moved"
    assert "secret" in token.json()

    listed = client.get("/api/projects").json()
    assert listed[0]["token_count"] == 1

    blocked = client.delete(f"/api/projects/{project_id}")
    assert blocked.status_code == 409

    token_id = token.json()["id"]
    client.post(f"/api/tokens/{token_id}/revoke").raise_for_status()
    still = client.get("/api/projects").json()[0]
    assert still["token_count"] == 1
    assert client.delete(f"/api/projects/{project_id}").status_code == 409

    assert client.delete(f"/api/tokens/{token_id}").status_code == 204
    assert client.delete(f"/api/projects/{project_id}").status_code == 204
    assert client.get("/api/projects").json() == []


def test_general_and_project_tokens_share_a_stem(tmp_path):
    client = _client(tmp_path)
    project_id = client.post("/api/projects", json={"path": "/work/app"}).json()["id"]
    general = client.post("/api/tokens", json={"name": "codex"})
    project = client.post("/api/tokens", json={"name": "codex", "project_id": project_id})
    assert general.status_code == 200
    assert project.status_code == 200
    assert general.json()["id"] == "codex-g"
    assert project.json()["id"] == f"codex-p-{project_id}"

    again = client.post("/api/tokens", json={"name": "codex"})
    assert again.status_code == 409

    missing = client.post("/api/tokens", json={"name": "codex", "project_id": "missing"})
    assert missing.status_code == 404

    bad = client.post("/api/tokens", json={"name": "codex-g"})
    assert bad.status_code == 400


def test_rename_rewrites_script_token_id_or_changes_nothing(tmp_path):
    client = _client(tmp_path)
    created = catalog.create_token("codex")
    script = database_scripts.create([], "SELECT 1", False, token_id=created["id"])
    completed = database_scripts.create([], "SELECT 2", False, token_id=created["id"])
    database_scripts.proposal_store.decide(completed["id"], "FINISHED", "REJECTED", detail="reviewed")

    renamed = client.patch(f"/api/tokens/{created['id']}", json={"name": "kiro"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["id"] == "kiro-g"
    assert database_scripts.proposal_store.get(script["id"])["token_id"] == "kiro-g"
    assert database_scripts.proposal_store.get(completed["id"])["token_id"] == "kiro-g"
    assert catalog.validate_bearer_token(created["secret"]) == "kiro-g"

    catalog.create_token("taken")
    conflict = client.patch("/api/tokens/kiro-g", json={"name": "taken"})
    assert conflict.status_code == 409
    assert database_scripts.proposal_store.get(script["id"])["token_id"] == "kiro-g"
    assert database_scripts.proposal_store.get(completed["id"])["token_id"] == "kiro-g"
    ids = {row["id"] for row in client.get("/api/tokens").json()}
    assert ids == {"kiro-g", "taken-g"}


def test_uuid_token_becomes_general_on_rename(tmp_path):
    client = _client(tmp_path)
    catalog.execute(
        "INSERT INTO duckdb_mcp.tokens (id, name, hash) VALUES (?, ?, ?)",
        ["dc60407b-9a2f-46e3-8c73-ffa6af2aa56c", "codex", "abc"],
    )
    script = database_scripts.create(
        [],
        "SELECT 1",
        False,
        token_id="dc60407b-9a2f-46e3-8c73-ffa6af2aa56c",
    )
    response = client.patch(
        "/api/tokens/dc60407b-9a2f-46e3-8c73-ffa6af2aa56c",
        json={"name": "codex"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["id"] == "codex-g"
    assert response.json()["project_id"] is None
    assert database_scripts.proposal_store.get(script["id"])["token_id"] == "codex-g"


def test_revoked_token_holds_its_id_until_delete(tmp_path):
    client = _client(tmp_path)
    created = catalog.create_token("codex")
    script = database_scripts.create([], "SELECT 1", False, token_id=created["id"])
    client.post(f"/api/tokens/{created['id']}/revoke").raise_for_status()
    assert database_scripts.proposal_store.get(script["id"])["token_id"] == "codex-g"
    assert database_scripts.proposal_store.get(script["id"])["outcome"] == "NOT_APPLIED"

    blocked = client.post("/api/tokens", json={"name": "codex"})
    assert blocked.status_code == 409

    moved = client.patch(f"/api/tokens/{created['id']}", json={"name": "codex-old"})
    assert moved.status_code == 200
    assert moved.json()["id"] == "codex-old-g"
    assert moved.json()["revoked_at"] is not None
    assert database_scripts.proposal_store.get(script["id"])["token_id"] == "codex-old-g"

    fresh = client.post("/api/tokens", json={"name": "codex"})
    assert fresh.status_code == 200
    assert fresh.json()["id"] == "codex-g"
    assert fresh.json()["secret"] != created["secret"]


def test_delete_token_leaves_script_token_id(tmp_path):
    client = _client(tmp_path)
    created = catalog.create_token("codex")
    script = database_scripts.create([], "SELECT 1", False, token_id=created["id"])
    client.post("/api/tokens/codex-g/revoke").raise_for_status()
    assert client.delete("/api/tokens/codex-g").status_code == 204
    assert database_scripts.proposal_store.get(script["id"])["token_id"] == "codex-g"

    reused = client.post("/api/tokens", json={"name": "codex"})
    assert reused.status_code == 200
    assert reused.json()["id"] == "codex-g"
    assert database_scripts.proposal_store.get(script["id"])["token_id"] == "codex-g"


def test_project_token_rename_keeps_the_project(tmp_path):
    client = _client(tmp_path)
    project_id = client.post("/api/projects", json={"path": "/work/app"}).json()["id"]
    other_id = client.post("/api/projects", json={"path": "/work/other"}).json()["id"]
    created = client.post(
        "/api/tokens",
        json={"name": "codex", "project_id": project_id},
    ).json()
    renamed = client.patch(f"/api/tokens/{created['id']}", json={"name": "kiro"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["id"] == f"kiro-p-{project_id}"
    assert renamed.json()["project_id"] == project_id
    assert renamed.json()["id"] != f"kiro-p-{other_id}"
