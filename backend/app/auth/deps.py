"""Request guards: who is calling, and may they do this?

There is no sign-in. Every request acts as one built-in local user whose roles come from
CODELENS_LOCAL_USER_ROLES; those roles still decide which sources can be queried and which pages show.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, timedelta
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import Actor
from app.auth.roles import Permissions, combine_permissions, roles_of, sync_group_roles
from app.config import Settings
from app.db import get_db
from app.errors import forbidden
from app.models import Role, User, utcnow

LAST_ACTIVE_RESOLUTION = timedelta(minutes=1)
LOCAL_USER_ID = "u-local"


@dataclass
class Principal:
    user: User
    roles: list[Role]
    permissions: Permissions
    ip_address: str | None

    @property
    def actor(self) -> Actor:
        return Actor(id=self.user.id, name=self.user.name, email=self.user.email, ip_address=self.ip_address)

    @property
    def allowed_source_ids(self) -> set[str]:
        ids: set[str] = set()
        for role in self.roles:
            ids.update(role.source_ids)
        return ids


def settings_of(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def client_ip(request: Request) -> str | None:
    # Uvicorn rewrites request.client from X-Forwarded-For only for proxies listed in --forwarded-allow-ips.
    return request.client.host if request.client else None


async def ensure_local_user(db: AsyncSession, settings: Settings) -> User:
    """The one user everything runs as (web app and MCP). Created on first use; its roles follow settings."""
    user = await db.get(User, LOCAL_USER_ID)
    if user is None:
        user = User(
            id=LOCAL_USER_ID,
            issuer="codelens-local",
            subject="local-user",
            email="local@codelens",
            name="CodeLens User",
            groups=[],
            status="active",
        )
        user.role_links = []
        db.add(user)
        await db.flush()
    wanted = set(settings.local_user_roles)
    current = {link.role_id for link in user.role_links if link.origin == "group"}
    if current != wanted:
        await sync_group_roles(db, user, wanted)
    return user


async def get_principal(request: Request, db: Annotated[AsyncSession, Depends(get_db)]) -> Principal:
    user = await ensure_local_user(db, settings_of(request))

    now = utcnow()
    last_active = user.last_active_at
    if last_active is not None and last_active.tzinfo is None:  # SQLite returns naive UTC
        last_active = last_active.replace(tzinfo=UTC)
    if last_active is None or now - last_active > LAST_ACTIVE_RESOLUTION:
        user.last_active_at = now

    roles = roles_of(user)
    return Principal(
        user=user,
        roles=roles,
        permissions=combine_permissions(roles),
        ip_address=client_ip(request),
    )


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_permission(name: str) -> Callable[[Principal], Awaitable[Principal]]:
    if name not in Permissions.model_fields:
        raise ValueError(f"Unknown permission {name}")

    async def dependency(principal: CurrentPrincipal) -> Principal:
        if not getattr(principal.permissions, name):
            raise forbidden()
        return principal

    return dependency
