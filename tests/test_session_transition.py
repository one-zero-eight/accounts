import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from src.api.session import MIRROR_SESSION_KEY, MirrorAwareSessionMiddleware

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("mirror", [False, True])
async def test_production_session_migration_and_logout(mirror):
    app = FastAPI()
    app.add_middleware(
        MirrorAwareSessionMiddleware,
        secret_key="fixture",
        session_cookie="__Host-inh-session",
        https_only=True,
        legacy_path="/accounts/v0",
    )

    @app.get("/accounts/v0/login")
    def login(request: Request):
        request.session["uid"] = "signed-user"
        if mirror:
            request.session[MIRROR_SESSION_KEY] = True

    @app.get("/accounts/v0/me")
    def me(request: Request):
        return request.session.get("uid")

    @app.get("/accounts/v0/logout")
    def logout(request: Request):
        request.session.clear()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://api.test") as client:
        response = await client.get("/accounts/v0/login")
        cookies = response.headers.get_list("set-cookie")
        assert len(cookies) == 2
        for name, path in [("__Host-inh-session", "/"), ("__Secure-accounts-session", "/accounts/v0")]:
            cookie = next(value for value in cookies if value.startswith(name + "="))
            assert f"path={path};" in cookie and "domain=" not in cookie.lower()
            assert "secure" in cookie and "httponly" in cookie and "Max-Age=1209600" in cookie
            assert ("partitioned" in cookie) == mirror and ("samesite=none" in cookie) == mirror
        client.cookies.delete("__Host-inh-session")
        response = await client.get("/accounts/v0/me")
        assert response.json() == "signed-user" and "__Host-inh-session" in client.cookies
        response = await client.get("/accounts/v0/logout")
        assert len(response.headers.get_list("set-cookie")) == 2
        assert not client.cookies
        assert (await client.get("/accounts/v0/me")).json() is None


async def test_impersonation_changes_signed_session_only_and_requires_origin(gateway_client):
    client, user, other = gateway_client
    user.innohassle_admin = True
    await user.save()
    path = f"/tokens/impersonate?uid={other.id}"
    assert (await client.get(path)).status_code == 405
    assert (await client.post(path, headers={"Origin": "https://evil.example"})).status_code == 403
    assert (await client.post(path)).status_code == 204
    assert (await client.get("/users/me")).json()["id"] == str(other.id)
    assert (await client.post("/tokens/depersonate")).status_code == 204
    assert (await client.get("/users/me")).json()["id"] == str(user.id)


async def test_session_and_explicit_key_never_mix(gateway_client):
    client, _, _ = gateway_client
    assert (
        await client.post("/session/mirror/transfer-token", headers={"Origin": "https://evil.example"})
    ).status_code == 403
    assert (await client.get("/api-keys/me", headers={"Authorization": "Bearer invalid"})).status_code == 403


async def test_openapi_exposes_actual_alternatives(gateway_client):
    from src.api.app import app

    paths = app.openapi()["paths"]
    assert "/internal/token" not in paths
    assert paths["/users/by-id/{user_id}"]["get"]["x-accepts"] == ["ServiceKey(accounts/read-users)", "AdminSession"]
    assert paths["/api-keys"]["post"]["x-accepts"] == ["AdminSession"]
    assert paths["/dev/internal-token"]["post"]["x-accepts"] == ["Session", "DevelopmentKey"]
    assert paths["/tokens/generate-sport-token"]["get"]["security"] == [{"Bearer": []}]
    assert paths["/tokens/generate-my-token"]["get"]["deprecated"]
