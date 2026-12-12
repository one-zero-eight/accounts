"""A unique Mongo database per worker/run, with documents reset between independent tests."""

import os
from uuid import uuid4

import pytest
from beanie import init_beanie
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient

from src.api.session import MirrorAwareSessionMiddleware
from src.modules.api_keys.routes import router as keys_router
from src.modules.mirror_session import router as mirror_router
from src.modules.providers.innopolis.schemas import UserInfoFromSSO
from src.modules.providers.telegram.schemas import TelegramWidgetData
from src.modules.rooms.routes import router as rooms_router
from src.modules.tokens.gateway import router as gateway_router
from src.modules.tokens.internal import InternalTokens
from src.modules.tokens.routes import router as tokens_router
from src.modules.users.routes import router as users_router
from src.storages.mongo.models import User, document_models


@pytest.fixture
def anyio_backend():
    return "asyncio"


def mongo_test_uri() -> str:
    return os.environ.get(
        "ACCOUNTS_TEST_MONGO_URI",
        "mongodb://test:test@127.0.0.1:37017/?authSource=admin&directConnection=true&replicaSet=rs0",
    )


@pytest.fixture(scope="session")
def database_name():
    name = "gateway_accounts_" + uuid4().hex
    yield name
    # Drop only this worker/run’s database once, not hundreds of collections on every test.
    with MongoClient(mongo_test_uri(), serverSelectionTimeoutMS=5000, socketTimeoutMS=5000) as client:
        client.drop_database(name)


@pytest.fixture
async def database(database_name):
    client = AsyncIOMotorClient(
        mongo_test_uri(), serverSelectionTimeoutMS=5000, connectTimeoutMS=5000, socketTimeoutMS=5000
    )
    database = client[database_name]
    try:
        await init_beanie(database=database, document_models=document_models)
        try:
            yield database
        finally:
            for name in await database.list_collection_names():
                await database[name].delete_many({})
    finally:
        client.close()


@pytest.fixture
async def gateway_client(database):
    await InternalTokens.initialize()
    user = await User(
        innopolis_sso=UserInfoFromSSO(email="self@innopolis.university", name="Self", is_student=True),
        telegram=TelegramWidgetData(id=1001, first_name="Self", username="self", auth_date=1, hash="test"),
    ).insert()
    other = await User(innopolis_sso=UserInfoFromSSO(email="other@innopolis.university")).insert()
    app = FastAPI()
    app.add_middleware(MirrorAwareSessionMiddleware, secret_key="test-session-secret", session_cookie="inh-session")
    for router in (keys_router, gateway_router, users_router, tokens_router, mirror_router, rooms_router):
        app.include_router(router)

    @app.post("/test/login/{uid}")
    async def login(uid: str, request: Request):
        request.session.clear()
        request.session["uid"] = uid

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://accounts.test", headers={"Origin": "https://innohassle.ru"}
    ) as client:
        await client.post(f"/test/login/{user.id}")
        yield client, user, other
