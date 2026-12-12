"""Resolve service grants and actor headers before signing a token or calling Accounts."""

import re

from beanie import PydanticObjectId
from fastapi import HTTPException, Request

from src.modules.api_keys.repository import authenticate_key
from src.modules.api_keys.schemas import ApiKeyKind, ApiScope
from src.modules.tokens.internal import actor_claims
from src.modules.users.repository import user_repository

USER_HEADER = "X-Innohassle-User-Id"
TELEGRAM_HEADER = "X-Telegram-User-Id"


def actor_headers(request: Request) -> tuple[str | None, str | None]:
    users = request.headers.getlist(USER_HEADER)
    telegram = request.headers.getlist(TELEGRAM_HEADER)
    if len(users) > 1 or len(telegram) > 1 or (users and telegram):
        raise HTTPException(403, "Provide at most one actor header")
    uid = users[0] if users else None
    tid = telegram[0] if telegram else None
    if uid is not None and not re.fullmatch(r"[0-9a-f]{24}", uid):
        raise HTTPException(403, "Invalid Accounts actor ID")
    if tid is not None and (not re.fullmatch(r"[0-9]{1,19}", tid) or not 0 < int(tid) <= 2**63 - 1):
        raise HTTPException(403, "Invalid Telegram actor ID")
    return uid, tid


def bearer_token(request: Request) -> str | None:
    values = request.headers.getlist("Authorization")
    if len(values) > 1:
        raise HTTPException(403, "Repeated Authorization")
    if not values:
        return None
    scheme, separator, token = values[0].partition(" ")
    if scheme.lower() != "bearer" or not separator or not token or token.strip() != token:
        raise HTTPException(401, "Invalid Authorization")
    return token


def reject_actor_headers(request: Request) -> None:
    if actor_headers(request) != (None, None):
        raise HTTPException(403, "Cannot override the signed identity")


async def service_claims(
    request: Request, *, sub: str, scopes: list[ApiScope], owner: str | None, client_id: str | None = None
) -> dict:
    if not scopes:
        raise HTTPException(403, "No scope for this audience")
    uid, tid = actor_headers(request)
    actor = None
    if tid is not None:
        if not any(scope.endswith("/bot") for scope in scopes):
            raise HTTPException(403, "Telegram actors require a bot profile")
        actor = await user_repository.read_by_telegram_id(int(tid))
        if actor is None:
            raise HTTPException(403, "Actor not found")
        uid = str(actor.id)
    if owner is not None:
        if uid is not None and uid != owner:
            raise HTTPException(403, "Cannot override the owner")
        uid = owner
    elif uid is not None:
        # Delegation cannot turn an unrestricted service key into an owner-bound key.
        scopes = [
            scope
            for scope in scopes
            if scope.endswith(("/bot", "/ai-tools")) or scope == ApiScope.ROOM_BOOKING_BOOK_FOR_USER
        ]
        if not scopes:
            raise HTTPException(403, "This credential cannot act on behalf of a user")
    claims = {"typ": "service", "sub": sub, "scope": " ".join(scopes), "act_sub": uid or "all"}
    if client_id:
        claims["client_id"] = client_id
    if uid is not None:
        if actor is None:
            actor = await user_repository.read(PydanticObjectId(uid))
        if actor is None:
            raise HTTPException(403, "Actor not found")
        claims.update(actor_claims(actor, roles=owner is None))
    return claims


async def claims_for_key(request: Request, token: str, aud: str, *, development: bool = False) -> dict:
    key = await authenticate_key(token)
    if development and key.kind != ApiKeyKind.DEVELOPMENT:
        raise HTTPException(403, "Only a development API key may obtain a development token")
    if key.kind == ApiKeyKind.ROOM_TV:
        reject_actor_headers(request)
        if aud != "room-booking" or not key.room_id:
            raise HTTPException(403, "Room TV keys authorize only Room Booking")
        return {"typ": "tv", "room_id": key.room_id, "client_id": str(key.id)}
    owner = None
    if key.kind == ApiKeyKind.DEVELOPMENT:
        if not key.act_sub or key.act_sub != key.issued_by:
            raise HTTPException(403, "Invalid development key owner")
        owner = key.act_sub
    return await service_claims(
        request,
        sub=key.sub,
        scopes=[scope for scope in key.scopes if scope.startswith(aud + "/")],
        owner=owner,
        client_id=str(key.id),
    )
