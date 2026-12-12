import logging
from datetime import UTC, datetime, timedelta

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from inh_accounts_sdk import InNoHassleAccounts, ServiceClaims, TvClaims, UserClaims
from src.logging_ import logger
from src.modules.tokens.internal import InternalTokens
from src.modules.tokens.repository import TokenRepository

pytestmark = pytest.mark.anyio


def sign(**fields) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {"alg": "RS256", "kid": "public"},
        {"iat": now, "exp": now + timedelta(days=1), **fields},
        TokenRepository.private_jwt_key,
        algorithms=["RS256"],
    )


async def exchange(client, aud, token, **headers):
    response = await client.get(
        "/internal/token", params={"aud": aud}, headers={"Authorization": "Bearer " + token, **headers}
    )
    assert response.status_code == 200, response.text
    internal = response.headers["X-Internal-Authorization"].removeprefix("Bearer ")
    sdk = InNoHassleAccounts(service_name=aud, environment="development")
    sdk.key_set = InternalTokens.jwks()
    assert internal != token and await sdk.verify(token) is None
    claims = await sdk.verify(internal)
    assert claims is not None
    return claims


async def test_old_frontend_token_refreshes_profile_and_cannot_override_user(gateway_client):
    client, user, other = gateway_client
    response = await client.get("/tokens/generate-my-token")
    assert response.headers["cache-control"] == "no-store"
    token = response.json()["access_token"]
    client.cookies.clear()
    claims = await exchange(client, "clubs", token)
    assert isinstance(claims, UserClaims) and claims.uid == str(user.id)
    assert claims.telegram_id == 1001 and claims.roles == ["student"]
    headers = {"Authorization": "Bearer " + token}
    assert (await client.get("/users/me", headers=headers)).json()["id"] == str(user.id)
    assert (
        await client.get("/internal/token?aud=clubs", headers={**headers, "X-Innohassle-User-Id": str(other.id)})
    ).status_code == 403
    await user.delete()
    assert (await client.get("/internal/token?aud=clubs", headers=headers)).status_code == 401


async def test_personal_legacy_grants_preserve_their_owner(gateway_client):
    client, user, other = gateway_client
    assert (await client.get("/tokens/generate-service-token?sub=client&scopes=users")).status_code == 403
    response = await client.get("/tokens/generate-service-token?sub=client&scopes=users:me&scopes=sport:me")
    token = response.json()["access_token"]
    claims = await exchange(client, "schedule-assistant", token)
    assert isinstance(claims, ServiceClaims) and claims.scope == "schedule-assistant/s2s"
    assert claims.act_sub == str(user.id) and claims.actor.uid == str(user.id) and not claims.actor.roles
    headers = {"Authorization": "Bearer " + token}
    assert (await client.get(f"/users/by-id/{user.id}", headers=headers)).status_code == 200
    assert (await client.get(f"/users/by-id/{other.id}", headers=headers)).status_code == 404
    assert (
        await client.get(f"/tokens/generate-sport-token?innohassle_id={other.id}", headers=headers)
    ).status_code == 403
    assert (
        await client.get(
            "/internal/token?aud=schedule-assistant", headers={**headers, "X-Innohassle-User-Id": str(other.id)}
        )
    ).status_code == 403


async def test_old_service_tokens_are_translated_and_logged(gateway_client, caplog):
    client, user, _ = gateway_client
    token = sign(sub="old-parser", scope="parser users sport my-uni")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO, logger=logger.name):
            parser = await exchange(client, "schedule", token)
    finally:
        logger.removeHandler(caplog.handler)
    assert isinstance(parser, ServiceClaims) and parser.scope == "schedule/import-schedule" and parser.act_sub == "all"
    assert parser.sub == "old-parser"
    assert "old-parser" in caplog.text and token not in caplog.text
    headers = {"Authorization": "Bearer " + token}
    assert (await client.get("/users/bulk-export-for-my-uni", headers=headers)).status_code == 200
    assert (
        await client.get(f"/tokens/generate-sport-token?innohassle_id={user.id}", headers=headers)
    ).status_code == 200
    assert (await client.get("/internal/token?aud=clubs", headers=headers)).status_code == 403
    assert (await client.post("/dev/internal-token?aud=schedule", headers=headers)).status_code == 401


async def test_legacy_telegram_actor_never_inherits_s2s(gateway_client):
    client, user, _ = gateway_client
    token = sign(sub="music-bot", scope="music-room/bot music-room/s2s")
    claims = await exchange(client, "music-room", token, **{"X-Telegram-User-Id": "1001"})
    assert isinstance(claims, ServiceClaims) and claims.scope == "music-room/bot"
    assert claims.actor.uid == str(user.id) and claims.actor.telegram_username == "self"
    bound = sign(sub="personal", scope=f"music-room/ai-tools:{user.id}")
    assert (await exchange(client, "music-room", bound)).act_sub == str(user.id)


async def test_old_room_tv_tokens_stay_room_only(gateway_client):
    client, _, _ = gateway_client
    token = sign(aud="room-booking", room_id="3.1")
    claims = await exchange(client, "room-booking", token)
    assert isinstance(claims, TvClaims) and claims.room_id == "3.1"
    assert (
        await client.get("/internal/token?aud=clubs", headers={"Authorization": "Bearer " + token})
    ).status_code == 403


@pytest.mark.parametrize(
    "fields,status",
    [
        ({"scope": "users:me"}, 403),
        ({"scope": "users-extra"}, 403),
        ({"scope": "users", "exp": 1}, 401),
        ({"scope": "users", "uid": "no"}, 401),
        ({"scope": "users", "aud": "sport"}, 403),
        ({"scope": "users", "act_sub": "all"}, 403),
    ],
)
async def test_invalid_legacy_grants_do_not_inherit_cookie(gateway_client, fields, status):
    client, _, _ = gateway_client
    token = sign(sub="client", **fields)
    response = await client.get("/internal/token?aud=accounts", headers={"Authorization": "Bearer " + token})
    assert response.status_code == status
    assert "X-Internal-Authorization" not in response.headers


async def test_invalid_signature_is_rejected(gateway_client):
    client, user, _ = gateway_client
    token = jwt.encode(
        {"alg": "RS256"},
        {"uid": str(user.id), "exp": datetime.now(UTC) + timedelta(days=1)},
        RSAKey.generate_key(2048),
        algorithms=["RS256"],
    )
    assert (
        await client.get("/internal/token?aud=maps", headers={"Authorization": "Bearer " + token})
    ).status_code == 401


async def test_only_for_me_never_issues_unbound_access_even_for_admin(gateway_client):
    client, user, other = gateway_client
    user.innohassle_admin = True
    await user.save()
    response = await client.get("/tokens/generate-service-token?sub=dev&scopes=users&only_for_me=true")
    token = response.json()["access_token"]
    claims = await exchange(client, "schedule-assistant", token)
    assert claims.act_sub == str(user.id)
    headers = {"Authorization": "Bearer " + token}
    assert (await client.get(f"/users/by-id/{other.id}", headers=headers)).status_code == 404


async def test_mixed_legacy_scopes_are_checked_per_accounts_operation(gateway_client):
    client, user, other = gateway_client
    token = sign(sub="mixed", scope=f"users:{user.id} sport")
    headers = {"Authorization": "Bearer " + token}
    assert (await client.get(f"/users/by-id/{other.id}", headers=headers)).status_code == 404
    assert (
        await client.get(f"/tokens/generate-sport-token?innohassle_id={other.id}", headers=headers)
    ).status_code == 200
