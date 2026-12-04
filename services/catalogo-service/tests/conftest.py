"""Fixtures de catalogo-service: SQLite en archivo temporal + fakeredis (sin Docker)."""
import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["DB_SCHEMA"] = ""  # Sin esquema: SQLite no los tiene
os.environ["OTEL_ENABLED"] = "false"
os.environ["LOG_LEVEL"] = "WARNING"

from datetime import datetime, timedelta, timezone  # noqa: E402

import jwt  # noqa: E402
import pytest_asyncio  # noqa: E402
from fakeredis.aioredis import FakeRedis  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.config import Settings  # noqa: E402
from app.database import Base  # noqa: E402
from app.main import create_app  # noqa: E402

SECRETO = "test-secret-key-catalogo-techcore-32bytes-min"


def make_token(sub: str = "admin-1", roles: tuple[str, ...] = ("admin",), secret: str = SECRETO) -> str:
    ahora = datetime.now(timezone.utc)
    claims = {"sub": sub, "roles": list(roles), "iss": "techcore-auth", "aud": "techcore-services",
              "iat": int(ahora.timestamp()), "exp": int((ahora + timedelta(hours=1)).timestamp())}
    return jwt.encode(claims, secret, algorithm="HS256")


def auth(sub: str = "admin-1", roles: tuple[str, ...] = ("admin",)) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(sub, roles)}"}


class RedisCaido:
    """Redis que siempre falla: prueba la degradación del lock distribuido."""
    async def set(self, *a, **k): raise ConnectionError("caido")
    async def get(self, *a, **k): raise ConnectionError("caido")
    async def delete(self, *a, **k): raise ConnectionError("caido")
    async def ping(self, *a, **k): raise ConnectionError("caido")
    async def aclose(self): return None


async def _montar(tmp_path, redis, seed: bool):
    url = f"sqlite+aiosqlite:///{tmp_path / 'catalogo_test.db'}"
    engine = create_async_engine(url, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(database_url=url, db_schema="", jwt_secret=SECRETO, jwt_issuer="techcore-auth",
                        jwt_audience="techcore-services", otel_enabled=False, lock_espera_s=5.0)
    app = create_app(custom_settings=settings, custom_session_factory=factory, custom_redis=redis, enable_seed=seed)
    return app, engine, factory


@pytest_asyncio.fixture
async def env(tmp_path):
    redis = FakeRedis(decode_responses=True)
    app, engine, factory = await _montar(tmp_path, redis, seed=True)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield {"app": app, "client": client, "redis": redis, "factory": factory}
    await redis.aclose()
    await engine.dispose()


@pytest_asyncio.fixture
async def env_sin_redis(tmp_path):
    app, engine, factory = await _montar(tmp_path, RedisCaido(), seed=True)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield {"app": app, "client": client, "factory": factory}
    await engine.dispose()


@pytest_asyncio.fixture
async def env_vacio(tmp_path):
    redis = FakeRedis(decode_responses=True)
    app, engine, factory = await _montar(tmp_path, redis, seed=False)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield {"app": app, "client": client, "redis": redis, "factory": factory}
    await redis.aclose()
    await engine.dispose()
