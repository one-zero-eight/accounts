__all__ = ["ServiceTokenExpiration", "TokenRepository"]

from datetime import UTC, datetime, timedelta
from typing import Any

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import RSAKey
from joserfc.jwt import JWTClaimsRegistry

from src.config import settings
from src.modules.tokens.expiration import ServiceTokenExpiration, resolve_service_token_expiration
from src.storages.mongo.models import User


class TokenRepository:
    ALGORITHM = "RS256"
    MIRROR_TRANSFER_AUD = "mirror-session"
    OAUTH_ACCESS_TOKEN_LIFETIME = timedelta(hours=1)
    private_jwt_key = RSAKey.import_key(settings.auth.jwt_private_key.get_secret_value())
    public_jwt_key = RSAKey.import_key(settings.auth.jwt_public_key)

    @classmethod
    def _create_token(
        cls,
        data: dict,
        *,
        expires_delta: timedelta | None = None,
        expires_at: datetime | None = None,
        scopes: list[str] | None = None,
        aud: str | None = None,
    ) -> str:
        if (expires_delta is None) == (expires_at is None):
            raise ValueError("Provide exactly one of expires_delta or expires_at")
        payload = data.copy()
        issued_at = datetime.now(UTC)
        if expires_at is not None:
            expire = expires_at
        else:
            assert expires_delta is not None
            expire = issued_at + expires_delta
        payload.update({"exp": expire, "iat": issued_at})
        if scopes:
            payload["scope"] = " ".join(scopes)
        if aud:
            payload["aud"] = aud
        encoded_jwt = jwt.encode({"alg": cls.ALGORITHM}, payload, cls.private_jwt_key)
        return encoded_jwt.decode("utf-8") if isinstance(encoded_jwt, bytes) else encoded_jwt

    @classmethod
    def _generate_user_payload(cls, user: User) -> dict:
        data: dict = {"uid": str(user.id)}
        if user.innopolis_sso:
            data["email"] = user.innopolis_sso.email
        if user.telegram:
            data["telegram_id"] = user.telegram.id
        return data

    @classmethod
    def create_access_token(
        cls,
        sub: Any,
        scopes: list[str] | None,
        expiration: ServiceTokenExpiration = ServiceTokenExpiration.auto,
    ) -> str:
        data = {"sub": str(sub)}
        expires_at = resolve_service_token_expiration(expiration)
        access_token = TokenRepository._create_token(data=data, expires_at=expires_at, scopes=scopes)
        return access_token

    @classmethod
    def create_user_access_token(cls, user: User) -> str:
        """
        Generate access token for current user with user id in `uid` field, expires in 1 day. Also will contain email, telegram_id if they are present.
        """
        data = TokenRepository._generate_user_payload(user)
        access_token = TokenRepository._create_token(data=data, expires_delta=timedelta(days=1), scopes=["me"])
        return access_token

    @classmethod
    def create_oauth_access_token(
        cls, user: User, *, issuer: str, client_id: str, grant_id: str, scopes: list[str]
    ) -> str:
        """User access token for an OAuth app: the claims of `create_user_access_token` plus iss/client_id/grant_id, 1 hour."""
        data = cls._generate_user_payload(user) | {"iss": issuer, "client_id": client_id, "grant_id": grant_id}
        return cls._create_token(data=data, expires_delta=cls.OAUTH_ACCESS_TOKEN_LIFETIME, scopes=scopes)

    @classmethod
    def decode_oauth_access_token(cls, token: str) -> dict | None:
        """Claims of a valid, unexpired OAuth access token (has client_id and grant_id, no aud), else None."""
        try:
            claims = jwt.decode(token, cls.public_jwt_key).claims
            JWTClaimsRegistry(exp={"essential": True}).validate(claims)
        except JoseError:
            return None
        if "aud" in claims:
            return None
        if not isinstance(claims.get("client_id"), str) or not isinstance(claims.get("grant_id"), str):
            return None
        return claims

    @classmethod
    def create_impersonation_token(cls, uid: str, email: str) -> str:
        data = {"uid": uid, "email": email}
        return TokenRepository._create_token(data=data, expires_delta=timedelta(days=1), scopes=["me"])

    @classmethod
    def create_sport_user_access_token(cls, email: str) -> str:
        data = {"email": email}
        access_token = TokenRepository._create_token(data=data, expires_delta=timedelta(days=1), aud="sport")
        return access_token

    @classmethod
    def create_room_tv_token(cls, room_id: str) -> str:
        data = {"room_id": room_id}
        access_token = TokenRepository._create_token(data=data, expires_delta=timedelta(days=3650), aud="room-booking")
        return access_token

    @classmethod
    def create_mirror_transfer_token(cls, user: User) -> str:
        """
        Generate token to set the session of the user on a mirror host, expires in 1 minute.
        Has its own audience, so it is not accepted as an access token, and an access token is not accepted instead.
        """
        data = {"uid": str(user.id)}
        return cls._create_token(data=data, expires_delta=timedelta(minutes=1), aud=cls.MIRROR_TRANSFER_AUD)

    @classmethod
    def verify_mirror_transfer_token(cls, token: str) -> str | None:
        """
        Get uid from a mirror transfer token, or None if the token is invalid or expired.
        """
        try:
            claims = jwt.decode(token, cls.public_jwt_key).claims
            JWTClaimsRegistry(
                exp={"essential": True},
                aud={"essential": True, "value": cls.MIRROR_TRANSFER_AUD},
            ).validate(claims)
        except JoseError:
            return None
        return claims.get("uid")

    @classmethod
    def get_jwks(cls) -> dict:
        return {"keys": [cls.public_jwt_key.as_dict(private=False, kid="public")]}
