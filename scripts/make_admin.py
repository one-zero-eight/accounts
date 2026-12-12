"""Grant a local user admin privileges; production use is deliberately forbidden."""

import asyncio
import sys

from beanie import PydanticObjectId

from src.api.lifespan import setup_repositories
from src.config import settings
from src.config_schema import Environment
from src.storages.mongo.models import User


async def main(uid: str) -> None:
    if settings.environment != Environment.DEVELOPMENT:
        raise RuntimeError("make_admin is available only in development")
    client = await setup_repositories()
    try:
        user = await User.get(PydanticObjectId(uid))
        if user is None:
            raise ValueError("Create the local user through /innohassle-local-dev/login first")
        await user.set({User.innohassle_admin: True})
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
