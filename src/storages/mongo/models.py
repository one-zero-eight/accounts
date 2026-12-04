from datetime import datetime

from beanie import PydanticObjectId
from pydantic import BaseModel
from pymongo import IndexModel

from src.modules.providers.innopolis.schemas import UserInfoFromSSO
from src.modules.providers.telegram.schemas import TelegramWidgetData
from src.modules.telegram_update.schemas import TelegramUpdateData
from src.storages.mongo.__base__ import CustomDocument


class UserPreferences(BaseModel):
    dorm_building: int | None = None
    dorm_floor: int | None = None


class UserSchema(BaseModel):
    innopolis_sso: UserInfoFromSSO | None = None
    telegram: TelegramWidgetData | None = None
    telegram_update_data: TelegramUpdateData | None = None
    innohassle_admin: bool = False
    preferences: UserPreferences | None = None

    @property
    def is_admin(self) -> bool:
        return self.innohassle_admin


class User(UserSchema, CustomDocument):
    pass


class OAuthClient(CustomDocument):
    """Dynamically registered OAuth client (RFC 7591). Never authorized ones expire after a day."""

    client_id: str
    client_name: str | None = None
    redirect_uris: list[str]
    created_at: datetime
    expires_at: datetime | None = None

    class Settings(CustomDocument.Settings):
        name = "oauth_clients"
        indexes = [
            IndexModel("client_id", unique=True),
            IndexModel("expires_at", expireAfterSeconds=0),
        ]


class OAuthAuthorization(CustomDocument):
    """A pending consent request, and after approval an issued authorization code."""

    request_id: str
    client_id: str
    redirect_uri: str
    scopes: list[str]
    resource: str | None = None
    state: str | None = None
    code_challenge: str
    user_id: PydanticObjectId | None = None
    code_hash: str | None = None
    expires_at: datetime

    class Settings(CustomDocument.Settings):
        name = "oauth_authorizations"
        indexes = [
            IndexModel("request_id", unique=True),
            IndexModel("code_hash"),
            IndexModel("expires_at", expireAfterSeconds=0),
        ]


class OAuthGrant(CustomDocument):
    """One refresh-token family: what the user allowed to an app."""

    user_id: PydanticObjectId
    client_id: str
    client_name: str | None = None
    scopes: list[str]
    resource: str | None = None
    refresh_token_hash: str
    previous_refresh_token_hash: str | None = None
    rotated_at: datetime | None = None
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime

    class Settings(CustomDocument.Settings):
        name = "oauth_grants"
        indexes = [
            IndexModel("user_id"),
            IndexModel("refresh_token_hash", unique=True),
            IndexModel("previous_refresh_token_hash"),
            IndexModel("expires_at", expireAfterSeconds=0),
        ]


document_models = [User, OAuthClient, OAuthAuthorization, OAuthGrant]
