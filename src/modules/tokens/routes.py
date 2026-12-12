"""Sport credentials and session impersonation."""

import time

from beanie import PydanticObjectId
from fastapi import APIRouter, Request
from pydantic import BaseModel

from src.api import docs
from src.api.dependencies import IMPERSONATE_MAX_AGE_SEC, AdminDep, UserDep, check_session_request
from src.exceptions import NotEnoughPermissionsException, ObjectNotFound, UserWithoutSessionException
from src.modules.tokens.dependencies import SessionDep, SportScopeDep
from src.modules.tokens.legacy import router as legacy_router
from src.modules.tokens.repository import TokenRepository
from src.modules.users.repository import user_repository

router = APIRouter(tags=["Tokens"])
router.include_router(legacy_router)
docs.TAGS_INFO.append({"description": __doc__, "name": str(router.tags[0])})


class TokenData(BaseModel):
    access_token: str


@router.get("/.well-known/jwks.json")
async def get_jwks():
    """Public RSA key for Sport and legacy credentials."""
    return TokenRepository.get_jwks()


@router.get(
    "/tokens/generate-my-sport-token",
    responses={200: {"description": "Token"}, **UserWithoutSessionException.responses},
)
async def generate_my_sport_token(user: UserDep) -> TokenData:
    """Issue a one-day Sport token for the current user."""
    if not user.innopolis_sso:
        raise ObjectNotFound("User without innopolis_sso email")

    token = TokenRepository.create_sport_user_access_token(user.innopolis_sso.email)
    return TokenData(access_token=token)


@router.get(
    "/tokens/generate-sport-token",
    responses={200: {"description": "Token"}, **NotEnoughPermissionsException.responses, **ObjectNotFound.responses},
)
async def generate_sport_token(
    access: SportScopeDep,
    telegram_id: int | None = None,
    innohassle_id: PydanticObjectId | None = None,
    email: str | None = None,
) -> TokenData:
    """Issue a one-day Sport token for the specified user."""
    if not any([telegram_id, innohassle_id, email]):
        raise ObjectNotFound("User not found")

    for_user = await user_repository.wild_read(telegram_id=telegram_id, user_id=innohassle_id, email=email)

    if for_user is None:
        raise ObjectNotFound("User not found")

    if not access.allows(for_user.id):
        raise NotEnoughPermissionsException()

    if not for_user.innopolis_sso:
        raise ObjectNotFound("User without innopolis_sso email")

    token = TokenRepository.create_sport_user_access_token(for_user.innopolis_sso.email)
    return TokenData(access_token=token)


@router.post("/tokens/impersonate", status_code=204)
async def impersonate_user(request: Request, _user: AdminDep, uid: PydanticObjectId) -> None:
    if not await user_repository.exists(uid):
        raise ObjectNotFound("User not found")
    request.session["impersonate_uid"] = str(uid)
    request.session["impersonate_until"] = time.time() + IMPERSONATE_MAX_AGE_SEC


@router.post("/tokens/depersonate", status_code=204)
async def depersonate_user(request: Request, _: SessionDep) -> None:
    check_session_request(request)
    request.session.pop("impersonate_uid", None)
    request.session.pop("impersonate_until", None)
