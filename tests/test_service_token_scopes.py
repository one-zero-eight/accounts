"""Opaque key issuance, exchange, actor binding and Accounts authorization over HTTP."""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from joserfc import jwt
from joserfc.jwk import KeySet

from src.logging_ import logger
from src.modules.api_keys.models import ApiKey
from src.modules.api_keys.repository import generate_key, valid_key
from src.modules.api_keys.schemas import ApiKeyKind, ApiScope
from src.modules.tokens.internal import InternalTokens
from src.modules.tokens.repository import TokenRepository

pytestmark = pytest.mark.anyio


async def issue(client, *, scopes=None, sub="developer", **extra):
    response = await client.post(
        "/api-keys/me",
        json={
            "sub": sub,
            "scopes": scopes or ["music-room/bot"],
            "expires_at": (datetime.now(UTC) + timedelta(days=7)).isoformat(),
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def claims(response):
    assert response.status_code == 200, response.text
    token = response.headers["X-Internal-Authorization"].removeprefix("Bearer ")
    return jwt.decode(token, KeySet.import_key_set(InternalTokens.jwks()), algorithms=["Ed25519"]).claims


@pytest.mark.parametrize("kind", list(ApiKeyKind))
async def test_key_format_crc_and_entropy(kind):
    key = generate_key(kind)
    assert re.fullmatch(r"inh_(svc_dev|svc|tv)_[0-9A-Za-z]{49}", key)
    assert valid_key(key)
    assert not valid_key(key[:-1] + ("0" if key[-1] != "0" else "1"))
    assert key != generate_key(kind)


async def test_development_key_is_bound_to_session_without_roles(gateway_client):
    client, user, _ = gateway_client
    user.innohassle_admin = True
    await user.save()
    issued = await issue(client, scopes=list(ApiScope))
    key = issued["api_key"]
    stored = await ApiKey.get(issued["key"]["id"])
    assert key not in stored.model_dump_json()
    assert stored.act_sub == str(user.id)
    response = await client.get("/internal/token?aud=music-room", headers={"Authorization": f"Bearer {key}"})
    payload = claims(response)
    assert payload["typ"] == "service"
    assert payload["act_sub"] == str(user.id)
    assert payload["sub"] == "developer"
    assert payload["scope"].split() == ["music-room/s2s", "music-room/bot", "music-room/ai-tools"]
    assert payload["telegram_id"] == 1001
    assert payload["telegram_username"] == "self"
    assert "roles" not in payload
    assert payload["exp"] - payload["iat"] == 300
    assert payload["client_id"] == str(stored.id)
    listed = (await client.get("/api-keys/me")).json()
    assert len(listed) == 1 and "api_key" not in listed[0] and "key_hash" not in listed[0]


@pytest.mark.parametrize(
    "data",
    [
        {"scopes": ["users"]},
        {"scopes": ["music-room/bot:me"]},
        {"scopes": ["unknown/s2s"]},
        {"sub": "507f1f77bcf86cd799439011"},
        {"sub": "bad label"},
        {"act_sub": "all"},
        {"expires_at": (datetime.now(UTC) + timedelta(days=40)).isoformat()},
        {"expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()},
    ],
)
async def test_invalid_key_requests_rejected(gateway_client, data):
    client, _, _ = gateway_client
    response = await client.post(
        "/api-keys/me",
        json={
            "sub": "developer",
            "scopes": ["clubs/s2s"],
            "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            **data,
        },
    )
    assert response.status_code == 422


async def test_owner_cannot_override_actor_or_revoke_another_key(gateway_client):
    client, user, other = gateway_client
    issued = await issue(client)
    response = await client.get(
        "/internal/token?aud=music-room",
        headers={"Authorization": f"Bearer {issued['api_key']}", "X-Innohassle-User-Id": str(other.id)},
    )
    assert response.status_code == 403
    await client.post(f"/test/login/{other.id}")
    assert (await client.post(f"/api-keys/me/{issued['key']['id']}/revoke")).status_code == 404
    await client.post(f"/test/login/{user.id}")
    assert (await client.post(f"/api-keys/me/{issued['key']['id']}/revoke")).status_code == 204
    assert (
        await client.get("/internal/token?aud=music-room", headers={"Authorization": f"Bearer {issued['api_key']}"})
    ).status_code == 403


async def test_service_issuance_requires_admin_and_actor_headers_are_checked(gateway_client):
    client, user, _ = gateway_client
    body = {"sub": "bot/prod", "scopes": ["music-room/bot", "music-room/s2s"]}
    assert (await client.post("/api-keys", json=body)).status_code == 403
    user.innohassle_admin = True
    await user.save()
    response = await client.post("/api-keys", json=body)
    assert response.status_code == 200
    headers = {"Authorization": "Bearer " + response.json()["api_key"]}
    assert claims(await client.get("/internal/token?aud=music-room", headers=headers))["act_sub"] == "all"
    payload = claims(
        await client.get("/internal/token?aud=music-room", headers={**headers, "X-Telegram-User-Id": "1001"})
    )
    assert payload["act_sub"] == str(user.id) and "innohassle_admin" in payload["roles"]
    assert payload["scope"] == "music-room/bot"
    for additional in [
        {"X-Telegram-User-Id": "bad"},
        {"X-Telegram-User-Id": "1001", "X-Innohassle-User-Id": str(user.id)},
        {"X-Innohassle-User-Id": "not-an-id"},
    ]:
        assert (
            await client.get("/internal/token?aud=music-room", headers={**headers, **additional})
        ).status_code == 403
    assert (await client.get("/internal/token?aud=clubs", headers=headers)).status_code == 403


async def test_booking_delegation_is_separate_from_calendar_access(gateway_client):
    client, user, _ = gateway_client
    user.innohassle_admin = True
    await user.save()
    endpoint = "/internal/token?aud=room-booking"
    for scopes in [["room-booking/s2s"], ["room-booking/book-for-user", "room-booking/s2s"]]:
        issued = await client.post("/api-keys", json={"sub": "when2meet", "scopes": scopes})
        headers = {"Authorization": "Bearer " + issued.json()["api_key"]}
        response = await client.get(endpoint, headers={**headers, "X-Innohassle-User-Id": str(user.id)})
        if "room-booking/book-for-user" not in scopes:
            assert response.status_code == 403
            continue
        payload = claims(response)
        assert payload["scope"] == "room-booking/book-for-user"
        assert payload["act_sub"] == str(user.id)
        assert payload["email"] == user.innopolis_sso.email
        assert (await client.get(endpoint, headers={**headers, "X-Telegram-User-Id": "1001"})).status_code == 403


async def test_internal_and_sport_jwts_are_not_external_credentials(gateway_client):
    client, user, _ = gateway_client
    response = await client.get("/internal/token?aud=clubs")
    assert claims(response)["typ"] == "user"
    assert claims(response)["uid"] == str(user.id)
    for credential in (
        response.headers["X-Internal-Authorization"],
        "Bearer " + TokenRepository.create_sport_user_access_token("test@example.org"),
    ):
        denied = await client.get("/internal/token?aud=clubs", headers={"Authorization": credential})
        assert denied.status_code == 403
        assert "X-Internal-Authorization" not in denied.headers


async def test_session_origin_anonymous_and_invalid_credentials(gateway_client):
    client, user, _ = gateway_client
    assert claims(await client.get("/internal/token?aud=clubs"))["uid"] == str(user.id)
    assert (
        await client.get(
            "/internal/token?aud=clubs", headers={"X-Original-Method": "POST", "Origin": "https://evil.example"}
        )
    ).status_code == 403
    assert (
        await client.get("/internal/token?aud=clubs", headers={"X-Innohassle-User-Id": str(user.id)})
    ).status_code == 403
    client.cookies.clear()
    response = await client.get("/internal/token?aud=clubs")
    assert response.status_code == 200 and "X-Internal-Authorization" not in response.headers
    assert (await client.get("/internal/token?aud=unknown")).status_code == 403
    assert (
        await client.get("/internal/token?aud=clubs", headers={"Authorization": "Bearer nonsense"})
    ).status_code == 401
    assert (await client.get("/internal/token?aud=clubs", headers={"Cookie": "inh-session=invalid"})).status_code == 401


async def test_development_exchange_and_jwks_are_separate(gateway_client):
    client, user, _ = gateway_client
    issued = await issue(client, scopes=["clubs/s2s"])
    response = await client.post(
        "/dev/internal-token?aud=clubs", headers={"Authorization": "Bearer " + issued["api_key"]}
    )
    assert response.status_code == 200
    payload = jwt.decode(
        response.json()["access_token"],
        KeySet.import_key_set(InternalTokens.jwks(development=True)),
        algorithms=["Ed25519"],
    ).claims
    assert payload["iss"] == "innohassle-internal-dev"
    assert payload["exp"] - payload["iat"] == 86400
    assert payload["act_sub"] == str(user.id)
    assert all("d" not in key for key in (await client.get("/.well-known/dev-jwks.json")).json()["keys"])


async def test_bound_accounts_key_cannot_read_or_issue_sport_for_other_users(gateway_client):
    client, user, other = gateway_client
    issued = await issue(client, scopes=["accounts/read-users", "accounts/export-users", "accounts/issue-sport-token"])
    headers = {"Authorization": "Bearer " + issued["api_key"]}
    assert (await client.get(f"/users/by-id/{user.id}", headers=headers)).status_code == 200
    assert (await client.get(f"/users/by-id/{other.id}", headers=headers)).status_code == 404
    assert (
        await client.get(f"/tokens/generate-sport-token?innohassle_id={other.id}", headers=headers)
    ).status_code == 403
    assert (
        await client.get(f"/tokens/generate-sport-token?innohassle_id={user.id}", headers=headers)
    ).status_code == 200
    exported = (await client.get("/users/bulk-export-for-my-uni", headers=headers)).json()
    assert [row["email"] for row in exported] == ["self@innopolis.university"]


async def test_expiry_and_last_used_are_enforced_without_waiting_for_ttl(gateway_client):
    client, _, _ = gateway_client
    issued = await issue(client)
    headers = {"Authorization": "Bearer " + issued["api_key"]}
    await client.get("/internal/token?aud=music-room", headers=headers)
    key = await ApiKey.get(issued["key"]["id"])
    used = key.last_used_at
    await client.get("/internal/token?aud=music-room", headers=headers)
    assert (await ApiKey.get(key.id)).last_used_at == used
    await key.set({ApiKey.expires_at: datetime.now(UTC) - timedelta(seconds=1)})
    assert (await client.get("/internal/token?aud=music-room", headers=headers)).status_code == 401


async def test_mirror_code_is_consumed_atomically(gateway_client):
    client, _, _ = gateway_client
    response = await client.post("/session/mirror/transfer-token")
    code = response.json()["transfer_token"]
    assert "." not in code
    responses = await asyncio.gather(*[client.post("/session/mirror", json={"transfer_token": code}) for _ in range(2)])
    assert sorted(response.status_code for response in responses) == [204, 401]


async def test_admin_session_cannot_expand_a_development_key(gateway_client):
    client, user, other = gateway_client
    user.innohassle_admin = True
    await user.save()
    issued = await issue(client, scopes=["accounts/read-users", "accounts/export-users"])
    headers = {"Authorization": "Bearer " + issued["api_key"]}
    assert (await client.get(f"/users/by-id/{other.id}", headers=headers)).status_code == 404
    exported = (await client.get("/users/bulk-export-for-my-uni", headers=headers)).json()
    assert [row["email"] for row in exported] == ["self@innopolis.university"]
    assert (await client.get(f"/users/by-id/{other.id}", headers={"Authorization": "Basic invalid"})).status_code == 401


async def test_repeated_headers_and_csrf_key_mutations_are_rejected(gateway_client):
    client, user, _ = gateway_client
    issued = await issue(client)
    auth = ("Authorization", "Bearer " + issued["api_key"])
    headers = [auth, ("X-Innohassle-User-Id", str(user.id)), ("X-Innohassle-User-Id", str(user.id))]
    assert (await client.get("/internal/token?aud=music-room", headers=headers)).status_code == 403
    assert (await client.get("/internal/token?aud=music-room", headers=[auth, auth])).status_code == 403
    assert (
        await client.post(f"/api-keys/me/{issued['key']['id']}/revoke", headers={"Origin": "https://evil.example"})
    ).status_code == 403
    assert (await client.get("/internal/token?aud=music-room", headers=[auth])).status_code == 200


@pytest.mark.parametrize("scope", list(ApiScope))
async def test_every_registered_scope_is_available_to_a_bound_developer(gateway_client, scope):
    client, user, _ = gateway_client
    issued = await issue(client, scopes=[scope])
    payload = claims(
        await client.get(
            "/internal/token",
            params={"aud": scope.partition("/")[0]},
            headers={"Authorization": "Bearer " + issued["api_key"]},
        )
    )
    assert payload["scope"] == scope and payload["act_sub"] == str(user.id)
    assert "roles" not in payload


async def test_service_and_tv_keys_cannot_mint_development_jwts(gateway_client):
    from src.modules.api_keys.repository import issue_key

    client, user, _ = gateway_client
    for kind in (ApiKeyKind.SERVICE, ApiKeyKind.ROOM_TV):
        issued = await issue_key(
            kind=kind,
            sub="test",
            scopes=[ApiScope.ROOM_BOOKING_S2S] if kind == ApiKeyKind.SERVICE else [],
            issued_by=str(user.id),
            expires_at=datetime.now(UTC) + timedelta(days=1),
            room_id="3.1" if kind == ApiKeyKind.ROOM_TV else None,
        )
        headers = {"Authorization": "Bearer " + issued.api_key}
        assert (await client.post("/dev/internal-token?aud=room-booking", headers=headers)).status_code == 403
        payload = claims(await client.get("/internal/token?aud=room-booking", headers=headers))
        if kind == ApiKeyKind.ROOM_TV:
            assert payload["typ"] == "tv"
            assert payload["room_id"] == "3.1"
            assert not {"scope", "sub", "act_sub", "uid"}.intersection(payload)
            assert (await client.get("/internal/token?aud=clubs", headers=headers)).status_code == 403


async def test_production_and_development_use_distinct_signing_keys_and_rotation_keeps_old_public_keys(
    gateway_client, monkeypatch
):
    from joserfc.jwk import OKPKey

    from src.config import settings
    from src.config_schema import Environment

    client, user, _ = gateway_client
    current = OKPKey.generate_key("Ed25519", {"kid": "current"})
    old = OKPKey.generate_key("Ed25519", {"kid": "old"})
    monkeypatch.setattr(settings, "environment", Environment.PRODUCTION)
    monkeypatch.setattr(settings.auth, "previous_internal_keys", [old.as_dict(private=True)])
    monkeypatch.setattr(InternalTokens, "production_key", current)
    prod = (await client.get("/.well-known/internal-jwks.json")).json()
    dev = (await client.get("/.well-known/dev-jwks.json")).json()
    assert {key["kid"] for key in prod["keys"]} == {"current", "old"}
    assert not {key["kid"] for key in prod["keys"]}.intersection(key["kid"] for key in dev["keys"])
    assert all("d" not in key for key in prod["keys"] + dev["keys"])
    response = await client.get("/internal/token?aud=clubs")
    token = response.headers["X-Internal-Authorization"].removeprefix("Bearer ")
    payload = jwt.decode(token, KeySet.import_key_set(prod), algorithms=["Ed25519"]).claims
    assert payload["iss"] == "innohassle-internal" and payload["uid"] == str(user.id)
    response = await client.post("/dev/internal-token?aud=clubs")
    payload = jwt.decode(response.json()["access_token"], KeySet.import_key_set(dev), algorithms=["Ed25519"]).claims
    assert payload["iss"] == "innohassle-internal-dev"


async def test_development_keys_persist_across_initialization(database, monkeypatch):
    from src.config import settings

    monkeypatch.setattr(settings.auth, "jwt_private_key", None)
    original_private, original_public = TokenRepository.private_jwt_key, TokenRepository.public_jwt_key
    try:
        await InternalTokens.initialize()
        first = InternalTokens.jwks(development=True)
        rsa = TokenRepository.get_jwks()
        await InternalTokens.initialize()
        assert InternalTokens.jwks(development=True) == first
        assert TokenRepository.get_jwks() == rsa
    finally:
        TokenRepository.private_jwt_key, TokenRepository.public_jwt_key = original_private, original_public


async def test_accounts_api_key_audit_has_verified_identity_without_credentials(gateway_client, caplog):
    client, user, _ = gateway_client
    issued = await issue(client, scopes=["accounts/read-users"])
    key = issued["api_key"]
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO, logger=logger.name):
            response = await client.get(f"/users/by-id/{user.id}", headers={"Authorization": f"Bearer {key}"})
    finally:
        logger.removeHandler(caplog.handler)
    assert response.status_code == 200
    records = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Accounts authorization ")]
    assert len(records) == 1
    audit = json.loads(records[0].removeprefix("Accounts authorization "))
    assert audit["client_id"] == issued["key"]["id"]
    assert audit["act_sub"] == str(user.id)
    assert audit["accepted"] == "accounts/read-users"
    assert key not in records[0] and "Cookie" not in records[0]


async def test_user_without_email_cannot_build_a_shared_empty_identity(gateway_client):
    client, user, _ = gateway_client
    user.innopolis_sso = None
    await user.save()
    response = await client.get("/internal/token?aud=music-room")
    assert response.status_code == 403
    assert "X-Internal-Authorization" not in response.headers
