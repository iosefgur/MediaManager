import httpx
import pytest_asyncio
from sqlalchemy import text

from backend.api.app import create_app
from backend.core.security import hash_password_sync
from backend.core.testing import database_url, engine, everything_scope, settings  # noqa: F401

PASSWORD = "correct horse battery"


@pytest_asyncio.fixture(scope="session")
async def app(settings, engine):  # noqa: F811
    application = create_app(settings, run_background=False)
    async with application.router.lifespan_context(application):
        yield application


@pytest_asyncio.fixture(scope="session")
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as c:
        yield c


@pytest_asyncio.fixture(scope="session")
async def users(engine, client):  # noqa: F811
    """One admin and three members, signed in. Returns {name: (user_id, auth headers)}."""
    pw = hash_password_sync(PASSWORD)
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (username, display_name, password_hash, role)"
                 " VALUES ('root', 'Root', :p, 'admin')"),
            {"p": pw},
        )
        for name in ("ann", "bob", "cy"):
            await conn.execute(
                text("INSERT INTO users (username, display_name, password_hash) VALUES (:n, :n, :p)"),
                {"n": name, "p": pw},
            )
    result = {}
    for name in ("root", "ann", "bob", "cy"):
        r = await client.post(
            "/auth/login", json={"username": name, "password": PASSWORD, "client_name": "test"}
        )
        assert r.status_code == 200, r.text
        result[name] = (r.json()["user"]["id"], {"Authorization": f"Bearer {r.json()['token']}"})
    return result
