"""Accounts: login, logout, me, password, users."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Response
from pydantic import Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.api.common import Body, PathId, audit
from backend.api.errors import ApiError
from backend.api.guard import Config, Engine, User, new_router, role
from backend.core.security import hash_password, new_token, verify_password
from backend.core.serialize import iso

router = new_router()

NewPassword = Annotated[str, Field(min_length=10, max_length=200)]
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
_USER_COLUMNS = "id, username, display_name, role, is_active"


def user_dict(row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "is_active": row["is_active"],
    }


class LoginBody(Body):
    username: Annotated[str, Field(max_length=40)]
    password: Annotated[str, Field(max_length=200)]
    client_name: Annotated[str, Field(max_length=100)]


class PasswordBody(Body):
    current_password: Annotated[str, Field(max_length=200)]
    new_password: NewPassword


class CreateUserBody(Body):
    username: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{2,40}$")]
    display_name: Annotated[str, Field(min_length=1, max_length=100)]
    password: NewPassword

    @model_validator(mode="after")
    def _name(self):
        if not self.display_name.strip():
            raise ValueError("display_name")
        return self


class UpdateUserBody(Body):
    display_name: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    is_active: bool | None = None
    new_password: NewPassword | None = None

    @model_validator(mode="after")
    def _something(self):
        if not self.model_fields_set:
            raise ValueError("at least one field")
        if self.display_name is not None and not self.display_name.strip():
            raise ValueError("display_name")
        return self


@router.post("/auth/login", operation_id="login", **role("public"))
async def login(body: LoginBody, engine: Engine, settings: Config) -> dict:
    locked_for: int | None = None
    token_info: tuple[str, datetime, dict] | None = None
    async with engine.begin() as conn:
        user = (
            await conn.execute(
                text(
                    "SELECT id, username, display_name, role, is_active, password_hash,"
                    " greatest(0, ceil(extract(epoch FROM locked_until - now())))::int AS locked"
                    " FROM users WHERE lower(username) = lower(:u) FOR UPDATE"
                ),
                {"u": body.username},
            )
        ).mappings().first()
        if user is not None and user["locked"] and user["locked"] > 0:
            locked_for = user["locked"]
        else:
            ok = await verify_password(user["password_hash"] if user else None, body.password)
            if user is not None and user["is_active"] and not ok:
                await conn.execute(
                    text(
                        "UPDATE users SET"
                        " locked_until = CASE WHEN failed_logins + 1 >= :n"
                        " THEN now() + make_interval(mins => :m) END,"
                        " failed_logins = CASE WHEN failed_logins + 1 >= :n"
                        " THEN 0 ELSE failed_logins + 1 END WHERE id = :id"
                    ),
                    {"id": user["id"], "n": MAX_FAILED_LOGINS, "m": LOCK_MINUTES},
                )
            elif user is not None and user["is_active"] and ok:
                token, digest = new_token()
                expires = datetime.now(UTC) + timedelta(days=settings.session_days)
                await conn.execute(
                    text("UPDATE users SET failed_logins = 0, locked_until = NULL WHERE id = :id"),
                    {"id": user["id"]},
                )
                await conn.execute(
                    text(
                        "INSERT INTO sessions (token_hash, user_id, client_name, expires_at)"
                        " VALUES (:h, :u, :c, :e)"
                    ),
                    {"h": digest, "u": user["id"], "c": body.client_name, "e": expires},
                )
                token_info = (token, expires, user_dict(user))
    if locked_for is not None:
        raise ApiError(
            429, "account_locked", "too many failed attempts",
            headers={"Retry-After": str(locked_for)},
        )
    if token_info is None:  # unknown user, wrong password and disabled account look the same
        raise ApiError(401, "invalid_credentials", "wrong user name or password")
    token, expires, user_json = token_info
    return {"token": token, "expires_at": iso(expires), "user": user_json}


@router.post("/auth/logout", operation_id="logout", status_code=204, **role("member"))
async def logout(user: User, engine: Engine) -> Response:
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM sessions WHERE id = :id"), {"id": user.session_id})
    return Response(status_code=204)


@router.get("/me", operation_id="getMe", **role("member"))
async def get_me(user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(f"SELECT {_USER_COLUMNS} FROM users WHERE id = :id"), {"id": user.id}
            )
        ).mappings().one()
    return user_dict(row)


@router.put("/me/password", operation_id="changeMyPassword", status_code=204, **role("member"))
async def change_my_password(body: PasswordBody, user: User, engine: Engine) -> Response:
    async with engine.begin() as conn:
        stored = (
            await conn.execute(
                text("SELECT password_hash FROM users WHERE id = :id FOR UPDATE"), {"id": user.id}
            )
        ).scalar_one()
        if not await verify_password(stored, body.current_password):
            raise ApiError(401, "invalid_credentials", "the current password is wrong")
        await conn.execute(
            text("UPDATE users SET password_hash = :h WHERE id = :id"),
            {"h": await hash_password(body.new_password), "id": user.id},
        )
        await conn.execute(
            text("DELETE FROM sessions WHERE user_id = :u AND id <> :s"),
            {"u": user.id, "s": user.session_id},
        )
    return Response(status_code=204)


@router.get("/users", operation_id="listUsers", **role("member"))
async def list_users(user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(f"SELECT {_USER_COLUMNS} FROM users ORDER BY id LIMIT 200")
        )
        return {"items": [user_dict(r) for r in rows.mappings()]}


@router.post("/users", operation_id="createUser", status_code=201, **role("admin"))
async def create_user(body: CreateUserBody, user: User, engine: Engine) -> dict:
    password_hash = await hash_password(body.password)
    try:
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO users (username, display_name, password_hash)"
                        f" VALUES (:u, :d, :h) RETURNING {_USER_COLUMNS}"
                    ),
                    {"u": body.username, "d": body.display_name.strip(), "h": password_hash},
                )
            ).mappings().one()
            await audit(conn, user.id, "user.create", "user", row["id"])
    except IntegrityError as exc:
        raise ApiError(409, "already_exists", "that user name is taken") from exc
    return user_dict(row)


@router.patch("/users/{id}", operation_id="updateUser", **role("admin"))
async def update_user(id: PathId, body: UpdateUserBody, user: User, engine: Engine) -> dict:
    if body.is_active is False and id == user.id:
        raise ApiError(409, "conflict", "the admin cannot disable their own account")
    new_hash = await hash_password(body.new_password) if body.new_password else None
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE users SET display_name = coalesce(CAST(:d AS text), display_name),"
                    " is_active = coalesce(CAST(:a AS boolean), is_active),"
                    " password_hash = coalesce(CAST(:h AS text), password_hash),"
                    " failed_logins = CASE WHEN CAST(:h AS text) IS NOT NULL"
                    " OR coalesce(CAST(:a AS boolean), false) THEN 0 ELSE failed_logins END,"
                    " locked_until = CASE WHEN CAST(:h AS text) IS NOT NULL"
                    " OR coalesce(CAST(:a AS boolean), false) THEN NULL ELSE locked_until END"
                    f" WHERE id = :id RETURNING {_USER_COLUMNS}"
                ),
                {
                    "id": id,
                    "d": body.display_name.strip() if body.display_name else None,
                    "a": body.is_active,
                    "h": new_hash,
                },
            )
        ).mappings().first()
        if row is None:
            raise ApiError(404, "not_found", "no such user")
        if new_hash is not None or body.is_active is False:
            await conn.execute(text("DELETE FROM sessions WHERE user_id = :u"), {"u": id})
        await audit(conn, user.id, "user.update", "user", id,
                    {"fields": sorted(body.model_fields_set)})
    return user_dict(row)
