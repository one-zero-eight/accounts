import base64
import hashlib
import os
import secrets
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from beanie import PydanticObjectId, init_beanie
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from joserfc import jwt
from joserfc.jwk import RSAKey
from motor.motor_asyncio import AsyncIOMotorClient

from src.api.dependencies import _get_user
from src.api.session import MirrorAwareSessionMiddleware
from src.config import settings
from src.config_schema import OAuth
from src.modules.oauth import repository
from src.modules.oauth.routes import router as oauth_router
from src.modules.tokens.repository import TokenRepository
from src.modules.users.repository import user_repository
from src.storages.mongo.models import OAuthAuthorization, OAuthClient, OAuthGrant, document_models

pytestmark = pytest.mark.anyio

ISSUER = "https://accounts.test"
RESOURCE = "https://mcp.test/mcp"
FRONTEND = {"origin": "https://innohassle.ru"}
LOOPBACK = "http://127.0.0.1:5555/cb"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def signing_key():
    return RSAKey.generate_key(2048)


@pytest.fixture
async def database():
    uri = os.environ.get("TEST_MONGO_URI")
    if not uri:
        pytest.skip("TEST_MONGO_URI is not set")
    client = AsyncIOMotorClient(uri)
    db = client.get_default_database()
    await init_beanie(database=db, document_models=document_models)
    yield db
    await client.drop_database(db.name)
    client.close()


@pytest.fixture
def user():
    return SimpleNamespace(
        id=PydanticObjectId(),
        innopolis_sso=SimpleNamespace(email="alice@innopolis.university"),
        telegram=None,
    )


@pytest.fixture
def app(monkeypatch, signing_key, user, database):
    monkeypatch.setattr(TokenRepository, "private_jwt_key", signing_key)
    monkeypatch.setattr(TokenRepository, "public_jwt_key", RSAKey.import_key(signing_key.as_pem(private=False)))
    monkeypatch.setattr(
        settings,
        "oauth",
        OAuth(issuer=ISSUER, consent_url="https://innohassle.ru/account/authorize", resources=[RESOURCE]),
    )
    monkeypatch.setattr(user_repository, "read", AsyncMock(return_value=user))
    application = FastAPI()
    application.add_middleware(MirrorAwareSessionMiddleware, secret_key="s", session_cookie="session", https_only=True)
    application.include_router(oauth_router)
    application.dependency_overrides[_get_user] = lambda: user
    return application


@pytest.fixture
async def client(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ISSUER) as c:
        yield c


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def register(client, redirect_uri=LOOPBACK, name="Claude Code") -> str:
    response = await client.post("/oauth/register", json={"redirect_uris": [redirect_uri], "client_name": name})
    assert response.status_code == 201
    return response.json()["client_id"]


async def start(client, client_id, challenge, redirect_uri="http://127.0.0.1:6666/cb", **extra) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "xyz",
        "resource": RESOURCE,
        **extra,
    }
    response = await client.get("/oauth/authorize", params=params)
    assert response.status_code == 302, response.text
    return response


async def authorize(client, client_id, verifier_challenge, redirect_uri="http://127.0.0.1:6666/cb") -> str:
    """Runs authorize and approve, returns the code."""
    _, challenge = verifier_challenge
    response = await start(client, client_id, challenge, redirect_uri)
    request_id = query(response.headers["location"])["request"]
    approved = await client.post(f"/oauth/requests/{request_id}/approve", headers=FRONTEND)
    assert approved.status_code == 200
    return query(approved.json()["redirect_to"])["code"]


async def exchange(client, client_id, code, verifier, redirect_uri="http://127.0.0.1:6666/cb"):
    return await client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            "client_id": client_id,
        },
    )


async def tokens(client):
    client_id = await register(client)
    pair = pkce()
    code = await authorize(client, client_id, pair)
    response = await exchange(client, client_id, code, pair[0])
    assert response.status_code == 200
    return client_id, response.json()


async def refresh(client, token, client_id=None):
    data = {"grant_type": "refresh_token", "refresh_token": token}
    if client_id:
        data["client_id"] = client_id
    return await client.post("/oauth/token", data=data)


async def test_full_flow(client, user):
    client_id = await register(client)
    verifier, challenge = pkce()
    response = await start(client, client_id, challenge)
    location = response.headers["location"]
    assert location.startswith("https://innohassle.ru/account/authorize?request=")
    request_id = query(location)["request"]

    info = await client.get(f"/oauth/requests/{request_id}")
    assert info.status_code == 200
    assert info.json()["redirect_target"] == "localhost"
    assert info.json()["client_name"] == "Claude Code"

    approved = await client.post(f"/oauth/requests/{request_id}/approve", headers=FRONTEND)
    redirect = approved.json()["redirect_to"]
    assert redirect.startswith("http://127.0.0.1:6666/cb?")
    params = query(redirect)
    assert params["state"] == "xyz"
    assert params["iss"] == ISSUER

    response = await exchange(client, client_id, params["code"], verifier)
    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "me sport"
    claims = jwt.decode(body["access_token"], TokenRepository.public_jwt_key).claims
    assert claims["uid"] == str(user.id)
    assert claims["email"] == "alice@innopolis.university"
    assert claims["scope"] == "me sport"
    assert claims["client_id"] == client_id
    assert "aud" not in claims
    assert claims["exp"] - claims["iat"] == 3600
    assert (await exchange(client, client_id, params["code"], verifier)).json()["error"] == "invalid_grant"


async def test_refresh_rotation_and_reuse_detection(client):
    client_id, first = await tokens(client)
    response = await refresh(client, first["refresh_token"], client_id)
    assert response.status_code == 200
    second = response.json()
    assert second["refresh_token"] != first["refresh_token"]

    # An immediate retry with the old token is a client race: refused, the family lives
    assert (await refresh(client, first["refresh_token"])).json()["error"] == "invalid_grant"
    assert (await refresh(client, second["refresh_token"])).status_code == 200
    third_hash = (await OAuthGrant.find_one()).refresh_token_hash
    assert third_hash != repository.sha256(second["refresh_token"])

    # A later reuse of an old token revokes the family
    await OAuthGrant.get_motor_collection().update_many(
        {}, {"$set": {"rotated_at": repository.now() - timedelta(seconds=31)}}
    )
    assert (await refresh(client, second["refresh_token"])).json()["error"] == "invalid_grant"
    assert await OAuthGrant.find_all().count() == 0


async def test_refresh_token_of_another_client_revokes_the_grant(client):
    _, pair = await tokens(client)
    assert (await refresh(client, pair["refresh_token"], "other")).json()["error"] == "invalid_grant"
    assert await OAuthGrant.find_all().count() == 0


async def test_wrong_code_verifier_is_rejected(client):
    client_id = await register(client)
    pair = pkce()
    code = await authorize(client, client_id, pair)
    response = await exchange(client, client_id, code, pkce()[0])
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert response.headers["cache-control"] == "no-store"


async def test_unregistered_redirect_uri_is_not_redirected_to(client):
    client_id = await register(client)
    response = await client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "https://evil.test/cb",
            "code_challenge": pkce()[1],
            "code_challenge_method": "S256",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"
    assert await OAuthAuthorization.find_all().count() == 0


async def test_unknown_resource_redirects_with_invalid_target(client):
    client_id = await register(client)
    response = await start(client, client_id, pkce()[1], resource="https://other.test")
    params = query(response.headers["location"])
    assert response.headers["location"].startswith("http://127.0.0.1:6666/cb?")
    assert params["error"] == "invalid_target"
    assert params["state"] == "xyz"
    assert params["iss"] == ISSUER


async def test_dangerous_redirect_uri_cannot_be_registered(client):
    response = await client.post("/oauth/register", json={"redirect_uris": ["javascript:alert(1)"]})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


async def test_approve_requires_an_allowed_origin(client):
    client_id = await register(client)
    response = await start(client, client_id, pkce()[1])
    request_id = query(response.headers["location"])["request"]
    assert (await client.post(f"/oauth/requests/{request_id}/approve")).status_code == 403
    assert (
        await client.post(f"/oauth/requests/{request_id}/approve", headers={"origin": "https://evil.test"})
    ).status_code == 403
    # still pending
    assert (await client.get(f"/oauth/requests/{request_id}")).status_code == 200


async def test_deny_returns_access_denied_and_consumes_the_request(client):
    client_id = await register(client)
    response = await start(client, client_id, pkce()[1])
    request_id = query(response.headers["location"])["request"]
    denied = await client.post(f"/oauth/requests/{request_id}/deny", headers=FRONTEND)
    params = query(denied.json()["redirect_to"])
    assert params["error"] == "access_denied"
    assert params["state"] == "xyz"
    assert (await client.get(f"/oauth/requests/{request_id}")).status_code == 404


async def exchange_for_sport(client, access_token):
    return await client.post(
        "/oauth/token",
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token": access_token,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "audience": "sport",
        },
    )


async def test_sport_exchange_follows_the_grant(client):
    _, pair = await tokens(client)
    response = await exchange_for_sport(client, pair["access_token"])
    assert response.status_code == 200
    claims = jwt.decode(response.json()["access_token"], TokenRepository.public_jwt_key).claims
    assert claims["aud"] == "sport"
    assert claims["email"] == "alice@innopolis.university"

    grants = (await client.get("/oauth/grants")).json()
    assert [g["client_name"] for g in grants] == ["Claude Code"]
    assert (await client.delete(f"/oauth/grants/{grants[0]['id']}", headers=FRONTEND)).status_code == 204
    assert (await exchange_for_sport(client, pair["access_token"])).json()["error"] == "invalid_grant"
    assert (await client.get("/oauth/grants")).json() == []


async def test_plain_user_token_cannot_be_exchanged_for_sport(client, user):
    token = TokenRepository.create_user_access_token(user)
    assert (await exchange_for_sport(client, token)).json()["error"] == "invalid_grant"


async def test_revoke_deletes_the_grant(client):
    client_id, pair = await tokens(client)
    response = await client.post("/oauth/revoke", data={"token": pair["refresh_token"], "client_id": client_id})
    assert response.status_code == 200
    assert (await refresh(client, pair["refresh_token"])).json()["error"] == "invalid_grant"


async def test_registered_client_is_cleaned_up_only_until_first_grant(client):
    client_id, _ = await tokens(client)
    assert (await OAuthClient.find_one(OAuthClient.client_id == client_id)).expires_at is None
    unused = await register(client, name="Unused")
    assert (await OAuthClient.find_one(OAuthClient.client_id == unused)).expires_at is not None


async def test_metadata(client):
    for path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
        body = (await client.get(path)).json()
        assert body["issuer"] == ISSUER
        assert body["code_challenge_methods_supported"] == ["S256"]


async def test_endpoints_are_not_found_without_oauth_settings(client, monkeypatch):
    monkeypatch.setattr(settings, "oauth", None)
    assert (await client.get("/.well-known/oauth-authorization-server")).status_code == 404
