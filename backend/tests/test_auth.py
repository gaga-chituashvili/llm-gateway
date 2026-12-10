import pytest

from tests.conftest import chat_body


def assert_openai_error(response, status, code=None):
    assert response.status_code == status
    error = response.json()["error"]
    assert set(error) == {"message", "type", "param", "code"}
    assert error["message"]
    if code:
        assert error["code"] == code


async def test_missing_key_is_401(client):
    response = await client.post("/v1/chat/completions", json=chat_body())
    assert_openai_error(response, 401, "missing_api_key")


@pytest.mark.parametrize("header", ["Bearer gw-not-a-real-key", "Basic abc", "Bearer "])
async def test_bad_key_is_401(client, header):
    response = await client.post("/v1/chat/completions", json=chat_body(), headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"


async def test_valid_key_works_and_updates_last_used(client, auth, admin):
    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert response.status_code == 200

    keys = (await client.get("/admin/keys", headers=admin)).json()["data"]
    assert keys[0]["last_used_at"] is not None


async def test_admin_token_cannot_be_used_for_chat(client, admin):
    response = await client.post("/v1/chat/completions", json=chat_body(), headers=admin)
    assert_openai_error(response, 401, "invalid_api_key")


async def test_client_key_cannot_use_admin_api(client, auth):
    response = await client.get("/admin/keys", headers=auth)
    assert_openai_error(response, 401, "invalid_admin_token")


async def test_key_lifecycle(client, admin):
    created = await client.post("/admin/keys", json={"name": "mobile app"}, headers=admin)
    assert created.status_code == 201
    body = created.json()
    plain = body["key"]
    assert plain.startswith("gw-") and body["prefix"] == plain[:12]

    # the plain key is shown once and never again
    listed = (await client.get("/admin/keys", headers=admin)).json()["data"]
    mine = next(k for k in listed if k["id"] == body["id"])
    assert "key" not in mine and plain not in str(listed)

    ok = await client.post(
        "/v1/chat/completions", json=chat_body(), headers={"Authorization": f"Bearer {plain}"}
    )
    assert ok.status_code == 200

    revoked = await client.delete(f"/admin/keys/{body['id']}", headers=admin)
    assert revoked.status_code == 200 and revoked.json()["revoked_at"]

    after = await client.post(
        "/v1/chat/completions", json=chat_body(), headers={"Authorization": f"Bearer {plain}"}
    )
    assert_openai_error(after, 401, "invalid_api_key")


async def test_keys_are_stored_hashed(app, client, admin):
    from sqlalchemy import select

    from app.models import ApiKey

    plain = (await client.post("/admin/keys", json={"name": "x"}, headers=admin)).json()["key"]
    async with app.state.sessionmaker() as session:
        stored = (await session.execute(select(ApiKey).where(ApiKey.name == "x"))).scalar_one()
    assert stored.key_hash != plain and len(stored.key_hash) == 64
    assert plain not in str(stored.__dict__)


async def test_revoking_unknown_key_is_404(client, admin):
    response = await client.delete("/admin/keys/does-not-exist", headers=admin)
    assert_openai_error(response, 404, "key_not_found")


async def test_invalid_body_is_400_in_openai_format(client, auth):
    response = await client.post("/v1/chat/completions", json={"model": "chat", "messages": []}, headers=auth)
    assert_openai_error(response, 400)
    assert response.json()["error"]["param"] == "messages"


async def test_models_endpoint_lists_aliases(client, auth):
    response = await client.get("/v1/models", headers=auth)
    assert response.status_code == 200
    assert [m["id"] for m in response.json()["data"]] == ["chat", "solo"]
