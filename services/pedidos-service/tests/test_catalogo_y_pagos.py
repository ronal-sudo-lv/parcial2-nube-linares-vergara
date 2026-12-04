"""Integración con catalogo-service (precio autoritativo, reserva/liberación) y consumidor de pagos."""
import json
import uuid

import httpx
import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeRedis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.catalogo_client import CatalogoClient
from app.config import Settings
from app.database import Base
from app.main import create_app
from app.models import Orden, OutboxEvent
from app.pagos_consumer import asegurar_grupo, procesar_lote_pagos
from tests.conftest import TEST_JWT_SECRET, make_token

P1, P2 = uuid.uuid4(), uuid.uuid4()


class CatalogoFalso:
    """Doble de catalogo-service sobre httpx.MockTransport."""

    def __init__(self):
        self.productos = {
            str(P1): {"id": str(P1), "nombre": "Labial Mate", "precio_cop": "34900.00", "stock": 5, "activo": True},
            str(P2): {"id": str(P2), "nombre": "Oso 40 cm", "precio_cop": "79900.00", "stock": 2, "activo": True},
        }
        self.reservas: dict[tuple[str, str], int] = {}
        self.liberadas: set[tuple[str, str]] = set()
        self.caido = False
        self.llamadas: list[tuple[str, str]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.llamadas.append((req.method, req.url.path))
        assert req.headers["authorization"].startswith("Bearer ")  # JWT interno de servicio
        if self.caido:
            return httpx.Response(503)
        partes = req.url.path.strip("/").split("/")
        prod = self.productos.get(partes[1])
        if prod is None:
            return httpx.Response(404, json={"detail": "Producto no encontrado"})
        if len(partes) == 2:
            return httpx.Response(200, json=prod)
        cuerpo = json.loads(req.content)
        clave = (partes[1], cuerpo["referencia"])
        if partes[2] == "reservar":
            if clave in self.reservas:
                return httpx.Response(200, json={"idempotente": True})
            if prod["stock"] < cuerpo["cantidad"]:
                return httpx.Response(409, json={"detail": {"codigo": "STOCK_INSUFICIENTE", "mensaje": "Sin stock", "disponible": prod["stock"]}})
            prod["stock"] -= cuerpo["cantidad"]
            self.reservas[clave] = cuerpo["cantidad"]
            return httpx.Response(200, json={"idempotente": False})
        if clave not in self.reservas:
            return httpx.Response(404, json={"detail": {"codigo": "RESERVA_NO_ENCONTRADA", "mensaje": "x"}})
        if clave not in self.liberadas:
            prod["stock"] += self.reservas[clave]
            self.liberadas.add(clave)
        return httpx.Response(200, json={"idempotente": False})


@pytest_asyncio.fixture
async def env(tmp_path):
    db_file = tmp_path / "pedidos_cat.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    engine = create_async_engine(url, future=True)
    async with engine.begin() as conn:
        await conn.execute(text(f"ATTACH DATABASE '{db_file}' AS pedidos_schema"))
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = FakeRedis(decode_responses=True)
    settings = Settings(database_url=url, outbox_worker_enabled=False, jwt_secret=TEST_JWT_SECRET,
                        jwt_issuer="techcore-auth", jwt_audience="techcore-services",
                        catalogo_url="http://catalogo-service:8000", catalogo_max_intentos=1, otel_enabled=False)
    falso = CatalogoFalso()
    catalogo = CatalogoClient(settings, transport=httpx.MockTransport(falso.handler))
    app = create_app(custom_settings=settings, custom_session_factory=factory, custom_redis=redis,
                     enable_background_worker=False, custom_catalogo=catalogo)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield {"app_state": app.state, "client": client, "falso": falso, "factory": factory, "redis": redis, "settings": settings}
    await redis.aclose()
    await engine.dispose()


def _cuerpo(items):
    return {"items": [{"producto_id": str(pid), "nombre_snapshot": "x", "cantidad": c, "precio_unitario_cop": precio} for pid, c, precio in items]}


def _h(sub="cliente-1", roles=("cliente",)):
    return {"Authorization": f"Bearer {make_token(sub, list(roles))}"}


@pytest.mark.asyncio
async def test_crear_orden_reserva_stock_y_usa_nombre_del_catalogo(env):
    r = await env["client"].post("/orders", json=_cuerpo([(P1, 2, "34900.00"), (P2, 1, "79900.00")]), headers=_h())
    assert r.status_code == 201
    assert r.json()["total_cop"] in ("149700.00", "149700.0", "149700")
    assert {i["nombre_snapshot"] for i in r.json()["items"]} == {"Labial Mate", "Oso 40 cm"}
    assert env["falso"].productos[str(P1)]["stock"] == 3 and env["falso"].productos[str(P2)]["stock"] == 1


@pytest.mark.asyncio
async def test_precio_desactualizado_409_sin_reservar(env):
    r = await env["client"].post("/orders", json=_cuerpo([(P1, 1, "1.00")]), headers=_h())
    assert r.status_code == 409 and r.json()["detail"]["codigo"] == "PRECIO_DESACTUALIZADO"
    assert r.json()["detail"]["precio_actual"] == "34900.00"
    assert env["falso"].reservas == {} and env["falso"].productos[str(P1)]["stock"] == 5


@pytest.mark.asyncio
async def test_producto_inexistente_422_y_pausado_409(env):
    r = await env["client"].post("/orders", json=_cuerpo([(uuid.uuid4(), 1, "10.00")]), headers=_h())
    assert r.status_code == 422
    env["falso"].productos[str(P1)]["activo"] = False
    r2 = await env["client"].post("/orders", json=_cuerpo([(P1, 1, "34900.00")]), headers=_h())
    assert r2.status_code == 409 and r2.json()["detail"]["codigo"] == "PRODUCTO_NO_DISPONIBLE"


@pytest.mark.asyncio
async def test_sin_stock_409_compensa_reservas_previas_y_no_crea_orden(env):
    # P1 alcanza (2 de 5) pero P2 no (3 de 2): la reserva de P1 debe revertirse.
    r = await env["client"].post("/orders", json=_cuerpo([(P1, 2, "34900.00"), (P2, 3, "79900.00")]), headers=_h())
    assert r.status_code == 409 and r.json()["detail"]["codigo"] == "STOCK_INSUFICIENTE"
    assert env["falso"].productos[str(P1)]["stock"] == 5  # compensado
    async with env["factory"]() as s:
        assert (await s.execute(select(Orden))).scalars().all() == []


@pytest.mark.asyncio
async def test_catalogo_caido_503(env):
    env["falso"].caido = True
    r = await env["client"].post("/orders", json=_cuerpo([(P1, 1, "34900.00")]), headers=_h())
    assert r.status_code == 503


@pytest.mark.asyncio
async def test_cancelar_libera_stock_una_sola_vez(env):
    c = env["client"]
    orden = (await c.post("/orders", json=_cuerpo([(P1, 2, "34900.00")]), headers=_h())).json()
    assert env["falso"].productos[str(P1)]["stock"] == 3
    admin = _h("admin-1", ("admin",))
    r = await c.patch(f"/orders/{orden['id']}/status", json={"estado": "CANCELADA"}, headers=admin)
    assert r.status_code == 200 and env["falso"].productos[str(P1)]["stock"] == 5
    await c.patch(f"/orders/{orden['id']}/status", json={"estado": "CANCELADA"}, headers=admin)  # repetido: sin transición
    assert env["falso"].productos[str(P1)]["stock"] == 5


@pytest.mark.asyncio
async def test_cors_permite_la_tienda(env):
    r = await env["client"].options("/orders", headers={"Origin": "http://localhost:8080", "Access-Control-Request-Method": "POST"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:8080"


async def _publicar(redis, tipo, orden_id):
    await redis.xadd("stream:pagos", {"event_id": uuid.uuid4().hex, "event_type": tipo, "aggregate_id": str(orden_id), "trace_id": "a" * 32,
                                      "payload": json.dumps({"orden_id": str(orden_id), "pago_id": uuid.uuid4().hex, "estado": tipo})})


@pytest.mark.asyncio
async def test_pago_aprobado_marca_pagada_y_es_idempotente(env):
    c, redis, f, st = env["client"], env["redis"], env["factory"], env["settings"]
    orden = (await c.post("/orders", json=_cuerpo([(P2, 1, "79900.00")]), headers=_h())).json()
    await asegurar_grupo(redis, st.pagos_stream, st.pagos_consumer_group)
    await _publicar(redis, "pago.aprobado", orden["id"])
    await _publicar(redis, "pago.aprobado", orden["id"])  # duplicado
    intentos: dict = {}
    assert await procesar_lote_pagos(f, redis, st, intentos) == 2
    assert (await c.get(f"/orders/{orden['id']}", headers=_h())).json()["estado"] == "PAGADA"
    async with f() as s:
        eventos = (await s.execute(select(OutboxEvent).where(OutboxEvent.event_type == "OrdenPagada"))).scalars().all()
    assert len(eventos) == 1  # un solo OrdenPagada pese al duplicado


@pytest.mark.asyncio
async def test_pago_rechazado_deja_la_orden_pendiente(env):
    c, redis, f, st = env["client"], env["redis"], env["factory"], env["settings"]
    orden = (await c.post("/orders", json=_cuerpo([(P2, 1, "79900.00")]), headers=_h())).json()
    await asegurar_grupo(redis, st.pagos_stream, st.pagos_consumer_group)
    await _publicar(redis, "pago.rechazado", orden["id"])
    assert await procesar_lote_pagos(f, redis, st, {}) == 1
    assert (await c.get(f"/orders/{orden['id']}", headers=_h())).json()["estado"] == "PENDIENTE_PAGO"


@pytest.mark.asyncio
async def test_mensaje_venenoso_va_a_la_dlq(env):
    redis, f, st = env["redis"], env["factory"], env["settings"]
    await asegurar_grupo(redis, st.pagos_stream, st.pagos_consumer_group)
    await redis.xadd(st.pagos_stream, {"event_type": "pago.aprobado", "payload": "{no es json"})
    intentos: dict = {}
    for _ in range(st.pagos_max_entregas):
        await procesar_lote_pagos(f, redis, st, intentos, leer="0" if intentos else ">")
    assert await redis.xlen(st.pagos_dlq_stream) == 1


@pytest.mark.asyncio
async def test_token_invitado_permite_comprar_y_solo_ver_lo_propio(env):
    c = env["client"]
    assert (await c.post("/auth/guest")).status_code == 404  # apagado por defecto
    env["app_state"].settings.guest_tokens_enabled = True
    t1 = (await c.post("/auth/guest")).json()
    t2 = (await c.post("/auth/guest")).json()
    h1, h2 = {"Authorization": f"Bearer {t1['access_token']}"}, {"Authorization": f"Bearer {t2['access_token']}"}
    orden = (await c.post("/orders", json=_cuerpo([(P1, 1, "34900.00")]), headers=h1)).json()
    assert orden["usuario_id"] == t1["sub"]
    assert (await c.get(f"/orders/{orden['id']}", headers=h1)).status_code == 200
    assert (await c.get(f"/orders/{orden['id']}", headers=h2)).status_code == 403
