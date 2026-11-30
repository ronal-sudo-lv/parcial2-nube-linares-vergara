import os
from datetime import datetime, timedelta, timezone
from fakeredis.aioredis import FakeRedis
import jwt
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

from app.config import Settings  # noqa: E402
from app.database import Base  # noqa: E402
from app.main import create_app  # noqa: E402

TEST_JWT_SECRET = "test-secret-key-pedidos-techcore-32bytes-min"


@pytest_asyncio.fixture
async def test_env(tmp_path):
    db_file = tmp_path / "pedidos_test.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    os.environ["DATABASE_URL"] = db_url

    engine = create_async_engine(db_url, future=True)
    async with engine.begin() as conn:
        await conn.execute(text(f"ATTACH DATABASE '{db_file}' AS pedidos_schema"))
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    fake_redis = FakeRedis(decode_responses=True)
    settings = Settings(
        database_url=db_url,
        redis_url="redis://localhost:6379/0",
        outbox_stream="stream:ordenes",
        outbox_worker_enabled=False,
        jwt_secret=TEST_JWT_SECRET,
        jwt_issuer="techcore-auth",
        jwt_audience="techcore-services",
    )
    app = create_app(
        custom_settings=settings,
        custom_session_factory=session_factory,
        custom_redis=fake_redis,
        enable_background_worker=False,
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "app": app,
            "client": client,
            "redis": fake_redis,
            "session_factory": session_factory,
            "settings": settings,
        }

    await fake_redis.aclose()
    await engine.dispose()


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
