"""The MCP server: AI assistants asking questions through CodeLens at /api/mcp, with the same fake database
as test_queries. There is no sign-in: calls act as the local user, whose roles tests pick with `act_as`."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.config import Settings
from app.models import AuditEvent, Conversation
from tests.conftest import PUBLIC_URL, act_as
from tests.test_queries import CUSTOMERS, FakeDb, add_source, fakedb  # noqa: F401  (fakedb is a fixture)

MCP_URL = f"{PUBLIC_URL}/api/mcp"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def settings(settings: Settings, request: pytest.FixtureRequest) -> Settings:
    # Tests can add settings with @pytest.mark.parametrize("settings", [{...}], indirect=True).
    return settings.model_copy(update={"mcp_enabled": True, **getattr(request, "param", {})})


async def rpc(client: httpx.AsyncClient, method: str, params: dict[str, Any] | None = None) -> httpx.Response:
    headers = dict(HEADERS)
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    return await client.post("/api/mcp", json=message, headers=headers)


async def call(
    client: httpx.AsyncClient, tool: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Call a tool; returns the structured result, or {"error": text} when the tool reported an error."""
    response = await rpc(client, "tools/call", {"name": tool, "arguments": arguments or {}})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    if result.get("isError"):
        return {"error": " ".join(part.get("text", "") for part in result["content"])}
    structured: dict[str, Any] = result["structuredContent"]
    return structured


# ── the endpoint ─────────────────────────────────────────────────────────────


async def test_no_token_is_needed(client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb) -> None:
    act_as(settings, "analyst")
    assert (await rpc(client, "tools/list")).status_code == 200
    assert [s["id"] for s in (await call(client, "list_data_sources"))["sources"]] == ["sales"]


async def test_requests_must_name_our_host(client: httpx.AsyncClient) -> None:
    """DNS-rebinding protection: a page on another site can't drive the endpoint through the browser."""
    response = await client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**HEADERS, "Origin": "https://evil.example"},
    )
    assert response.status_code in (400, 403, 421)


async def test_mcp_is_off_unless_enabled(tmp_path: Any) -> None:
    from app.main import create_app

    app = create_app(Settings(**{**_base_settings(tmp_path), "mcp_enabled": False}))
    assert not any(getattr(route, "path", "") == "/api/mcp" for route in app.routes)


def _base_settings(tmp_path: Any) -> dict[str, Any]:
    return {
        "environment": "test",
        "public_url": PUBLIC_URL,
        "database_url": f"sqlite+aiosqlite:///{tmp_path}/x.db",
        "_env_file": None,
    }


# ── the tools ────────────────────────────────────────────────────────────────


async def test_tools_are_all_read_only(client: httpx.AsyncClient) -> None:
    tools = (await rpc(client, "tools/list")).json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "list_data_sources",
        "describe_data_source",
        "ask_question",
        "answer_clarification",
        "confirm_query",
    }
    assert all(t["annotations"]["readOnlyHint"] and not t["annotations"]["destructiveHint"] for t in tools)


async def test_analyst_asks_a_question(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    act_as(settings, "analyst")
    sources = await call(client, "list_data_sources")
    assert [s["id"] for s in sources["sources"]] == ["sales"]

    answer = await call(client, "ask_question", {"question": "Total sales by status"})
    assert answer["status"] == "answered"
    assert answer["rows"] == [
        {"status": "paid", "total_amount": 300},
        {"status": "shipped", "total_amount": 120},
    ]
    assert answer["sources"][0]["id"] == "sales"
    assert answer["query"]["text"].startswith("SELECT")  # analysts may see the query
    assert answer["open_in_codelens"].startswith(f"{PUBLIC_URL}/ask/c-")
    assert fakedb.sql  # it really ran, through the same pipeline as the web app

    async with app.state.sessionmaker() as db:
        events = list(await db.scalars(select(AuditEvent).where(AuditEvent.action == "query")))
        conversations = list(await db.scalars(select(Conversation)))
    assert [(e.outcome, e.details, e.user_email) for e in events] == [
        ("success", "via MCP", "local@codelens")
    ]
    assert len(conversations) == 1  # also shows up in the person's CodeLens history


async def test_business_users_never_get_the_query(
    client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    act_as(settings, "business")
    answer = await call(client, "ask_question", {"question": "Total sales by status"})
    assert answer["status"] == "answered" and "query" not in answer


async def test_hidden_columns_stay_hidden(
    client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    from app.sources.connectors.base import QueryOutput

    fakedb.output = QueryOutput(["name", "email"], [("Ann", "ann@example.com"), ("Bo", "bo@example.com")])
    act_as(settings, "analyst")
    answer = await call(client, "ask_question", {"question": "List customers"})
    assert [row["email"] for row in answer["rows"]] == [None, None]
    assert next(c for c in answer["columns"] if c["key"] == "email")["hidden"] is True


async def test_rows_sent_to_the_assistant_are_capped(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    act_as(settings, "analyst")
    app.state.settings.mcp_max_rows = 1
    answer = await call(client, "ask_question", {"question": "Total sales by status"})
    assert answer["rows_shown"] == 1 and answer["total_rows"] == 2 and "Showing 1 of 2" in answer["note"]


async def test_writes_are_refused(client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb) -> None:
    act_as(settings, "analyst")
    result = await call(client, "ask_question", {"question": "Delete all cancelled orders"})
    assert "can only read data" in result["error"]
    assert not fakedb.sql


async def test_no_roles_means_nothing(client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb) -> None:
    settings.local_user_roles = []
    for tool, arguments in [
        ("list_data_sources", {}),
        ("ask_question", {"question": "Total sales by status"}),
    ]:
        assert "no roles configured" in (await call(client, tool, arguments))["error"]
    assert not fakedb.sql


async def test_sources_outside_the_role_are_invisible(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    await add_source(app, "hr", "HR", [CUSTOMERS], roles=["admin"])
    act_as(settings, "analyst")
    assert [s["id"] for s in (await call(client, "list_data_sources"))["sources"]] == ["sales"]
    assert "don't have access" in (await call(client, "describe_data_source", {"source_id": "hr"}))["error"]
    catalog = await call(client, "describe_data_source", {"source_id": "sales"})
    assert {e["name"] for e in catalog["entities"]} == {"orders", "customers"}


async def test_clarification_round_trip(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    await add_source(app, "crm", "CRM", [CUSTOMERS], roles=["analyst"])
    act_as(settings, "analyst")
    first = await call(client, "ask_question", {"question": "How many customers are there?"})
    assert first["status"] == "needs_clarification" and len(first["options"]) == 2
    option = next(o for o in first["options"] if o["id"].startswith("crm:"))

    unknown = await call(client, "answer_clarification", {"query_id": "q-made-up", "option_id": option["id"]})
    assert "not found" in unknown["error"]

    answer = await call(
        client, "answer_clarification", {"query_id": first["query_id"], "option_id": option["id"]}
    )
    assert answer["status"] == "answered" and answer["sources"][0]["id"] == "crm"


async def test_slow_queries_wait_for_confirmation(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    act_as(settings, "analyst")
    fakedb.rows_scanned = app.state.settings.confirm_rows_threshold + 1
    first = await call(client, "ask_question", {"question": "Total sales by status"})
    assert first["status"] == "needs_confirmation" and not fakedb.sql
    answer = await call(client, "confirm_query", {"query_id": first["query_id"]})
    assert answer["status"] == "answered" and fakedb.sql


async def test_rate_limit_is_shared_with_the_web_app(
    app: FastAPI, client: httpx.AsyncClient, settings: Settings, fakedb: FakeDb
) -> None:
    act_as(settings, "analyst")
    app.state.settings.questions_per_minute = 1
    assert (await call(client, "ask_question", {"question": "Total sales by status"}))["status"] == "answered"
    assert "error" in await call(client, "ask_question", {"question": "Total sales by status"})
