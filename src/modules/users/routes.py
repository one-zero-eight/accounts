"""
User data and linking users with event groups.
"""

import httpx
from beanie import PydanticObjectId
from fastapi import APIRouter, Body, Query, Request, Response

from src.api import docs
from src.api.dependencies import AdminDep
from src.exceptions import NotEnoughPermissionsException, ObjectNotFound, UserWithoutSessionException
from src.modules.tokens.dependencies import (
    CurrentUserIdDep,
    ExportUsersDep,
    ReadUsersDep,
    verify_access_token_responses,
)
from src.modules.users.repository import user_repository
from src.modules.users.schemas import BulkExportUser, UpdateUserPreferences, ViewUser, view_from_user

router = APIRouter(prefix="/users", tags=["Users"])
docs.TAGS_INFO.append({"description": __doc__, "name": str(router.tags[0])})


@router.get(
    "/me",
    responses={200: {"description": "Current user info"}, **UserWithoutSessionException.responses},
)
async def get_me(user_id: CurrentUserIdDep, request: Request) -> ViewUser:
    """
    Get current user info if authenticated
    """
    user = await user_repository.read(user_id)
    if user is None:
        # clear session cookie if user is not found
        request.session.clear()
        raise UserWithoutSessionException()
    return view_from_user(user)


@router.patch(
    "/me/preferences",
    responses={200: {"description": "Updated current user info"}, **UserWithoutSessionException.responses},
)
async def update_my_preferences(
    preferences: UpdateUserPreferences, user_id: CurrentUserIdDep, request: Request
) -> ViewUser:
    """
    Partially update current user's preferences.
    """
    user = await user_repository.update_preferences(user_id, preferences.model_dump(exclude_unset=True))
    if user is None:
        # clear session cookie if user is not found
        request.session.clear()
        raise UserWithoutSessionException()
    return view_from_user(user)


@router.get(
    "/me/avatar.jpg",
    responses={
        200: {"description": "Avatar for the current user", "content": {"image/*": {}}},
        **UserWithoutSessionException.responses,
        **ObjectNotFound.responses,
    },
)
async def get_avatar(user_id: CurrentUserIdDep, request: Request) -> Response:
    """
    Get current user's Telegram avatar. We proxy the request through our server
    because Telegram CDN URLs may be blocked in some networks.
    """
    user = await user_repository.read(user_id)
    if user is None:
        # clear session cookie if user is not found
        request.session.clear()
        raise UserWithoutSessionException()

    if not user.telegram or not user.telegram.photo_url:
        raise ObjectNotFound("User has no photo")

    client = request.app.state.client

    try:
        response = await client.get(user.telegram.photo_url)
    except httpx.HTTPError:
        raise ObjectNotFound("Failed to fetch avatar")

    if response.status_code != 200:
        raise ObjectNotFound("Avatar not available")

    content_type = response.headers.get("content-type", "")
    content_type = content_type.split(";")[0].strip()
    if not content_type.startswith("image/"):
        content_type = "image/jpeg"

    return Response(
        content=response.content,
        media_type=content_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


SUGGEST_ON_TYPING_LIMIT = 10


@router.get(
    "/suggest-user-on-typing",
    responses={200: {"description": "Hint on type"}, **verify_access_token_responses},
)
async def get_hint_on_type(_: AdminDep, query: str = Query(min_length=3)) -> list[ViewUser]:
    """
    Suggest user on typing, for example when invite to event.
    """
    users = await user_repository.search_by_query_with_rerank(query, limit=SUGGEST_ON_TYPING_LIMIT)

    return [view_from_user(u, include_update_data=False) for u in users]


@router.get(
    "/bulk-export-for-my-uni",
    responses={
        200: {"description": "All users for My Uni"},
        **NotEnoughPermissionsException.responses,
        **verify_access_token_responses,
    },
)
async def bulk_export_for_my_uni(access: ExportUsersDep) -> list[BulkExportUser]:
    if access.owner is None:
        return await user_repository.read_all_for_my_uni_export()
    user = await user_repository.read(PydanticObjectId(access.owner))
    if user is None:
        return []
    view = view_from_user(user)
    return [
        BulkExportUser(
            email=view.innopolis_info.email if view.innopolis_info else None,
            telegram_id=view.telegram_info.id if view.telegram_info else None,
            telegram_alias=view.telegram_info.username if view.telegram_info else None,
        )
    ]


@router.get(
    "/by-telegram-id/{telegram_id}",
    responses={200: {"description": "User info"}, **ObjectNotFound.responses, **verify_access_token_responses},
)
async def get_user_by_telegram_id(telegram_id: int, access: ReadUsersDep) -> ViewUser:
    """
    Get user by telegram id
    """

    user = await user_repository.read_by_telegram_id(telegram_id)
    if user is None or not access.allows(user.id):
        raise ObjectNotFound("User not found")

    return view_from_user(user)


@router.post(
    "/by-id/get-bulk",
    responses={
        200: {"description": "Mapping [user_id -> user or None]"},
        **ObjectNotFound.responses,
        **NotEnoughPermissionsException.responses,
        **verify_access_token_responses,
    },
)
async def get_bulk_users_by_id(
    access: ReadUsersDep, user_ids: list[PydanticObjectId] = Body(min_items=1)
) -> dict[PydanticObjectId, ViewUser | None]:
    """
    Get user by id
    """
    if not access.allows(user_ids):
        raise NotEnoughPermissionsException("Not enough permissions")

    users = await user_repository.read_bulk(user_ids)
    return {user_id: view_from_user(user) if user else None for user_id, user in users.items()}


@router.get(
    "/by-id/{user_id}",
    responses={
        200: {"description": "User info"},
        **ObjectNotFound.responses,
        **verify_access_token_responses,
    },
)
async def get_user_by_id(user_id: PydanticObjectId, access: ReadUsersDep) -> ViewUser:
    """
    Get user by id
    """
    if not access.allows(user_id):
        raise ObjectNotFound("User not found because of insufficient permissions")
    user = await user_repository.read(user_id)
    if user is None:
        raise ObjectNotFound("User not found")
    return view_from_user(user)


@router.post(
    "/by-innomail/get-bulk",
    responses={
        200: {"description": "Mapping [email -> user or None]"},
        **ObjectNotFound.responses,
        **NotEnoughPermissionsException.responses,
        **verify_access_token_responses,
    },
)
async def get_bulk_users_by_innomail(
    access: ReadUsersDep, emails: list[str] = Body(min_length=1)
) -> dict[str, ViewUser | None]:
    """
    Get users by email
    """

    users = await user_repository.read_by_innomail_bulk(emails)
    user_ids = [user.id for user in users.values() if user is not None]
    if not access.allows(user_ids):
        raise NotEnoughPermissionsException("Not enough permissions")
    return {email: view_from_user(user, include_update_data=False) if user else None for email, user in users.items()}


@router.get(
    "/by-innomail/{email}",
    responses={
        200: {"description": "User info"},
        **ObjectNotFound.responses,
        **verify_access_token_responses,
    },
)
async def get_user_by_innomail(email: str, access: ReadUsersDep) -> ViewUser:
    """
    Get user by email
    """
    user = await user_repository.read_by_innomail(email)
    if user is None or not access.allows(user.id):
        raise ObjectNotFound("User not found")
    return view_from_user(user)
