"""Test harness: the real app with SQLite and an in-memory Redis. There is no sign-in: every request acts
as the built-in local user, and tests pick that user's roles with `act_as`."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fakeredis import FakeAsyncRedis
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app

PUBLIC_URL = "https://codelens.test"


class MemorySecretStore:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    async def put(self, namespace: str, key: str, value: str) -> None:
        self.values[(namespace, key)] = value

    async def get(self, namespace: str, key: str) -> str | None:
        return self.values.get((namespace, key))

    async def delete(self, namespace: str, keys: list[str]) -> None:
        for key in keys:
            self.values.pop((namespace, key), None)

    async def close(self) -> None:
        return None


@pytest.fixture
def settings(tmp_path: Any) -> Settings:
    return Settings(
        environment="test",
        public_url=PUBLIC_URL,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/codelens.db",
        local_secrets_key=base64.b64encode(b"k" * 32).decode(),
        _env_file=None,  # type: ignore[call-arg]
    )


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    engine = create_async_engine(settings.database_url.get_secret_value())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    application = create_app(settings, redis=FakeAsyncRedis())

    # Run startup and shutdown in one task, as uvicorn does (the MCP session manager's task group requires
    # it; pytest-asyncio would otherwise run fixture setup and teardown in different tasks).
    started, stop = asyncio.Event(), asyncio.Event()

    async def lifespan() -> None:
        async with application.router.lifespan_context(application):
            started.set()
            await stop.wait()

    task = asyncio.create_task(lifespan())
    await asyncio.wait([task, asyncio.create_task(started.wait())], return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        task.result()  # startup failed: raise its error
    # SQLite allows one writer at a time, so the encrypted local store (its own transaction) would
    # deadlock with the request's transaction here; it is tested on its own in test_secrets.py.
    application.state.secrets = MemorySecretStore()
    application.state.engine.secrets = application.state.secrets
    yield application
    stop.set()
    await task


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC_URL) as c:
        yield c


def act_as(settings: Settings, role: str) -> None:
    """Give the local user exactly this role (applied on the next request)."""
    settings.local_user_roles = [role]


async def session_of(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("/api/session")
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


def dumps(value: Any) -> str:
    return json.dumps(value)
