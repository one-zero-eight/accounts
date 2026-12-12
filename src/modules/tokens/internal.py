"""Internal JWT signing; production and development use disjoint Ed25519 keys."""

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from joserfc import jwt
from joserfc.jwk import KeySet, OKPKey, RSAKey
from pymongo import ReturnDocument

from src.config import settings
from src.config_schema import Environment
from src.modules.api_keys.models import SigningKey
from src.modules.users.schemas import view_from_user
from src.storages.mongo.models import User

AUDIENCES = frozenset(
    {
        "accounts",
        "schedule",
        "schedule-assistant",
        "room-booking",
        "events",
        "clubs",
        "maps",
        "music-room",
        "music-room-bot",
        "printers",
        "when2meet",
        "board-games",
        "tabletennis",
        "student-affairs",
        "forms",
        "guard",
        "timer",
        "catix",
        "academic-tutorship",
    }
)


async def persisted_key(purpose: str, *, rsa: bool = False):
    collection = SigningKey.get_motor_collection()
    document = await collection.find_one({"purpose": purpose})
    if document is None:
        generated = RSAKey.generate_key(2048) if rsa else OKPKey.generate_key("Ed25519")
        jwk = generated.as_dict(private=True, kid=secrets.token_hex(12))
        document = await collection.find_one_and_update(
            {"purpose": purpose},
            {"$setOnInsert": {"private_jwk": jwk}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    return RSAKey.import_key(document["private_jwk"]) if rsa else OKPKey.import_key(document["private_jwk"])


class InternalTokens:
    production_key: OKPKey | None = None
    development_key: OKPKey | None = None

    @classmethod
    async def initialize(cls) -> None:
        cls.development_key = await persisted_key("development-ed25519")
        if settings.environment == Environment.PRODUCTION:
            cls.production_key = OKPKey.import_key(
                settings.auth.internal_signing_key.get_secret_value(),
                {"kid": settings.auth.internal_signing_kid},
            )
        else:
            cls.production_key = None
            if settings.auth.jwt_private_key is None:
                from src.modules.tokens.repository import TokenRepository

                TokenRepository.private_jwt_key = await persisted_key("development-rs256", rsa=True)
                TokenRepository.public_jwt_key = RSAKey.import_key(
                    TokenRepository.private_jwt_key.as_dict(private=False)
                )

    @classmethod
    def jwks(cls, *, development: bool = False) -> dict:
        key = (
            cls.development_key if development or settings.environment != Environment.PRODUCTION else cls.production_key
        )
        if key is None:
            raise RuntimeError("Signing keys have not been initialized")
        keys = [key.as_dict(private=False)]
        if not development and settings.environment == Environment.PRODUCTION:
            # Import/export public keys: accidentally configured private fields never leave Accounts.
            keys += [OKPKey.import_key(old).as_dict(private=False) for old in settings.auth.previous_internal_keys]
        KeySet.import_key_set({"keys": keys})
        return {"keys": keys}

    @classmethod
    def sign(cls, claims: dict, aud: str, *, development: bool = False) -> str:
        dev = development or settings.environment != Environment.PRODUCTION
        key = cls.development_key if dev else cls.production_key
        if key is None:
            raise RuntimeError("Signing keys have not been initialized")
        now = datetime.now(UTC)
        return jwt.encode(
            {"alg": "Ed25519", "kid": key.kid},
            {
                **claims,
                "iss": "innohassle-internal-dev" if dev else "innohassle-internal",
                "aud": aud,
                "iat": now,
                "exp": now + (timedelta(days=1) if development else timedelta(minutes=5)),
            },
            key,
            algorithms=["Ed25519"],
        )


def actor_claims(user: User, *, roles: bool = True) -> dict:
    view = view_from_user(user)
    if not view.innopolis_info or not view.innopolis_info.email:
        raise HTTPException(403, "The user has no university email")
    result: dict = {"email": view.innopolis_info.email, "name": view.innopolis_info.name}
    if view.telegram_info:
        result["telegram_id"] = view.telegram_info.id
        result["telegram_username"] = view.telegram_info.username
        if not result.get("name"):
            result["name"] = " ".join(filter(None, (view.telegram_info.first_name, view.telegram_info.last_name)))
    if roles:
        result["roles"] = [
            role
            for role, enabled in (
                ("innohassle_admin", view.innohassle_admin),
                ("staff", view.innopolis_info.is_staff),
                ("student", view.innopolis_info.is_student),
            )
            if enabled
        ]
    return result
