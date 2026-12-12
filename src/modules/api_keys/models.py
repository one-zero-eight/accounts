from datetime import datetime

from beanie import Document
from pydantic import Field
from pymongo import ASCENDING, IndexModel

from src.modules.api_keys.schemas import ApiKeyKind, ApiScope


class ApiKey(Document):
    key_hash: str
    kind: ApiKeyKind
    sub: str
    act_sub: str | None = None
    scopes: list[ApiScope] = Field(default_factory=list)
    issued_by: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    room_id: str | None = None

    class Settings:
        name = "api_keys"
        indexes = [
            IndexModel([("key_hash", ASCENDING)], unique=True),
            IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0),
            IndexModel([("issued_by", ASCENDING)]),
        ]


class SigningKey(Document):
    purpose: str
    private_jwk: dict

    class Settings:
        name = "signing_keys"
        indexes = [IndexModel([("purpose", ASCENDING)], unique=True)]


class MirrorTransfer(Document):
    code_hash: str
    uid: str
    expires_at: datetime

    class Settings:
        name = "mirror_transfers"
        indexes = [
            IndexModel([("code_hash", ASCENDING)], unique=True),
            IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0),
        ]
