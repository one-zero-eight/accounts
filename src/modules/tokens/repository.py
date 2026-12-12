from datetime import UTC, datetime, timedelta

from joserfc import jwt
from joserfc.jwk import RSAKey

from src.config import settings


class TokenRepository:
    ALGORITHM = "RS256"
    private_jwt_key = (
        RSAKey.import_key(settings.auth.jwt_private_key.get_secret_value()) if settings.auth.jwt_private_key else None
    )
    public_jwt_key = RSAKey.import_key(settings.auth.jwt_public_key) if settings.auth.jwt_public_key else None

    @classmethod
    def create_sport_user_access_token(cls, email: str) -> str:
        now = datetime.now(UTC)
        return jwt.encode(
            {"alg": cls.ALGORITHM, "kid": "public"},
            {"email": email, "aud": "sport", "iat": now, "exp": now + timedelta(days=1)},
            cls.private_jwt_key,
        )

    @classmethod
    def get_jwks(cls) -> dict:
        return {"keys": [cls.public_jwt_key.as_dict(private=False, kid="public")]}
