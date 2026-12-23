"""GET /api/session: who the app is acting as, and what they may do. There is no sign-in."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth.deps import CurrentPrincipal
from app.auth.roles import Permissions

router = APIRouter(prefix="/api", tags=["session"])


class SessionUserOut(BaseModel):
    id: str
    name: str
    email: str
    roles: list[str]
    permissions: Permissions


class SessionOut(BaseModel):
    user: SessionUserOut


@router.get("/session", response_model=SessionOut)
async def session(principal: CurrentPrincipal) -> SessionOut:
    return SessionOut(
        user=SessionUserOut(
            id=principal.user.id,
            name=principal.user.name,
            email=principal.user.email,
            roles=[role.id for role in principal.roles],
            permissions=principal.permissions,
        )
    )
