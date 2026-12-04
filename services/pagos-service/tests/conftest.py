"""Fixtures de prueba.

Las variables de entorno se fijan ANTES de importar la app (el esquema de la base y la
telemetría se leen al importar). Base de datos: SQLite en archivo temporal; Redis: fakeredis.
"""

import os

os.environ["DB_SCHEMA"] = ""            # SQLite no tiene esquemas
os.environ["OTEL_ENABLED"] = "false"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["JWT_SECRET"] = "secreto-de-pruebas-con-mas-de-32-caracteres-0123456789"
os.environ["JWT_JWKS_URL"] = ""
os.environ["JWT_ISSUER"] = "techcore-cloud"
os.environ["JWT_AUDIENCE"] = "techcore-api"

import time
import uuid

import fakeredis.aioredis
import httpx
import jwt
import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

from app.acl.puerto import (
    PasarelaNoDisponibleError,
    ResultadoCobro,
    ResultadoReembolso,
    SolicitudCobro,
    SolicitudReembolso,
)
from app.config import Settings
from app.main import create_app

SECRETO = os.environ["JWT_SECRET"]


def hacer_token(sub: str = "cliente-1", roles: tuple[str, ...] = ("cliente",), **extra) -> str:
    ahora = int(time.time())
    claims = {"sub": sub, "roles": list(roles), "iat": ahora, "exp": ahora + 600,
              "iss": "techcore-cloud", "aud": "techcore-api", **extra}
    return jwt.encode(claims, SECRETO, algorithm="HS256")


def auth(sub: str = "cliente-1", roles: tuple[str, ...] = ("cliente",)) -> dict[str, str]:
    return {"Authorization": f"Bearer {hacer_token(sub, roles)}"}


class PasarelaFalsa:
    """Doble de PasarelaPort: cuenta llamadas y permite programar el comportamiento."""

    def __init__(self) -> None:
        self.cobros: list[SolicitudCobro] = []
        self.reembolsos: list[SolicitudReembolso] = []
        self.aprobar = True
        self.reembolso_ok = True
        self.caida = False          # True => responde degradado
        self.cerrado = False

    async def cobrar(self, s: SolicitudCobro) -> ResultadoCobro:
        self.cobros.append(s)
        if self.caida:
            raise PasarelaNoDisponibleError("CIRCUITO_ABIERTO", retry_after_s=7, circuito="open")
        n = len(self.cobros)
        if self.aprobar:
            return ResultadoCobro(True, f"SIM-{n:04d}", None, "NORMAL")
        return ResultadoCobro(False, f"SIM-DEC-{n:04d}", "INSUFFICIENT_FUNDS", "RECHAZO")

    async def reembolsar(self, s: SolicitudReembolso) -> ResultadoReembolso:
        self.reembolsos.append(s)
        if self.caida:
            raise PasarelaNoDisponibleError("CIRCUITO_ABIERTO", retry_after_s=7, circuito="open")
        if self.reembolso_ok:
            return ResultadoReembolso(True, f"RFD-{len(self.reembolsos):04d}")
        return ResultadoReembolso(False, None, "REFUND_NOT_ALLOWED")

    def estado_circuito(self) -> dict:
        return {"estado": "closed"}

    def reiniciar_circuito(self) -> None:
        pass

    async def aclose(self) -> None:
        self.cerrado = True


class RedisCaido:
    """Redis que siempre falla (para probar el modo degradado sin Redis)."""

    async def set(self, *a, **k): raise RedisConnectionError("caido")
    async def get(self, *a, **k): raise RedisConnectionError("caido")
    async def delete(self, *a, **k): raise RedisConnectionError("caido")
    async def ping(self, *a, **k): raise RedisConnectionError("caido")
    async def xadd(self, *a, **k): raise RedisConnectionError("caido")
    async def aclose(self): return None


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'pagos.db'}",
        db_schema="",
        otel_enabled=False,
        pasarela_backoff_base_s=0.01,
        pasarela_backoff_max_s=0.02,
    )


@pytest.fixture
def pasarela() -> PasarelaFalsa:
    return PasarelaFalsa()


@pytest.fixture
def redis_falso():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


async def _cliente(app):
    transporte = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transporte, base_url="http://testserver")


@pytest_asyncio.fixture
async def app(settings, pasarela, redis_falso):
    app = create_app(settings, redis_client=redis_falso, pasarela=pasarela)
    async with app.router.lifespan_context(app):
        yield app


@pytest_asyncio.fixture
async def client(app):
    async with await _cliente(app) as c:
        yield c


@pytest_asyncio.fixture
async def app_sin_redis(settings, pasarela):
    app = create_app(settings, redis_client=RedisCaido(), pasarela=pasarela)
    async with app.router.lifespan_context(app):
        yield app


@pytest_asyncio.fixture
async def client_sin_redis(app_sin_redis):
    async with await _cliente(app_sin_redis) as c:
        yield c


@pytest.fixture
def cuerpo_pago() -> dict:
    return {"orden_id": str(uuid.uuid4()), "monto_cop": "2500000.00"}


def nueva_key() -> str:
    return f"key-{uuid.uuid4().hex[:16]}"
