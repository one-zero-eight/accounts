"""Development configuration, local owner login and administration against isolated MongoDB."""

import importlib
import os
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

import httpx
import pytest
from beanie import PydanticObjectId
from fastapi import FastAPI
from pydantic import SecretStr
from starlette.middleware.sessions import SessionMiddleware

from src.config import settings
from src.config_schema import Accounts, Environment, Settings
from src.storages.mongo.models import User

pytestmark = pytest.mark.anyio


async def test_local_login_copies_only_the_owner_profile_not_production_admin(database, monkeypatch):
    owner, other = PydanticObjectId(), PydanticObjectId()
    configured = Accounts(api_url="https://production-accounts.test", api_key="inh_svc_dev_fixture-only")
    monkeypatch.setattr(settings, "prod_accounts", configured)
    from src.modules.providers.innohassle import routes

    module = importlib.reload(routes)
    requests = []

    def boundary(request):
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer inh_svc_dev_fixture-only"
        if request.url.path != f"/users/by-id/{owner}":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "id": str(owner),
                "innohassle_admin": True,
                "innopolis_info": {
                    "email": "self@innopolis.university",
                    "name": "Owner",
                    "is_student": True,
                    "updated_at": datetime.now(UTC).isoformat(),
                },
                "telegram_info": {
                    "id": 1001,
                    "first_name": "Owner",
                    "username": "owner",
                    "updated_at": datetime.now(UTC).isoformat(),
                },
            },
        )

    original_client = httpx.AsyncClient

    def client_with_boundary(*args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(boundary))
        return original_client(*args, **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", client_with_boundary)
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="fixture-session")
    app.include_router(module.router)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            assert (await client.post("/innohassle-local-dev/login", params={"user_id": str(other)})).status_code == 404
            assert (
                await client.post("/innohassle-local-dev/login", params={"user_id": "../users/me"})
            ).status_code == 422
            assert (await client.post("/innohassle-local-dev/login", params={"user_id": str(owner)})).status_code == 200
        local = await User.get(owner)
        assert local is not None and local.innopolis_sso.email == "self@innopolis.university"
        assert local.innopolis_sso.is_student and local.telegram.id == 1001 and local.telegram.username == "owner"
        assert local.innohassle_admin is False
        assert len(requests) == 2
    finally:
        monkeypatch.setattr(settings, "prod_accounts", None)
        importlib.reload(module)


async def test_make_admin_updates_only_the_local_user(database, monkeypatch):
    from scripts.make_admin import main

    user = await User().insert()
    collection = User.get_settings().name
    uri = os.environ.get(
        "ACCOUNTS_TEST_MONGO_URI",
        "mongodb://test:test@127.0.0.1:37017/?authSource=admin&directConnection=true&replicaSet=rs0",
    )
    parts = urlsplit(uri)
    monkeypatch.setattr(settings, "environment", Environment.DEVELOPMENT)
    monkeypatch.setattr(settings.mongo, "uri", SecretStr(urlunsplit(parts._replace(path="/" + database.name))))
    await main(str(user.id))
    stored = await database[collection].find_one({"_id": user.id})
    assert stored["innohassle_admin"] is True


async def test_make_admin_refuses_production_without_opening_a_database(monkeypatch):
    from scripts.make_admin import main

    monkeypatch.setattr(settings, "environment", Environment.PRODUCTION)
    with pytest.raises(RuntimeError, match="development"):
        await main(str(PydanticObjectId()))


def test_environment_and_production_signing_keys_are_required():
    base = {
        "web_url": "http://test",
        "mongo": {"uri": "mongodb://localhost/test"},
        "auth": {"session_secret_key": "fixture"},
    }
    with pytest.raises(ValueError, match="environment"):
        Settings.model_validate(base)
    with pytest.raises(ValueError, match="Ed25519"):
        Settings.model_validate({**base, "environment": "production"})
    assert Settings.model_validate({**base, "environment": "development"}).environment == Environment.DEVELOPMENT
    with pytest.raises(ValueError, match="development API key"):
        Accounts(api_key="inh_svc_not-bound")


async def test_accounts_lifespan_closes_mongo_when_signer_initialization_fails(database, monkeypatch):
    from pymongo.errors import InvalidOperation

    module = importlib.import_module("src.api.lifespan")
    original = module.AsyncIOMotorClient
    clients = []

    def connect(*args, **kwargs):
        client = original(*args, **kwargs)
        clients.append(client)
        return client

    uri = os.environ.get(
        "ACCOUNTS_TEST_MONGO_URI",
        "mongodb://test:test@127.0.0.1:37017/?authSource=admin&directConnection=true&replicaSet=rs0",
    )
    parts = urlsplit(uri)
    monkeypatch.setattr(settings.mongo, "uri", SecretStr(urlunsplit(parts._replace(path="/" + database.name))))
    monkeypatch.setattr(module, "AsyncIOMotorClient", connect)
    monkeypatch.setattr(settings, "environment", Environment.PRODUCTION)
    monkeypatch.setattr(settings.auth, "internal_signing_key", SecretStr("not-a-private-key"))
    monkeypatch.setattr(settings.auth, "internal_signing_kid", "invalid-test")

    async def fail_during_startup():
        async with module.lifespan(FastAPI()):
            pytest.fail("Invalid production signer must prevent startup")

    with pytest.raises(ValueError):
        await fail_during_startup()
    assert len(clients) == 1
    with pytest.raises(InvalidOperation, match="after close"):
        await clients[0].admin.command("ping")
