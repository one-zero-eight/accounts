import pytest

from inh_accounts_sdk import InNoHassleAccounts, TvClaims
from src.modules.tokens.internal import InternalTokens


@pytest.mark.anyio
async def test_device_approval_issues_a_room_key_once(gateway_client):
    client, user, _ = gateway_client
    device = (await client.post("/rooms/start-device-flow")).json()
    params = {"code": device["code"], "room_id": "3.1"}
    approve = "/rooms/approve-device-flow"
    poll = "/rooms/device-flow-token"
    assert (await client.post(approve, params=params)).status_code == 403
    user.innohassle_admin = True
    await user.save()
    assert (await client.post(approve, params=params, headers={"Origin": "https://evil.example"})).status_code == 403
    assert (await client.post(approve, params=params)).status_code == 200
    assert (await client.post(poll, params={**device, "secret_string": "wrong"})).status_code == 403
    key = (await client.post(poll, params=device)).json()["token"]
    assert key.startswith("inh_tv_")
    assert (await client.post(poll, params=device)).status_code == 404
    client.cookies.clear()
    headers = {"Authorization": "Bearer " + key}
    response = await client.get("/internal/token?aud=room-booking", headers=headers)
    sdk = InNoHassleAccounts(service_name="room-booking", environment="development")
    sdk.key_set = InternalTokens.jwks()
    claims = await sdk.verify(response.headers["X-Internal-Authorization"].removeprefix("Bearer "))
    assert isinstance(claims, TvClaims) and claims.room_id == "3.1" and claims.client_id
    assert (await client.get("/internal/token?aud=clubs", headers=headers)).status_code == 403
    assert (
        await client.get("/internal/token?aud=room-booking", headers={**headers, "X-Innohassle-User-Id": str(user.id)})
    ).status_code == 403
