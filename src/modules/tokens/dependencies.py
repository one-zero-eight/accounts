"""Accounts authorizes its own endpoints without a gateway round trip."""

import json
from dataclasses import dataclass
from typing import Annotated

from beanie import PydanticObjectId
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.api.dependencies import _get_uid_from_session, get_optional_admin_from_session, session_scheme
from src.logging_ import logger
from src.modules.api_keys.schemas import ApiScope
from src.modules.tokens import legacy
from src.modules.tokens.credentials import bearer_token, claims_for_key

bearer = HTTPBearer(scheme_name="Bearer", description="Accounts API key", auto_error=False)
BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
SessionDep = Annotated[str | None, Depends(session_scheme)]


@dataclass(frozen=True)
class Access:
    owner: str | None = None

    def allows(self, target: PydanticObjectId | list[PydanticObjectId] | None) -> bool:
        if self.owner is None:
            return True
        ids = target if isinstance(target, list) else [target]
        return bool(ids) and all(str(uid) == self.owner for uid in ids)


@dataclass(frozen=True)
class ServiceKey:
    scope: ApiScope


@dataclass(frozen=True)
class AdminSession:
    pass


@dataclass(frozen=True)
class Accept:
    key: ServiceKey
    session: AdminSession | None = None

    @property
    def options(self) -> list[str]:
        options = [f"ServiceKey({self.key.scope})"]
        if self.session:
            options.append("AdminSession")
        return options

    async def __call__(self, request: Request, _bearer: BearerDep, _session: SessionDep) -> Access:
        token = bearer_token(request)
        if token is None:
            if self.session:
                admin = await get_optional_admin_from_session(request)
                if admin:
                    logger.info(
                        "Accounts authorization %s",
                        json.dumps(
                            {"sub": str(admin.id), "accepted": "AdminSession", "operation": request.scope["route"].path}
                        ),
                    )
                    return Access()
            raise HTTPException(401, "An Accounts credential is required", headers={"WWW-Authenticate": "Bearer"})
        scope = self.key.scope
        if token.startswith("inh_"):
            claims = await claims_for_key(request, token, "accounts")
        else:
            claims = await legacy.exchange(request, token, "accounts", required=scope)
        scopes = claims.get("scope", "").split()
        if scope not in scopes:
            raise HTTPException(403, "Insufficient scope")
        owner = claims["act_sub"] if claims["act_sub"] != "all" else None
        logger.info(
            "Accounts authorization %s",
            json.dumps(
                {
                    "sub": claims["sub"],
                    "client_id": claims.get("client_id"),
                    "act_sub": claims["act_sub"],
                    "accepted": scope,
                    "operation": request.scope["route"].path,
                }
            ),
        )
        return Access(owner)


async def current_user_id(request: Request, _session: SessionDep, _bearer: BearerDep) -> PydanticObjectId:
    token = bearer_token(request)
    if token is None:
        return await _get_uid_from_session(request)
    if token.startswith("inh_"):
        raise HTTPException(403, "This operation requires a user")
    claims = await legacy.exchange(request, token, "accounts")
    if "uid" not in claims:
        raise HTTPException(403, "This operation requires a user")
    return PydanticObjectId(claims["uid"])


CurrentUserIdDep = Annotated[PydanticObjectId, Depends(current_user_id)]
ReadUsersDep = Annotated[Access, Depends(Accept(ServiceKey(ApiScope.READ_USERS), AdminSession()))]
ExportUsersDep = Annotated[Access, Depends(Accept(ServiceKey(ApiScope.EXPORT_USERS), AdminSession()))]
SportScopeDep = Annotated[Access, Depends(Accept(ServiceKey(ApiScope.ISSUE_SPORT_TOKEN)))]

verify_access_token_responses = {
    401: {"description": "Missing or invalid credentials"},
    403: {"description": "Insufficient permissions"},
}
