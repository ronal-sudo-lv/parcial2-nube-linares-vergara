from datetime import datetime, timedelta, timezone
from fakeredis.aioredis import FakeRedis
import jwt
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.main import create_app

TEST_JWT_SECRET = "test-secret-key-notif-ops-techcore-32bytes"


@pytest_asyncio.fixture
async def ops_env():
    fake_redis = FakeRedis(decode_responses=True)
    settings = Settings(
        redis_url="redis://localhost:6379/0",
        ordenes_stream="stream:ordenes",
        consumer_group="cg-notificaciones-ops",
        consumer_name="ops-worker-1",
        consumer_enabled=False,
        trello_enabled=False,
        jwt_secret=TEST_JWT_SECRET,
        jwt_issuer="techcore-auth",
        jwt_audience="techcore-services",
    )
    app = create_app(custom_settings=settings, custom_redis=fake_redis, enable_background_worker=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {"app": app, "client": client, "redis": fake_redis, "settings": settings}
    await fake_redis.aclose()


def make_token(sub: str, roles: list[str], secret: str = TEST_JWT_SECRET) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": sub,
        "roles": roles,
        "iss": "techcore-auth",
        "aud": "techcore-services",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")
