__all__ = ["UserIdDep", "OptionalUserIdDep", "UserDep", "AdminDep", "is_impersonating"]

import re
import time
from typing import Annotated

from beanie import PydanticObjectId
from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyCookie

from src.config import Environment, settings
from src.exceptions import NotEnoughPermissionsException, UserWithoutSessionException
from src.modules.tokens.credentials import reject_actor_headers
from src.modules.users.repository import user_repository
from src.storages.mongo.models import User

IMPERSONATE_MAX_AGE_SEC = 4 * 60 * 60  # 4 hours


SESSION_COOKIE = "__Host-inh-session" if settings.environment == Environment.PRODUCTION else "inh-session"
session_scheme = APIKeyCookie(name=SESSION_COOKIE, scheme_name="Session", auto_error=False)


def require_origin(request: Request, method: str) -> None:
    if method.upper() not in {"POST", "PATCH", "PUT", "DELETE"}:
        return
    origins = request.headers.getlist("Origin")
    if len(origins) != 1 or not re.fullmatch(settings.cors_allow_origins_regex, origins[0]):
        raise HTTPException(403, "Origin is not allowed")


def check_session_request(request: Request) -> None:
    if "Authorization" in request.headers:
        raise HTTPException(403, "This operation requires a browser session")
    reject_actor_headers(request)
    require_origin(request, request.method)


async def _get_uid_from_session(
    request: Request, _: Annotated[str | None, Depends(session_scheme)] = None
) -> PydanticObjectId:
    check_session_request(request)
    uid = await _get_optional_uid_from_session(request)
    if uid is None:
        raise UserWithoutSessionException()
    return uid


def is_impersonating(request: Request) -> bool:
    impersonate_until = request.session.get("impersonate_until")
    return bool(request.session.get("impersonate_uid") and impersonate_until and time.time() < impersonate_until)


async def _get_optional_uid_from_session(request: Request) -> PydanticObjectId | None:
    if is_impersonating(request):
        impersonate_uid = request.session.get("impersonate_uid")
        try:
            uid = PydanticObjectId(impersonate_uid)
            if await user_repository.exists(uid):
                return uid
        except (ValueError, TypeError):
            pass
        request.session.pop("impersonate_uid", None)
        request.session.pop("impersonate_until", None)

    uid = request.session.get("uid")
    if uid is None:
        return None
    try:
        uid = PydanticObjectId(uid)
    except (ValueError, TypeError) as error:
        request.session.clear()
        raise UserWithoutSessionException() from error
    exists = await user_repository.exists(uid)
    if not exists:
        request.session.clear()
        raise UserWithoutSessionException()

    return uid


async def _get_user(user_id: Annotated[PydanticObjectId, Depends(_get_uid_from_session)]) -> User:
    user = await user_repository.read(user_id)
    if user is None:
        raise UserWithoutSessionException()
    return user


async def _get_admin_dep(user: User = Depends(_get_user)) -> User:
    if not user.is_admin:
        raise NotEnoughPermissionsException("You are not an admin")
    return user


async def get_optional_admin_from_session(request: Request) -> User | None:
    check_session_request(request)
    uid = await _get_optional_uid_from_session(request)
    if uid is None:
        return None
    user = await user_repository.read(uid)
    if user is None or not user.is_admin:
        return None
    return user


async def optional_session_user(request: Request) -> PydanticObjectId | None:
    check_session_request(request)
    return await _get_optional_uid_from_session(request)


UserIdDep = Annotated[PydanticObjectId, Depends(_get_uid_from_session)]
OptionalUserIdDep = Annotated[PydanticObjectId | None, Depends(optional_session_user)]
UserDep = Annotated[User, Depends(_get_user)]
AdminDep = Annotated[User, Depends(_get_admin_dep)]
