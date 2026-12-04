"""
OAuth 2.1 authorization server for third-party apps, in particular MCP clients.

An app registers itself (`/oauth/register`), sends the user to `/oauth/authorize` with a PKCE challenge, and the user is
redirected to the website, which signs them in and asks for approval through `/oauth/requests/...`. The app then
exchanges the code at `/oauth/token` for a 1-hour InNoHassle user access token and a rotating refresh token.
Apps may exchange their access token for a Sport token (RFC 8693). Users can list and revoke apps at `/oauth/grants`.
"""

import base64
import hashlib
import hmac
import re
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, Form, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import ValidationError

from src.api import docs
from src.api.dependencies import UserDep, is_impersonating
from src.config import settings
from src.config_schema import OAuth
from src.exceptions import NotEnoughPermissionsException, ObjectNotFound
from src.modules.oauth import repository
from src.modules.oauth.repository import as_utc, now
from src.modules.oauth.schemas import (
    ClientRegistration,
    ClientRegistrationResponse,
    ConnectedApp,
    ConsentRequest,
    RedirectTo,
)
from src.modules.tokens.repository import TokenRepository
from src.modules.users.repository import user_repository

router = APIRouter(tags=["OAuth"])
docs.TAGS_INFO.append({"description": __doc__, "name": str(router.tags[0])})

SCOPES = {
    "me": "Act on behalf of the user in InNoHassle services",
    "sport": "InNoHassle Sport: hours, trainings, check-in",
}
DEFAULT_SCOPES = ["me", "sport"]
REUSE_GRACE = timedelta(seconds=30)
TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"
NO_STORE = {"Cache-Control": "no-store"}

_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_SCHEME_RE = re.compile(r"[a-z][a-z0-9+.-]*")
_FORBIDDEN_SCHEMES = {"http", "https", "javascript", "data", "file", "vbscript", "about", "blob", "ws", "wss", "ftp"}
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def oauth_settings() -> OAuth:
    if settings.oauth is None:
        raise ObjectNotFound("OAuth is not configured")
    return settings.oauth


OAuthSettings = Annotated[OAuth, Depends(oauth_settings)]


def oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers=NO_STORE)


def parse_scopes(raw: str | None) -> list[str] | None:
    if not raw or not raw.split():
        return list(DEFAULT_SCOPES)
    requested = set(raw.split())
    if not requested <= SCOPES.keys():
        return None
    return [scope for scope in SCOPES if scope == "me" or scope in requested]


def valid_redirect_uri(uri: str) -> bool:
    try:
        parts = urlsplit(uri)
        host = parts.hostname
    except ValueError:
        return False
    if parts.fragment or "#" in uri:
        return False
    if parts.scheme == "https":
        return bool(host)
    if parts.scheme == "http":
        return host in _LOOPBACK_HOSTS
    return bool(_SCHEME_RE.fullmatch(parts.scheme)) and parts.scheme not in _FORBIDDEN_SCHEMES


def redirect_uri_matches(requested: str, registered: str) -> bool:
    if requested == registered:
        return True
    try:
        a, b = urlsplit(requested), urlsplit(registered)
        if a.scheme != "http" or b.scheme != "http":
            return False
        if a.hostname not in _LOOPBACK_HOSTS or a.hostname != b.hostname:
            return False
        return a.path == b.path and a.query == b.query
    except ValueError:
        return False


def redirect_with(uri: str, params: dict[str, str | None]) -> str:
    parts = urlsplit(uri)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query += [(key, value) for key, value in params.items() if value is not None]
    return urlunsplit(parts._replace(query=urlencode(query)))


def redirect_target(uri: str) -> str:
    parts = urlsplit(uri)
    if parts.scheme == "https":
        return parts.hostname or ""
    if parts.scheme == "http":
        return "localhost"
    return f"{parts.scheme}:"


def check_origin(request: Request) -> None:
    # Prevent CSRF: browsers always send Origin with such a request.
    origin = request.headers.get("origin")
    if origin is None or not re.fullmatch(settings.cors_allow_origins_regex, origin):
        raise NotEnoughPermissionsException("Origin is not allowed")


def metadata(oauth: OAuth) -> dict:
    issuer = oauth.issuer
    return {
        "issuer": issuer,
        "authorization_endpoint": issuer + "/oauth/authorize",
        "token_endpoint": issuer + "/oauth/token",
        "registration_endpoint": issuer + "/oauth/register",
        "revocation_endpoint": issuer + "/oauth/revoke",
        "jwks_uri": issuer + "/.well-known/jwks.json",
        "scopes_supported": list(SCOPES),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token", TOKEN_EXCHANGE],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "authorization_response_iss_parameter_supported": True,
        # The TS MCP SDK validates openid-configuration against the OIDC schema. No id_token is ever issued.
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256"],
    }


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/openid-configuration")
async def authorization_server_metadata(oauth: OAuthSettings) -> dict:
    """Authorization server metadata (RFC 8414)."""
    return metadata(oauth)


@router.post("/oauth/register", status_code=201, response_model=ClientRegistrationResponse)
async def register_client(request: Request, oauth: OAuthSettings):
    """Dynamic client registration (RFC 7591). Every client is public: it authenticates with PKCE only."""
    try:
        registration = ClientRegistration.model_validate(await request.json())
    except (ValidationError, ValueError):
        return oauth_error("invalid_client_metadata", "Invalid client metadata")
    if registration.grant_types is not None and not set(registration.grant_types) <= {
        "authorization_code",
        "refresh_token",
    }:
        return oauth_error("invalid_client_metadata", "Unsupported grant_types")
    if registration.response_types is not None and set(registration.response_types) != {"code"}:
        return oauth_error("invalid_client_metadata", "Unsupported response_types")
    if not all(valid_redirect_uri(uri) for uri in registration.redirect_uris):
        return oauth_error("invalid_redirect_uri", "Invalid redirect_uris")

    client = await repository.create_client(registration.client_name, registration.redirect_uris)
    body = ClientRegistrationResponse(
        client_id=client.client_id,
        client_id_issued_at=int(as_utc(client.created_at).timestamp()),
        client_name=client.client_name,
        redirect_uris=client.redirect_uris,
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )
    return JSONResponse(body.model_dump(), status_code=201, headers=NO_STORE)


@router.get("/oauth/authorize", response_class=RedirectResponse, status_code=302)
async def authorize(
    oauth: OAuthSettings,
    response_type: Annotated[str | None, Query()] = None,
    client_id: Annotated[str | None, Query()] = None,
    redirect_uri: Annotated[str | None, Query()] = None,
    code_challenge: Annotated[str | None, Query()] = None,
    code_challenge_method: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
    scope: Annotated[str | None, Query()] = None,
    resource: Annotated[str | None, Query()] = None,
):
    """
    Authorization endpoint. Redirects to the website, where the user approves the app.
    Errors that cannot be trusted to a redirect (unknown client or redirect_uri) are answered as JSON.
    """
    client = await repository.read_client(client_id)
    if client is None:
        return oauth_error("invalid_request", "Unknown client_id")
    if not redirect_uri or not any(redirect_uri_matches(redirect_uri, uri) for uri in client.redirect_uris):
        return oauth_error("invalid_request", "redirect_uri is not registered")

    def fail(error: str, description: str) -> RedirectResponse:
        params = {"error": error, "error_description": description, "state": state, "iss": oauth.issuer}
        return RedirectResponse(redirect_with(redirect_uri, params), status_code=302, headers=NO_STORE)

    if response_type != "code":
        return fail("unsupported_response_type", "Only response_type=code is supported")
    if code_challenge_method != "S256" or not code_challenge or not _CHALLENGE_RE.fullmatch(code_challenge):
        return fail("invalid_request", "PKCE with code_challenge_method=S256 is required")
    scopes = parse_scopes(scope)
    if scopes is None:
        return fail("invalid_scope", "Unknown scope")
    if resource is not None and resource not in oauth.resources:
        return fail("invalid_target", "Unknown resource")

    request_id = await repository.create_request(
        client_id=client.client_id,
        redirect_uri=redirect_uri,
        scopes=scopes,
        resource=resource,
        state=state,
        code_challenge=code_challenge,
    )
    return RedirectResponse(
        redirect_with(oauth.consent_url, {"request": request_id}), status_code=302, headers=NO_STORE
    )


@router.get("/oauth/requests/{request_id}", responses={**ObjectNotFound.responses})
async def read_consent_request(request_id: str, user: UserDep, oauth: OAuthSettings) -> ConsentRequest:
    """What the app asks for. Called by the website consent page."""
    pending = await repository.read_pending_request(request_id)
    client = await repository.read_client(pending.client_id) if pending else None
    if pending is None or client is None:
        raise ObjectNotFound("Authorization request not found or expired")
    return ConsentRequest(
        client_name=client.client_name,
        redirect_uri=pending.redirect_uri,
        redirect_target=redirect_target(pending.redirect_uri),
        scopes=pending.scopes,
        expires_at=pending.expires_at,
    )


@router.post(
    "/oauth/requests/{request_id}/approve",
    responses={**ObjectNotFound.responses, **NotEnoughPermissionsException.responses},
)
async def approve_consent_request(request_id: str, request: Request, user: UserDep, oauth: OAuthSettings) -> RedirectTo:
    """The user allows the app. Returns the URL of the app with the authorization code."""
    check_origin(request)
    if is_impersonating(request):
        raise NotEnoughPermissionsException("Not available while impersonating")
    approved = await repository.approve_request(request_id, user.id)
    if approved is None:
        raise ObjectNotFound("Authorization request not found or expired")
    doc, code = approved
    params = {"code": code, "state": doc.get("state"), "iss": oauth.issuer}
    return RedirectTo(redirect_to=redirect_with(doc["redirect_uri"], params))


@router.post(
    "/oauth/requests/{request_id}/deny",
    responses={**ObjectNotFound.responses, **NotEnoughPermissionsException.responses},
)
async def deny_consent_request(request_id: str, request: Request, user: UserDep, oauth: OAuthSettings) -> RedirectTo:
    """The user denies the app. Returns the URL of the app with `error=access_denied`."""
    check_origin(request)
    doc = await repository.deny_request(request_id)
    if doc is None:
        raise ObjectNotFound("Authorization request not found or expired")
    params = {"error": "access_denied", "state": doc.get("state"), "iss": oauth.issuer}
    return RedirectTo(redirect_to=redirect_with(doc["redirect_uri"], params))


def token_response(
    oauth: OAuth, user: Any, grant_id: str, client_id: str, scopes: list[str], refresh_token: str
) -> JSONResponse:
    access_token = TokenRepository.create_oauth_access_token(
        user, issuer=oauth.issuer, client_id=client_id, grant_id=grant_id, scopes=scopes
    )
    return JSONResponse(
        {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": int(TokenRepository.OAUTH_ACCESS_TOKEN_LIFETIME.total_seconds()),
            "refresh_token": refresh_token,
            "scope": " ".join(scopes),
        },
        headers=NO_STORE,
    )


def pkce_matches(code_verifier: str | None, code_challenge: str) -> bool:
    if not code_verifier or not _VERIFIER_RE.fullmatch(code_verifier):
        return False
    digest = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
    return hmac.compare_digest(digest, code_challenge)


async def grant_authorization_code(
    oauth: OAuth,
    code: str | None,
    redirect_uri: str | None,
    code_verifier: str | None,
    client_id: str | None,
    resource: str | None,
) -> JSONResponse:
    if not code or not redirect_uri or not code_verifier or not client_id:
        return oauth_error("invalid_request", "code, redirect_uri, code_verifier and client_id are required")
    doc = await repository.take_code(code)
    if (
        doc is None
        or as_utc(doc["expires_at"]) <= now()
        or doc["client_id"] != client_id
        or doc["redirect_uri"] != redirect_uri
        or (resource is not None and resource != doc.get("resource"))
        or not pkce_matches(code_verifier, doc["code_challenge"])
    ):
        return oauth_error("invalid_grant", "Invalid, expired or already used code")
    user = await user_repository.read(doc["user_id"])
    client = await repository.read_client(client_id)
    if user is None or client is None:
        return oauth_error("invalid_grant", "User or client not found")
    grant, refresh_token = await repository.create_grant(
        user_id=user.id, client=client, scopes=doc["scopes"], resource=doc.get("resource")
    )
    return token_response(oauth, user, str(grant.id), client_id, doc["scopes"], refresh_token)


async def grant_refresh_token(
    oauth: OAuth, refresh_token: str | None, client_id: str | None, scope: str | None
) -> JSONResponse:
    if not refresh_token:
        return oauth_error("invalid_request", "refresh_token is required")
    rotated = await repository.rotate_grant(refresh_token)
    if rotated is None:
        previous = await repository.read_grant_by_previous_token(refresh_token)
        if previous is not None:
            rotated_at = previous.get("rotated_at")
            if rotated_at is None or as_utc(rotated_at) <= now() - REUSE_GRACE:
                # An old token again: it leaked, or the client lost the new one. Revoke the whole family.
                await repository.delete_grant(previous["_id"])
        return oauth_error("invalid_grant", "Invalid or expired refresh token")
    doc, new_token = rotated
    if client_id is not None and client_id != doc["client_id"]:
        await repository.delete_grant(doc["_id"])
        return oauth_error("invalid_grant", "Refresh token was issued to another client")
    scopes = doc["scopes"]
    if scope is not None and scope.split():
        requested = set(scope.split())
        if not requested <= set(scopes):
            return oauth_error("invalid_scope", "Scope is wider than the grant")
        scopes = [item for item in scopes if item in requested]
    user = await user_repository.read(doc["user_id"])
    if user is None:
        await repository.delete_grant(doc["_id"])
        return oauth_error("invalid_grant", "User not found")
    return token_response(oauth, user, str(doc["_id"]), doc["client_id"], scopes, new_token)


async def grant_token_exchange(
    subject_token: str | None, subject_token_type: str | None, audience: str | None
) -> JSONResponse:
    if not subject_token or subject_token_type != ACCESS_TOKEN_TYPE:
        return oauth_error("invalid_request", f"subject_token with subject_token_type={ACCESS_TOKEN_TYPE} is required")
    if audience != "sport":
        return oauth_error("invalid_target", "Only audience=sport is supported")
    claims = TokenRepository.decode_oauth_access_token(subject_token)
    if claims is None or "sport" not in str(claims.get("scope") or "").split():
        return oauth_error("invalid_grant", "Invalid access token or no sport scope")
    if not isinstance(claims.get("uid"), str) or await repository.read_grant(claims["grant_id"], claims["uid"]) is None:
        return oauth_error("invalid_grant", "The app is no longer connected")
    try:
        user = await user_repository.read(PydanticObjectId(claims["uid"]))
    except Exception:
        user = None
    if user is None or user.innopolis_sso is None:
        return oauth_error("invalid_grant", "User without Innopolis email")
    sport_token = TokenRepository.create_sport_user_access_token(user.innopolis_sso.email)
    return JSONResponse(
        {
            "access_token": sport_token,
            "issued_token_type": ACCESS_TOKEN_TYPE,
            "token_type": "Bearer",
            "expires_in": 86400,
        },
        headers=NO_STORE,
    )


@router.post("/oauth/token")
async def token(
    oauth: OAuthSettings,
    grant_type: Annotated[str | None, Form()] = None,
    code: Annotated[str | None, Form()] = None,
    redirect_uri: Annotated[str | None, Form()] = None,
    code_verifier: Annotated[str | None, Form()] = None,
    client_id: Annotated[str | None, Form()] = None,
    refresh_token: Annotated[str | None, Form()] = None,
    scope: Annotated[str | None, Form()] = None,
    resource: Annotated[str | None, Form()] = None,
    subject_token: Annotated[str | None, Form()] = None,
    subject_token_type: Annotated[str | None, Form()] = None,
    audience: Annotated[str | None, Form()] = None,
):
    """
    Token endpoint: `authorization_code`, `refresh_token` (rotating) and token exchange (RFC 8693) of an access token
    for a Sport token (`audience=sport`).
    """
    if grant_type == "authorization_code":
        return await grant_authorization_code(oauth, code, redirect_uri, code_verifier, client_id, resource)
    if grant_type == "refresh_token":
        return await grant_refresh_token(oauth, refresh_token, client_id, scope)
    if grant_type == TOKEN_EXCHANGE:
        return await grant_token_exchange(subject_token, subject_token_type, audience)
    if not grant_type:
        return oauth_error("invalid_request", "grant_type is required")
    return oauth_error("unsupported_grant_type", "Unsupported grant_type")


@router.post("/oauth/revoke")
async def revoke(
    oauth: OAuthSettings,
    token: Annotated[str | None, Form()] = None,
    token_type_hint: Annotated[str | None, Form()] = None,
    client_id: Annotated[str | None, Form()] = None,
) -> Response:
    """Revoke a refresh token or an access token (RFC 7009): the app is disconnected. Always answers 200."""
    if token:
        await repository.delete_grant_by_token_hash(repository.sha256(token), client_id)
        claims = TokenRepository.decode_oauth_access_token(token)
        if claims is not None and isinstance(claims.get("uid"), str):
            grant = await repository.read_grant(claims["grant_id"], claims["uid"])
            if grant is not None and (client_id is None or grant["client_id"] == client_id):
                await repository.delete_grant(grant["_id"], PydanticObjectId(claims["uid"]))
    return Response(status_code=200, headers=NO_STORE)


@router.get("/oauth/grants")
async def list_connected_apps(user: UserDep) -> list[ConnectedApp]:
    """Apps the user has allowed, the latest used first."""
    grants = await repository.list_grants(user.id)
    return [
        ConnectedApp(
            id=str(grant.id),
            client_name=grant.client_name,
            scopes=grant.scopes,
            created_at=grant.created_at,
            last_used_at=grant.last_used_at,
        )
        for grant in grants
    ]


@router.delete(
    "/oauth/grants/{grant_id}",
    status_code=204,
    responses={**ObjectNotFound.responses, **NotEnoughPermissionsException.responses},
)
async def revoke_connected_app(grant_id: PydanticObjectId, request: Request, user: UserDep):
    """Disconnect an app: its refresh token stops working at once, and its access token within an hour."""
    check_origin(request)
    if not await repository.delete_grant(grant_id, user.id):
        raise ObjectNotFound("Connected app not found")
    return None
