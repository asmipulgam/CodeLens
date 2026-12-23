from __future__ import annotations

import logging

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.middleware import StripQueryStringFilter
from app.models import Role
from tests.conftest import act_as, session_of


async def test_security_headers_on_every_response(client: httpx.AsyncClient) -> None:
    for response in (
        await client.get("/api/health"),
        await client.get("/api/session"),
        await client.get("/api/nope"),
    ):
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert "server" not in response.headers
    assert (await client.get("/api/health")).headers["strict-transport-security"].startswith("max-age=")


async def test_errors_are_json_without_internals(client: httpx.AsyncClient) -> None:
    missing = await client.get("/api/does-not-exist")
    assert missing.status_code == 404 and missing.json() == {"code": "not_found", "message": "Not found."}

    bad = await client.put("/api/me/preferences", json={"showGeneratedQuery": "<b>", "extra": 1})
    assert bad.status_code == 422
    body = bad.json()
    assert body["code"] == "invalid" and "<b>" not in body["message"]
    assert set(body) == {"code", "message"}


async def test_oversized_body_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.put("/api/me/preferences", content=b"x" * 1_100_000)
    assert response.status_code == 413 and response.json()["code"] == "too_large"


async def test_preferences_respect_permissions(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings
) -> None:
    async with app.state.sessionmaker() as db, db.begin():
        role = await db.get(Role, "business")
        assert role is not None
        role.source_ids = ["sales-db"]

    act_as(settings, "business")
    assert (await client.get("/api/me/preferences")).json() == {
        "showGeneratedQuery": False,
        "defaultSourceIds": [],
    }

    saved = await client.put(
        "/api/me/preferences",
        json={"showGeneratedQuery": True, "defaultSourceIds": ["sales-db", "hr", "sales-db"]},
    )
    # A business user can't see queries, and has no access to HR.
    assert saved.json() == {"showGeneratedQuery": False, "defaultSourceIds": ["sales-db"]}
    assert (await client.get("/api/me/preferences")).json() == saved.json()


async def test_lists_are_empty_until_built(client: httpx.AsyncClient) -> None:
    for path in ("/api/sources", "/api/conversations", "/api/saved-questions"):
        assert (await client.get(path)).json() == []


def test_production_refuses_unsafe_settings() -> None:
    with pytest.raises(RuntimeError) as error:
        Settings(environment="production", _env_file=None).check_production_safety()  # type: ignore[call-arg]
    message = str(error.value)
    for problem in ("PUBLIC_URL", "SECRET_STORE", "LOCAL_SOURCE_HOSTS"):
        assert problem in message

    Settings(  # type: ignore[call-arg]
        environment="production",
        public_url="https://codelens.corp",
        secret_store="azure_key_vault",
        key_vault_url="https://codelens-kv.vault.azure.net",
        allow_local_source_hosts=False,
        _env_file=None,
    ).check_production_safety()


async def test_everyone_is_the_local_user(client: httpx.AsyncClient, settings: Settings) -> None:
    session = await session_of(client)
    assert session == {
        "user": {
            "id": "u-local",
            "name": "CodeLens User",
            "email": "local@codelens",
            "roles": ["admin", "analyst"],
            "permissions": session["user"]["permissions"],
        }
    }
    assert session["user"]["permissions"]["canAdmin"] is True
    # No cookie, no CSRF token: writes just work.
    assert "set-cookie" not in (await client.get("/api/session")).headers
    saved = await client.put("/api/me/preferences", json={"showGeneratedQuery": True, "defaultSourceIds": []})
    assert saved.status_code == 200

    act_as(settings, "auditor")
    assert (await session_of(client))["user"]["roles"] == ["auditor"]
    assert (await client.get("/api/admin/roles")).status_code == 403


def test_access_log_drops_query_strings() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4", "GET", "/api/export?token=secret&x=s", "1.1", 303),
        None,
    )
    StripQueryStringFilter().filter(record)
    assert "secret" not in record.getMessage()
    assert "/api/export" in record.getMessage()
