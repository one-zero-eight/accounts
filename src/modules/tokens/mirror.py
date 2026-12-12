"""One-use mirror transfer codes: atomic consumption, one-minute expiry, hashes only."""

import secrets
from datetime import UTC, datetime, timedelta

from src.modules.api_keys.models import MirrorTransfer
from src.modules.api_keys.repository import key_digest


async def create_transfer(uid: str) -> str:
    code = secrets.token_urlsafe(32)
    await MirrorTransfer(
        code_hash=key_digest(code), uid=uid, expires_at=datetime.now(UTC) + timedelta(minutes=1)
    ).insert()
    return code


async def consume_transfer(code: str) -> str | None:
    document = await MirrorTransfer.get_motor_collection().find_one_and_delete(
        {"code_hash": key_digest(code), "expires_at": {"$gt": datetime.now(UTC)}}
    )
    return document["uid"] if document else None
