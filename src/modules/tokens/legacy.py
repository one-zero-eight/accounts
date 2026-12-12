"""Temporary RS256 exchange. Receivers never see these credentials."""

import base64
import json
import re
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated

from beanie import PydanticObjectId
from fastapi import APIRouter, HTTPException, Query, Request, Response
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwt import JWTClaimsRegistry

from src.api.dependencies import UserDep
from src.logging_ import logger
from src.modules.api_keys.schemas import ApiScope
from src.modules.tokens.credentials import reject_actor_headers, service_claims
from src.modules.tokens.expiration import ServiceTokenExpiration, resolve_service_token_expiration
from src.modules.tokens.internal import actor_claims
from src.modules.tokens.repository import TokenRepository
from src.modules.users.repository import user_repository

UID = re.compile(r"[a-f0-9]{24}")
SCOPES = {
    "users": (ApiScope.READ_USERS, ApiScope.SCHEDULE_ASSISTANT_S2S),
    "sport": (ApiScope.ISSUE_SPORT_TOKEN,),
    "parser": (ApiScope.IMPORT_SCHEDULE,),
    "my-uni": (ApiScope.EXPORT_USERS,),
}


def decode(token: str) -> dict:
    try:
        header = json.loads(base64.urlsafe_b64decode(token.split(".", 1)[0] + "==="))
        if not isinstance(header, dict):
            raise HTTPException(401, "Invalid JWT header")
        if header.get("alg") == "Ed25519":
            raise HTTPException(403, "Internal JWTs are not external credentials")
        claims = jwt.decode(token, TokenRepository.public_jwt_key, algorithms=["RS256"]).claims
        JWTClaimsRegistry(exp={"essential": True}).validate(claims)
    except (JoseError, ValueError, TypeError, IndexError, KeyError) as error:
        raise HTTPException(401, "Invalid legacy credential") from error
    if {"act_sub", "actor", "client_id", "iss"} & claims.keys():
        raise HTTPException(403, "Unexpected JWT kind")
    return claims


def grants(scope: str, aud: str, required: ApiScope | None) -> tuple[list[ApiScope], str | None]:
    selected: dict[ApiScope, str | None] = {}
    for word in scope.split():
        name, sep, uid = word.partition(":")
        if sep and (not UID.fullmatch(uid) or not (name in ("users", "sport") or name.endswith(("/bot", "/ai-tools")))):
            raise HTTPException(403, "Invalid personal scope")
        candidates = SCOPES.get(name, ())
        if name in ApiScope:
            candidates = (ApiScope(name),)
        for grant in candidates:
            if not grant.startswith(aud + "/") or (required is not None and required != grant):
                continue
            if grant in selected and selected[grant] != (uid or None):
                raise HTTPException(403, "Ambiguous actor")
            selected[grant] = uid or None
    owners = set(selected.values())
    if len(owners) != 1:
        raise HTTPException(403, "Missing scope or ambiguous actor")
    return list(selected), owners.pop()


async def exchange(request: Request, token: str, aud: str, *, required: ApiScope | None = None) -> dict:
    payload = decode(token)
    if "room_id" in payload:
        reject_actor_headers(request)
        room = payload["room_id"]
        if (
            aud != "room-booking"
            or payload.get("aud") != aud
            or not isinstance(room, str)
            or not room
            or {"uid", "scope", "sub"} & payload.keys()
        ):
            raise HTTPException(403, "Invalid Room TV credential")
        result = {"typ": "tv", "room_id": room}
        subject = f"room-tv/{room}"
    elif "aud" in payload:
        raise HTTPException(403, "Unexpected legacy audience")
    elif "uid" in payload:
        reject_actor_headers(request)
        uid = payload["uid"]
        if (
            not isinstance(uid, str)
            or not UID.fullmatch(uid)
            or "sub" in payload
            or payload.get("scope") not in ("me", None)
        ):
            raise HTTPException(401, "Invalid user credential")
        user = await user_repository.read(PydanticObjectId(uid))
        if user is None:
            raise HTTPException(401, "User no longer exists")
        subject = uid
        result = {"typ": "user", "uid": uid, "sub": uid, **actor_claims(user)}
    else:
        subject = payload.get("sub")
        scope = payload.get("scope")
        if (
            not isinstance(subject, str)
            or not subject.strip()
            or not isinstance(scope, str)
            or {"email", "telegram_id"} & payload.keys()
        ):
            raise HTTPException(401, "Invalid service credential")
        scopes, owner = grants(scope, aud, required)
        # Old subjects were unrestricted strings. Do not copy control characters into proxy headers.
        label = re.sub(r"[^a-zA-Z0-9._:/-]", "_", subject)[:64]
        if UID.fullmatch(label.lower()):
            label = "legacy/" + label
        result = await service_claims(request, sub=label, scopes=scopes, owner=owner)
    logger.info("Legacy exchange %s", json.dumps({"sub": subject, "aud": aud}))
    return result


router = APIRouter(prefix="/tokens", tags=["Legacy tokens"], deprecated=True)


class LegacyScope(StrEnum):
    USERS = "users"
    SPORT = "sport"
    PARSER = "parser"
    EXPORT = "my-uni"
    OWN_USERS = "users:me"
    OWN_SPORT = "sport:me"


def issue(response: Response, claims: dict, expires: datetime) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    token = jwt.encode(
        {"alg": "RS256", "kid": "public"},
        {**claims, "iat": datetime.now(UTC), "exp": expires},
        TokenRepository.private_jwt_key,
        algorithms=["RS256"],
    )
    return {"access_token": token}


@router.get("/generate-my-token")
async def generate_my_token(user: UserDep, response: Response) -> dict[str, str]:
    claims = {"uid": str(user.id), "scope": "me"}
    if user.innopolis_sso:
        claims["email"] = user.innopolis_sso.email
    if user.telegram:
        claims["telegram_id"] = user.telegram.id
    return issue(response, claims, datetime.now(UTC) + timedelta(days=1))


@router.get("/generate-service-token")
async def generate_service_token(
    user: UserDep,
    response: Response,
    sub: str,
    scopes: Annotated[list[LegacyScope], Query()] = [LegacyScope.USERS],
    expiration: ServiceTokenExpiration = ServiceTokenExpiration.auto,
    only_for_me: bool = False,
) -> dict[str, str]:
    if only_for_me:
        if not set(scopes) <= {LegacyScope.USERS, LegacyScope.SPORT, LegacyScope.OWN_USERS, LegacyScope.OWN_SPORT}:
            raise HTTPException(403, "Only personal scopes are allowed")
        scopes = [LegacyScope(scope.removesuffix(":me") + ":me") for scope in scopes]
    if not user.is_admin and any(scope not in (LegacyScope.OWN_USERS, LegacyScope.OWN_SPORT) for scope in scopes):
        raise HTTPException(403, "Only personal scopes are allowed")
    resolved = [scope.replace(":me", f":{user.id}") for scope in scopes]
    return issue(response, {"sub": sub, "scope": " ".join(resolved)}, resolve_service_token_expiration(expiration))
