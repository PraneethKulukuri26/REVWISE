"""Failures, access control and hostile uploads through the real API."""

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from apps.api.errors import ApiError
from apps.api.web import SecurityHeaders, add_web_interface
from apps.worker.main import MAX_ATTEMPTS, run_once
from packages.contracts.enums import Role
from packages.domain import models as m
from packages.ingestion import processing
from tests.integration.helpers import API, DOCUMENTS, send

pytestmark = pytest.mark.integration


def test_failures_are_recorded_and_can_be_retried(connect, tenant, work, monkeypatch):
    client = connect(tenant)
    broken = send(client, "broken.pdf", b"%PDF-1.7 broken").json()["id"]
    url = f"{API}/documents/{send(client, 'ECN-0241.pdf').json()['id']}"
    with monkeypatch.context() as patch:
        patch.setattr(processing, "extract", lambda *_: 1 / 0)
        work()
    assert client.get(f"{API}/documents/{broken}").json()["latest_run"]["error_code"] == "UNREADABLE_FILE"
    run = client.get(url).json()["latest_run"]
    assert (run["state"], run["error_code"], run["page_count"]) == ("PROCESSING_ERROR", "INTERNAL_ERROR", 0)
    assert "division" not in run["error_message"]
    client.post(f"{url}/reprocess")
    work()
    assert client.get(url).json()["latest_run"]["claim_count"] == 5


def test_a_file_that_keeps_killing_the_worker_is_given_up(
    connect, tenant, work, engine, storage, monkeypatch
):
    class Killed(BaseException):
        pass

    def die(*_):
        raise Killed

    client = connect(tenant)
    id = send(client, "ECN-0241.pdf").json()["id"]
    with monkeypatch.context() as patch:
        patch.setattr("apps.worker.main.process", die)
        for _ in range(MAX_ATTEMPTS):
            with pytest.raises(Killed):
                run_once(engine, storage)
    work()
    assert client.get(f"{API}/documents/{id}").json()["latest_run"]["error_code"] == "TOO_MANY_ATTEMPTS"


def test_another_tenant_cannot_see_or_touch_anything(connect, tenant, work):
    owner, stranger = connect(tenant), connect("tn_sandbox", Role.ADMIN)
    sent = send(owner, "ECN-0241.pdf").json()
    work()
    url, evidence = (
        f"{API}/documents/{sent['id']}",
        owner.get(f"{API}/documents/{sent['id']}/evidence").json(),
    )
    missing = stranger.get(f"{API}/documents/does-not-exist")
    for path in ("", "/evidence", "/pages/1", "/pages/1/image"):
        assert owner.get(url + path).status_code == 200
        response = stranger.get(url + path)
        assert (response.status_code, response.json()) == (404, missing.json()), path
    assert stranger.get(f"{API}/evidence/{evidence[0]['id']}").status_code == 404
    assert stranger.post(f"{url}/reprocess").status_code == 404
    assert stranger.get(f"{API}/documents").json()["total"] == 0
    assert send(stranger, "ECN-0241.pdf").json()["id"] != sent["id"]  # no hint that the file is known
    own = stranger.get(f"{API}/documents").json()["items"][0]["id"]
    borrowed = stranger.get(f"{API}/documents/{own}/evidence", params={"run_id": sent["run_id"]})
    assert borrowed.status_code == 404
    work()


def test_sign_in_and_roles(connect, tenant, engine):
    viewer = connect(tenant, Role.VIEWER)
    me = viewer.get(f"{API}/me").json()
    assert (me["role"], me["tenant"]) == ("VIEWER", tenant) and "documents:write" not in me["permissions"]
    assert viewer.get(f"{API}/documents").status_code == 200
    assert send(viewer, "ECN-0241.pdf").status_code == 403
    assert viewer.post(f"{API}/documents/x/reprocess").status_code == 403
    for headers in ({"Authorization": ""}, {"Authorization": "Bearer wrong"}):
        assert viewer.get(f"{API}/documents", headers=headers).status_code == 401
    for change in ({"revoked_at": datetime.now(UTC)}, {"revoked_at": None, "expires_at": datetime.now(UTC)}):
        with Session(engine) as session, session.begin():
            session.execute(update(m.ApiToken).where(m.ApiToken.tenant_id == tenant).values(**change))
        assert viewer.get(f"{API}/documents").status_code == 401


def test_bad_uploads_are_refused_and_not_stored(connect, tenant, monkeypatch):
    client = connect(tenant)
    assert send(client, "a.exe", b"MZ").status_code == 415
    assert send(client, "a.pdf", b"MZ").json()["error"]["code"] == "CONTENT_MISMATCH"
    assert send(client, "ECN-0241.pdf", issued_at="yesterday").status_code == 422
    monkeypatch.setattr("apps.api.documents.max_upload_bytes", lambda: 1000)
    assert send(client, "ECN-0241.pdf").status_code == 413
    huge = client.post(f"{API}/documents", content=b"", headers={"Content-Length": str(10**9)})
    assert huge.status_code == 413
    assert client.post(f"{API}/documents", content=iter([b"x"])).status_code == 411
    assert client.get(f"{API}/documents").json()["total"] == 0


def test_a_path_in_the_filename_is_dropped(connect, tenant, storage):
    client = connect(tenant)
    id = send(client, "..\\..\\evil/../ECN-0241.pdf", (DOCUMENTS / "ECN-0241.pdf").read_bytes()).json()["id"]
    assert client.get(f"{API}/documents/{id}").json()["filename"] == "ECN-0241.pdf"
    assert all(p.is_relative_to(storage.root) for p in storage.root.rglob("*"))


def test_the_web_interface_is_served_safely(tmp_path):
    (tmp_path / "secret.txt").write_text("secret")
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("start page")
    (dist / "assets" / "app.js").write_text("code")
    app = FastAPI()
    app.add_middleware(SecurityHeaders)
    app.add_exception_handler(ApiError, lambda _, e: JSONResponse({"code": e.code}, e.status))
    add_web_interface(app, dist)
    client = TestClient(app)
    assert client.get("/assets/app.js").text == "code"
    for path in (
        "/",
        "/reviews",
        "/%2e%2e/secret.txt",
        "/..%2fsecret.txt",
        "/assets/..%5c..%5c..%5csecret.txt",
    ):
        assert client.get(path).text == "start page", path
    assert client.get("/api/v1/unknown").status_code == 404
    policy = client.get("/").headers["content-security-policy"]
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy
