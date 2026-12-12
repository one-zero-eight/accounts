import hashlib
import hmac
import re
import secrets
import string
import zlib
from datetime import UTC, datetime, timedelta

from beanie import PydanticObjectId
from fastapi import HTTPException

from src.modules.api_keys.models import ApiKey
from src.modules.api_keys.schemas import ApiKeyKind, ApiScope, IssuedKey, KeyView

BASE62 = string.digits + string.ascii_uppercase + string.ascii_lowercase
KEY_PATTERN = re.compile(r"inh_(svc_dev|svc|tv)_[0-9A-Za-z]{49}")


def key_digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def checksum(value: str) -> str:
    number = zlib.crc32(value.encode())
    result = ""
    for _ in range(6):
        number, digit = divmod(number, 62)
        result = BASE62[digit] + result
    return result


def generate_key(kind: ApiKeyKind) -> str:
    body = f"inh_{kind}_" + "".join(secrets.choice(BASE62) for _ in range(43))
    return body + checksum(body)


def valid_key(value: str) -> bool:
    return KEY_PATTERN.fullmatch(value) is not None and hmac.compare_digest(value[-6:], checksum(value[:-6]))


def key_view(key: ApiKey) -> KeyView:
    return KeyView(id=str(key.id), **key.model_dump(exclude={"id", "key_hash", "revision_id"}))


async def issue_key(
    *,
    kind: ApiKeyKind,
    sub: str,
    scopes: list[ApiScope],
    issued_by: str,
    expires_at: datetime,
    room_id: str | None = None,
) -> IssuedKey:
    value = generate_key(kind)
    key = ApiKey(
        key_hash=key_digest(value),
        kind=kind,
        sub=sub,
        scopes=list(dict.fromkeys(scopes)),
        act_sub=issued_by if kind == ApiKeyKind.DEVELOPMENT else "all" if kind == ApiKeyKind.SERVICE else None,
        issued_by=issued_by,
        created_at=datetime.now(UTC),
        expires_at=expires_at,
        room_id=room_id,
    )
    await key.insert()
    return IssuedKey(api_key=value, key=key_view(key))


async def authenticate_key(value: str) -> ApiKey:
    # Reject scanner noise before accessing MongoDB.
    if not valid_key(value):
        raise HTTPException(401, "Invalid API key")
    key = await ApiKey.find_one(ApiKey.key_hash == key_digest(value))
    if key is None:
        raise HTTPException(401, "Invalid API key")
    now = datetime.now(UTC)
    if key.revoked_at is not None:
        raise HTTPException(403, "API key revoked")
    if key.expires_at.replace(tzinfo=UTC) <= now:
        raise HTTPException(401, "API key expired")
    # Conditional update is atomic across workers, and never rewrites every request.
    await ApiKey.get_motor_collection().update_one(
        {"_id": key.id, "$or": [{"last_used_at": None}, {"last_used_at": {"$lt": now - timedelta(hours=1)}}]},
        {"$set": {"last_used_at": now}},
    )
    return key


async def revoke_key(key_id: PydanticObjectId, owner: str | None = None) -> None:
    query: dict = {"_id": key_id}
    if owner is not None:
        query.update(kind=ApiKeyKind.DEVELOPMENT, issued_by=owner)
    result = await ApiKey.get_motor_collection().update_one(query, {"$set": {"revoked_at": datetime.now(UTC)}})
    if not result.matched_count:
        raise HTTPException(404, "API key not found")
