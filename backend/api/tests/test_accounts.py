from sqlalchemy import text

from backend.api.tests.conftest import PASSWORD

LOGIN = "/auth/login"


async def login(client, name, password=PASSWORD):
    return await client.post(LOGIN, json={"username": name, "password": password, "client_name": "t"})


async def test_login_me_logout(client, users):
    r = await login(client, "ann")
    body = r.json()
    assert r.status_code == 200 and body["user"]["role"] == "member" and "password_hash" not in body["user"]
    headers = {"Authorization": f"Bearer {body['token']}"}
    assert (await client.get("/me", headers=headers)).json()["username"] == "ann"
    assert (await client.post("/auth/logout", headers=headers)).status_code == 204
    assert (await client.get("/me", headers=headers)).status_code == 401


async def test_same_401_for_unknown_wrong_and_disabled(client, users, engine):
    bodies = []
    for name, pw in (("nobody", PASSWORD), ("ann", "wrong password!"), ("cy", PASSWORD)):
        if name == "cy":
            async with engine.begin() as conn:
                await conn.execute(text("UPDATE users SET is_active = false WHERE username = 'cy'"))
        r = await login(client, name, pw)
        bodies.append((r.status_code, r.json()))
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE users SET is_active = true, failed_logins = 0 WHERE username IN ('cy', 'ann')"))
    assert all(b == bodies[0] for b in bodies) and bodies[0][0] == 401
    assert bodies[0][1]["code"] == "invalid_credentials"


async def test_five_failures_lock_for_fifteen_minutes(client, users, engine):
    for _ in range(5):
        assert (await login(client, "bob", "wrong password!")).status_code == 401
    r = await login(client, "bob")  # right password, but locked
    assert r.status_code == 429 and r.json()["code"] == "account_locked"
    assert 800 < int(r.headers["Retry-After"]) <= 900
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE users SET locked_until = NULL WHERE username = 'bob'"))
    assert (await login(client, "bob")).status_code == 200


async def test_validation_errors_use_the_error_shape_and_hide_input(client, users):
    r = await client.post(LOGIN, json={"username": "x" * 50, "password": "secret-value", "client_name": "t"})
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert "secret-value" not in r.text and "x" * 50 not in r.text
    r = await client.post(LOGIN, json={"username": "a", "password": "b", "client_name": "t", "extra": 1})
    assert r.status_code == 422


async def test_change_password_ends_other_sessions(client, users, engine):
    first = (await login(client, "cy")).json()["token"]
    second = (await login(client, "cy")).json()["token"]
    h1, h2 = ({"Authorization": f"Bearer {t}"} for t in (first, second))
    bad = await client.put("/me/password", headers=h1, json={"current_password": "nope nope nope", "new_password": "a new long password"})
    assert bad.status_code == 401 and bad.json()["code"] == "invalid_credentials"
    short = await client.put("/me/password", headers=h1, json={"current_password": PASSWORD, "new_password": "short"})
    assert short.status_code == 422
    ok = await client.put("/me/password", headers=h1, json={"current_password": PASSWORD, "new_password": "a new long password"})
    assert ok.status_code == 204
    assert (await client.get("/me", headers=h1)).status_code == 200
    assert (await client.get("/me", headers=h2)).status_code == 401
    assert (await login(client, "cy", "a new long password")).status_code == 200
    async with engine.begin() as conn:  # put it back for other tests
        from backend.core.security import hash_password_sync

        await conn.execute(text("UPDATE users SET password_hash = :p WHERE username = 'cy'"), {"p": hash_password_sync(PASSWORD)})


async def test_user_management(client, users):
    admin, member = users["root"][1], users["ann"][1]
    assert len((await client.get("/users", headers=member)).json()["items"]) >= 4
    assert (await client.post("/users", headers=member, json={})).status_code == 403
    new = {"username": "Dana", "display_name": "Dana D", "password": "a long enough password"}
    r = await client.post("/users", headers=admin, json=new)
    assert r.status_code == 201 and r.json()["role"] == "member"
    dup = await client.post("/users", headers=admin, json={**new, "username": "dana"})
    assert dup.status_code == 409 and dup.json()["code"] == "already_exists"
    uid = r.json()["id"]

    token = (await login(client, "Dana", "a long enough password")).json()["token"]
    dana = {"Authorization": f"Bearer {token}"}
    assert (await client.patch(f"/users/{uid}", headers=admin, json={"is_active": False})).json()["is_active"] is False
    assert (await client.get("/me", headers=dana)).status_code == 401  # sessions ended
    assert (await login(client, "Dana", "a long enough password")).status_code == 401
    r = await client.patch(f"/users/{uid}", headers=admin, json={"is_active": True, "new_password": "another long password"})
    assert r.status_code == 200
    assert (await login(client, "Dana", "another long password")).status_code == 200

    assert (await client.patch(f"/users/{users['root'][0]}", headers=admin, json={"is_active": False})).json()["code"] == "conflict"
    assert (await client.patch("/users/999999", headers=admin, json={"display_name": "x"})).status_code == 404
    assert (await client.patch(f"/users/{uid}", headers=admin, json={})).status_code == 422
