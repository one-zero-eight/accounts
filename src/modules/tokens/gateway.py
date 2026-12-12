"""Credential exchange used only by the gateway. Never accepts an internal JWT as an external credential."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response

from src.api.dependencies import _get_optional_uid_from_session, require_origin
from src.modules.tokens import legacy
from src.modules.tokens.credentials import bearer_token, claims_for_key, reject_actor_headers
from src.modules.tokens.dependencies import BearerDep, SessionDep
from src.modules.tokens.internal import AUDIENCES, InternalTokens, actor_claims
from src.modules.users.repository import user_repository

router = APIRouter(tags=["Internal authorization"])


async def session_claims(request: Request, *, original_method: str) -> dict | None:
    reject_actor_headers(request)
    user_id = await _get_optional_uid_from_session(request)
    if user_id is None:
        if any(name in request.cookies for name in ("__Host-inh-session", "inh-session")):
            raise HTTPException(401, "Invalid session")
        return None
    require_origin(request, original_method)
    user = await user_repository.read(user_id)
    if user is None:
        raise HTTPException(401, "User no longer exists")
    return {"typ": "user", "sub": str(user.id), "uid": str(user.id), **actor_claims(user)}


@router.get("/.well-known/internal-jwks.json")
async def internal_jwks() -> dict:
    return InternalTokens.jwks()


@router.get("/.well-known/dev-jwks.json")
async def development_jwks() -> dict:
    return InternalTokens.jwks(development=True)


@router.get("/internal/token", include_in_schema=False)
async def exchange(request: Request, aud: Annotated[str, Query()]) -> Response:
    if aud not in AUDIENCES:
        raise HTTPException(403, "Unknown audience")
    token = bearer_token(request)
    if token is None:
        claims = await session_claims(request, original_method=request.headers.get("X-Original-Method", "GET"))
        if claims is None:
            return Response(status_code=200)
    elif token.startswith("inh_"):
        claims = await claims_for_key(request, token, aud)
    else:
        claims = await legacy.exchange(request, token, aud)
    return Response(
        headers={
            "X-Internal-Authorization": "Bearer " + InternalTokens.sign(claims, aud),
            "X-Internal-Sub": claims.get("sub") or f"room-tv/{claims.get('client_id', 'legacy')}",
            "Cache-Control": "no-store",
        }
    )


@router.post("/dev/internal-token")
async def development_token(
    request: Request, response: Response, aud: Annotated[str, Query()], _bearer: BearerDep, _session: SessionDep
) -> dict[str, str]:
    """Use a browser session or a development API key to get a one-day local token."""
    response.headers["Cache-Control"] = "no-store"
    if aud not in AUDIENCES:
        raise HTTPException(403, "Unknown audience")
    token = bearer_token(request)
    claims = (
        await claims_for_key(request, token, aud, development=True)
        if token
        else await session_claims(request, original_method="POST")
    )
    if claims is None:
        raise HTTPException(401, "A session or development API key is required")
    return {"access_token": InternalTokens.sign(claims, aud, development=True)}
