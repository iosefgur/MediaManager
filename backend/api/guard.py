"""Authentication and role checks, in one place.

Every route is a `GuardedRoute`. It needs `openapi_extra={"x-required-role": ...}` (the same
words as docs/openapi.yaml) and refuses to exist without it, so a forgotten check cannot happen.
The check runs before the request body is read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.responses import Response

from backend.api.errors import ApiError
from backend.core.config import Settings
from backend.core.security import token_digest

ROLES = ("public", "member", "admin", "worker")
_REFRESH_AFTER_SECONDS = 600


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    display_name: str
    role: str
    session_id: int

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


@dataclass(frozen=True)
class CurrentWorker:
    id: int
    name: str


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


async def session_user(engine: AsyncEngine, settings: Settings, token: str) -> CurrentUser | None:
    """The user of a valid session token; slides the 90-day expiry."""
    digest = token_digest(token)
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT s.id AS sid, u.id, u.username, u.display_name, u.role,"
                    " s.last_used_at < now() - make_interval(secs => :refresh) AS stale"
                    " FROM sessions s JOIN users u ON u.id = s.user_id"
                    " WHERE s.token_hash = :h AND s.expires_at > now() AND u.is_active"
                ),
                {"h": digest, "refresh": _REFRESH_AFTER_SECONDS},
            )
        ).first()
        if row is None:
            return None
        if row.stale:
            await conn.execute(
                text(
                    "UPDATE sessions SET last_used_at = now(),"
                    " expires_at = now() + make_interval(days => :d) WHERE id = :id"
                ),
                {"id": row.sid, "d": settings.session_days},
            )
    return CurrentUser(row.id, row.username, row.display_name, row.role, row.sid)


async def worker_for_token(engine: AsyncEngine, token: str) -> CurrentWorker | None:
    """The worker of a token that is not revoked."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT id, name FROM workers WHERE token_hash = :h AND revoked_at IS NULL"),
                {"h": token_digest(token)},
            )
        ).first()
    return None if row is None else CurrentWorker(row.id, row.name)


async def authorize(request: Request, role: str) -> CurrentUser | None:
    """Session tokens work everywhere except `/worker/*`, worker tokens only there."""
    if role == "public":
        return None
    token = bearer_token(request)
    if role == "worker":
        worker = await worker_for_token(request.app.state.engine, token) if token else None
        if worker is None:
            raise ApiError(401, "unauthenticated", "the worker token is not valid")
        request.state.worker = worker
        return None
    user = None
    if token:
        user = await session_user(request.app.state.engine, request.app.state.settings, token)
    if user is None:
        raise ApiError(401, "unauthenticated", "sign in first")
    if role == "admin" and not user.is_admin:
        raise ApiError(403, "forbidden", "this needs the admin")
    return user


class GuardedRoute(APIRoute):
    def __init__(self, path: str, endpoint, **kwargs) -> None:
        role = (kwargs.get("openapi_extra") or {}).get("x-required-role")
        if role not in ROLES:
            raise RuntimeError(f"route {path} has no valid x-required-role")
        self.required_role: str = role
        # A video link (`streamVideo`): a player cannot send Authorization, so the link in the path
        # is the permission and the route checks it itself on every request.
        self.by_link: bool = bool((kwargs.get("openapi_extra") or {}).get("x-auth-by-link"))
        super().__init__(path, endpoint, **kwargs)

    def get_route_handler(self):
        inner = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            request.state.user = None if self.by_link else await authorize(request, self.required_role)
            return await inner(request)

        return guarded


def new_router() -> APIRouter:
    return APIRouter(route_class=GuardedRoute)


def role(name: str, *, by_link: bool = False) -> dict:
    """`@router.get(..., **role("member"))`. `by_link`: the route is opened with a link, not a token."""
    extra: dict = {"x-required-role": name}
    if by_link:
        extra["x-auth-by-link"] = True
    return {"openapi_extra": extra}


def get_user(request: Request) -> CurrentUser:
    user = getattr(request.state, "user", None)
    if user is None:
        raise ApiError(401, "unauthenticated", "sign in first")
    return user


def get_worker(request: Request) -> CurrentWorker:
    worker = getattr(request.state, "worker", None)
    if worker is None:
        raise ApiError(401, "unauthenticated", "the worker token is not valid")
    return worker


def get_engine(request: Request) -> AsyncEngine:
    return request.app.state.engine


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


User = Annotated[CurrentUser, Depends(get_user)]
Worker = Annotated[CurrentWorker, Depends(get_worker)]
Engine = Annotated[AsyncEngine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings)]
