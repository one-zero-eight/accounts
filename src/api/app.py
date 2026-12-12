__all__ = ["app"]

from fastapi import FastAPI
from fastapi_swagger import patch_fastapi
from starlette.middleware.cors import CORSMiddleware

import src.logging_  # noqa: F401
from src.api import docs
from src.api.dependencies import SESSION_COOKIE
from src.api.lifespan import lifespan
from src.api.openapi import configure_auth_schema
from src.api.session import MirrorAwareSessionMiddleware
from src.config import settings
from src.config_schema import Environment

app = FastAPI(
    title=docs.TITLE,
    summary=docs.SUMMARY,
    description=docs.DESCRIPTION,
    version=docs.VERSION,
    contact=docs.CONTACT_INFO,
    license_info=docs.LICENSE_INFO,
    openapi_tags=docs.TAGS_INFO,
    servers=[
        {"url": settings.app_root_path, "description": "Current"},
    ],
    root_path=settings.app_root_path,
    root_path_in_servers=False,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)

patch_fastapi(app)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origins_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(
    MirrorAwareSessionMiddleware,
    secret_key=settings.auth.session_secret_key.get_secret_value(),
    session_cookie=SESSION_COOKIE,
    legacy_path=(settings.app_root_path or "/accounts/v0") if settings.environment == Environment.PRODUCTION else None,
    max_age=14 * 24 * 60 * 60,  # 14 days, in seconds
    path="/",
    same_site="lax",
    https_only=settings.environment == Environment.PRODUCTION,
    domain=None,
)

from src.modules.users.routes import router as router_users  # noqa: E402, I001
from src.modules.providers.routes import router as router_providers  # noqa: E402, I001
from src.modules.logout import router as router_logout  # noqa: E402, I001
from src.modules.mirror_session import router as router_mirror_session  # noqa: E402, I001
from src.modules.tokens.routes import router as router_tokens  # noqa: E402, I001
from src.modules.rooms.routes import router as router_rooms  # noqa: E402, I001

app.include_router(router_users)
app.include_router(router_providers)
app.include_router(router_logout)
app.include_router(router_mirror_session)
app.include_router(router_tokens)
app.include_router(router_rooms)

from src.modules.api_keys.routes import router as router_api_keys  # noqa: E402
from src.modules.tokens.gateway import router as router_gateway  # noqa: E402

app.include_router(router_api_keys)
app.include_router(router_gateway)
configure_auth_schema(app)
