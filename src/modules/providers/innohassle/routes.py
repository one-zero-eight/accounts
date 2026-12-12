import httpx
from beanie import PydanticObjectId
from fastapi import APIRouter, Request

from src.config import settings
from src.config_schema import Environment
from src.exceptions import ObjectNotFound
from src.modules.providers.innopolis.schemas import UserInfoFromSSO
from src.modules.providers.telegram.schemas import TelegramWidgetData
from src.modules.users.schemas import ViewUser
from src.storages.mongo.models import User

router = APIRouter(prefix="/innohassle-local-dev")

if settings.prod_accounts:
    if settings.environment == Environment.PRODUCTION:
        raise NotImplementedError("InNoHassle Accounts Provider is not available in production")

    accounts = settings.prod_accounts

    @router.post(
        "/login",
        responses={
            200: {"description": "Success"},
        },
    )
    async def innohassle_accounts_login(user_id: PydanticObjectId, request: Request):
        """Copy your production profile locally using prod_accounts.api_key and your Accounts user_id."""
        request.session.clear()
        user_from_innohassle_accounts = await get_innohassle_user(str(user_id))
        if user_from_innohassle_accounts is None:
            raise ObjectNotFound("User not found")
        user = User.model_validate(user_from_innohassle_accounts, from_attributes=True)

        # check for existence of user in current database
        # if not found, create user
        exists = await User.find_one(User.id == user.id).count()
        if not exists:
            await user.insert()

        request.session["uid"] = str(user.id)

    async def get_innohassle_user(user_id: str) -> User | None:
        async with get_authorized_client() as client:
            response = await client.get(f"{accounts.api_url}/users/by-id/{user_id}")
            try:
                response.raise_for_status()
                view = ViewUser.model_validate(response.json())
                if str(view.id) != user_id:
                    raise ObjectNotFound("Accounts returned another user")
                info, telegram = view.innopolis_info, view.telegram_info
                return User(
                    id=view.id,
                    innopolis_sso=UserInfoFromSSO(
                        email=info.email,
                        name=info.name,
                        is_student=info.is_student,
                        is_staff=info.is_staff,
                        is_college=info.is_college,
                        issued_at=info.updated_at,
                    )
                    if info
                    else None,
                    telegram=TelegramWidgetData(
                        id=telegram.id,
                        first_name=telegram.first_name,
                        last_name=telegram.last_name,
                        username=telegram.username,
                        photo_url=telegram.photo_url,
                        auth_date=int(telegram.updated_at.timestamp()),
                        hash="local-copy",
                    )
                    if telegram
                    else None,
                )
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    return None
                raise e

    def get_authorized_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(headers={"Authorization": f"Bearer {accounts.api_key.get_secret_value()}"})
