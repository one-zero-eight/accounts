"""Mongo operations of the OAuth module. Secrets are stored only as SHA-256 hashes: they are 256-bit random values."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from beanie import PydanticObjectId
from pymongo import ReturnDocument

from src.storages.mongo.models import OAuthAuthorization, OAuthClient, OAuthGrant

REFRESH_IDLE = timedelta(days=90)
CODE_LIFETIME = timedelta(minutes=2)
REQUEST_LIFETIME = timedelta(minutes=10)
CLIENT_LIFETIME = timedelta(days=1)


def now() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    """MongoDB returns naive datetimes in UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_refresh_token() -> str:
    return "ihr_" + secrets.token_urlsafe(32)


async def create_client(client_name: str | None, redirect_uris: list[str]) -> OAuthClient:
    created_at = now()
    client = OAuthClient(
        client_id=secrets.token_urlsafe(24),
        client_name=client_name,
        redirect_uris=redirect_uris,
        created_at=created_at,
        expires_at=created_at + CLIENT_LIFETIME,
    )
    await client.insert()
    return client


async def read_client(client_id: str | None) -> OAuthClient | None:
    if not client_id:
        return None
    client = await OAuthClient.find_one(OAuthClient.client_id == client_id)
    if client is None or (client.expires_at is not None and as_utc(client.expires_at) <= now()):
        return None
    return client


async def keep_client(client_id: str) -> None:
    """The client was authorized once, so it is not cleaned up anymore."""
    await OAuthClient.get_motor_collection().update_one({"client_id": client_id}, {"$set": {"expires_at": None}})


async def create_request(
    *,
    client_id: str,
    redirect_uri: str,
    scopes: list[str],
    resource: str | None,
    state: str | None,
    code_challenge: str,
) -> str:
    request_id = secrets.token_urlsafe(32)
    await OAuthAuthorization(
        request_id=request_id,
        client_id=client_id,
        redirect_uri=redirect_uri,
        scopes=scopes,
        resource=resource,
        state=state,
        code_challenge=code_challenge,
        expires_at=now() + REQUEST_LIFETIME,
    ).insert()
    return request_id


async def read_pending_request(request_id: str) -> OAuthAuthorization | None:
    return await OAuthAuthorization.find_one({"request_id": request_id, "user_id": None, "expires_at": {"$gt": now()}})


async def approve_request(request_id: str, user_id: PydanticObjectId) -> tuple[dict, str] | None:
    """Atomically turn a pending request into an issued code. Returns the request document and the code."""
    code = secrets.token_urlsafe(32)
    doc = await OAuthAuthorization.get_motor_collection().find_one_and_update(
        {"request_id": request_id, "user_id": None, "expires_at": {"$gt": now()}},
        {"$set": {"user_id": user_id, "code_hash": sha256(code), "expires_at": now() + CODE_LIFETIME}},
        return_document=ReturnDocument.AFTER,
    )
    return (doc, code) if doc else None


async def deny_request(request_id: str) -> dict | None:
    return await OAuthAuthorization.get_motor_collection().find_one_and_delete(
        {"request_id": request_id, "user_id": None}
    )


async def take_code(code: str) -> dict | None:
    """Single use: the code is deleted when read."""
    return await OAuthAuthorization.get_motor_collection().find_one_and_delete({"code_hash": sha256(code)})


async def create_grant(
    *, user_id: PydanticObjectId, client: OAuthClient, scopes: list[str], resource: str | None
) -> tuple[OAuthGrant, str]:
    refresh_token = new_refresh_token()
    created_at = now()
    grant = OAuthGrant(
        user_id=user_id,
        client_id=client.client_id,
        client_name=client.client_name,
        scopes=scopes,
        resource=resource,
        refresh_token_hash=sha256(refresh_token),
        created_at=created_at,
        last_used_at=created_at,
        expires_at=created_at + REFRESH_IDLE,
    )
    await grant.insert()
    await keep_client(client.client_id)
    return grant, refresh_token


async def rotate_grant(refresh_token: str) -> tuple[dict, str] | None:
    """Atomically replace the refresh token of the grant. Returns the updated grant document and the new token."""
    new_token = new_refresh_token()
    moment = now()
    doc = await OAuthGrant.get_motor_collection().find_one_and_update(
        {"refresh_token_hash": sha256(refresh_token), "expires_at": {"$gt": moment}},
        {
            "$set": {
                "refresh_token_hash": sha256(new_token),
                "previous_refresh_token_hash": sha256(refresh_token),
                "rotated_at": moment,
                "last_used_at": moment,
                "expires_at": moment + REFRESH_IDLE,
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    return (doc, new_token) if doc else None


async def read_grant_by_previous_token(refresh_token: str) -> dict | None:
    return await OAuthGrant.get_motor_collection().find_one({"previous_refresh_token_hash": sha256(refresh_token)})


async def read_grant(grant_id: str, user_id: str) -> dict | None:
    """A live grant of the user, or None (also for malformed ids)."""
    try:
        oid, uid = PydanticObjectId(grant_id), PydanticObjectId(user_id)
    except Exception:
        return None
    return await OAuthGrant.get_motor_collection().find_one({"_id": oid, "user_id": uid, "expires_at": {"$gt": now()}})


async def delete_grant(grant_id: PydanticObjectId, user_id: PydanticObjectId | None = None) -> bool:
    query: dict = {"_id": grant_id}
    if user_id is not None:
        query["user_id"] = user_id
    result = await OAuthGrant.get_motor_collection().delete_one(query)
    return result.deleted_count > 0


async def delete_grant_by_token_hash(token_hash: str, client_id: str | None) -> None:
    query: dict = {"$or": [{"refresh_token_hash": token_hash}, {"previous_refresh_token_hash": token_hash}]}
    if client_id:
        query["client_id"] = client_id
    await OAuthGrant.get_motor_collection().delete_one(query)


async def list_grants(user_id: PydanticObjectId) -> list[OAuthGrant]:
    return await OAuthGrant.find({"user_id": user_id, "expires_at": {"$gt": now()}}).sort("-last_used_at").to_list()
