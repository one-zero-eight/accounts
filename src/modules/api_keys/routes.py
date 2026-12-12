"""API keys are shown once; list responses never contain keys or hashes."""

from datetime import UTC, datetime, timedelta

from beanie import PydanticObjectId
from fastapi import APIRouter, HTTPException, Response

from src.api.dependencies import AdminDep, UserDep
from src.modules.api_keys.models import ApiKey
from src.modules.api_keys.repository import issue_key, key_view, revoke_key
from src.modules.api_keys.schemas import (
    ApiKeyKind,
    DevelopmentKeyInput,
    IssuedKey,
    KeyView,
    ServiceKeyInput,
)
from src.modules.tokens.expiration import ServiceTokenExpiration, resolve_service_token_expiration

router = APIRouter(prefix="/api-keys", tags=["API keys"])


@router.post("")
async def create_service_key(data: ServiceKeyInput, user: AdminDep, response: Response) -> IssuedKey:
    response.headers["Cache-Control"] = "no-store"
    return await issue_key(
        kind=ApiKeyKind.SERVICE,
        sub=data.sub,
        scopes=data.scopes,
        issued_by=str(user.id),
        expires_at=resolve_service_token_expiration(ServiceTokenExpiration(data.expiration)),
    )


@router.get("")
async def list_keys(_: AdminDep) -> list[KeyView]:
    return [key_view(key) for key in await ApiKey.find_all().sort(-ApiKey.created_at).to_list()]


@router.post("/me")
async def create_development_key(data: DevelopmentKeyInput, user: UserDep, response: Response) -> IssuedKey:
    now = datetime.now(UTC)
    if data.expires_at.tzinfo is None or not now < data.expires_at <= now + timedelta(days=30):
        raise HTTPException(422, "Expiration must be timezone-aware, in the future and at most one month away")
    response.headers["Cache-Control"] = "no-store"
    return await issue_key(
        kind=ApiKeyKind.DEVELOPMENT,
        sub=data.sub,
        scopes=data.scopes,
        issued_by=str(user.id),
        expires_at=data.expires_at,
    )


@router.get("/me")
async def list_development_keys(user: UserDep) -> list[KeyView]:
    keys = await ApiKey.find(ApiKey.kind == ApiKeyKind.DEVELOPMENT, ApiKey.issued_by == str(user.id)).to_list()
    return [key_view(key) for key in keys]


@router.post("/me/{key_id}/revoke", status_code=204)
async def revoke_development_key(key_id: PydanticObjectId, user: UserDep) -> None:
    await revoke_key(key_id, owner=str(user.id))


@router.post("/{key_id}/revoke", status_code=204)
async def revoke_any_key(key_id: PydanticObjectId, _: AdminDep) -> None:
    await revoke_key(key_id)
