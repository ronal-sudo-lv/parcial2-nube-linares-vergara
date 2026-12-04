"""Pagos reales: checkout-session con firma SHA-256, webhooks firmados e idempotentes, eventos en stream:pagos."""
import hashlib
import hmac
import json
import time
import uuid

import fakeredis.aioredis
import httpx
import pytest
import pytest_asyncio

from app.acl.proveedores import crear_proveedor
from app.config import Settings
from app.errors import OrdenNoEncontradaError
from app.main import create_app
from tests.conftest import PasarelaFalsa, RedisCaido, auth

INTEGRIDAD, EVENTOS, MP_SECRET = "integ-secret-test", "events-secret-test", "mp-webhook-secret"


class PedidosFalso:
    def __init__(self):
        self.ordenes: dict[str, dict] = {}

    def nueva(self, usuario="cliente-1", total="149700.00", estado="PENDIENTE_PAGO") -> str:
        oid = str(uuid.uuid4())
        self.ordenes[oid] = {"id": oid, "usuario_id": usuario, "estado": estado, "total_cop": total}
        return oid

    async def obtener_orden(self, orden_id):
        if str(orden_id) not in self.ordenes:
            raise OrdenNoEncontradaError(orden_id=str(orden_id))
        return self.ordenes[str(orden_id)]

    async def aclose(self): ...


def _settings(tmp_path, **kw) -> Settings:
    return Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'p.db'}", db_schema="", otel_enabled=False,
                    pasarela_backoff_base_s=0.01, pasarela_backoff_max_s=0.02, wompi_public_key="pub_test_123",
                    wompi_integrity_secret=INTEGRIDAD, wompi_events_secret=EVENTOS, mercadopago_access_token="TEST-token",
                    mercadopago_webhook_secret=MP_SECRET, checkout_retorno_url="http://localhost:8080/", **kw)


async def _montar(tmp_path, provider, redis=None, transport=None, raise_exc=True):
    st = _settings(tmp_path, payment_provider=provider)
    pedidos, redis = PedidosFalso(), redis or fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(st, redis_client=redis, pasarela=PasarelaFalsa(), proveedor=crear_proveedor(st, transport), pedidos_client=pedidos)
    return app, pedidos, redis


@pytest_asyncio.fixture
async def wompi(tmp_path):
    app, pedidos, redis = await _montar(tmp_path, "wompi")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield {"c": c, "pedidos": pedidos, "redis": redis, "app": app}


@pytest_asyncio.fixture
async def sim(tmp_path):
    app, pedidos, redis = await _montar(tmp_path, "simulador")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield {"c": c, "pedidos": pedidos, "redis": redis}


def evento_wompi(ref, status, cents, tx="tx-1", secret=EVENTOS):
    ts = 1_700_000_000
    checksum = hashlib.sha256(f"{tx}{status}{cents}{ts}{secret}".encode()).hexdigest()
    return {"event": "transaction.updated", "environment": "test", "timestamp": ts, "sent_at": "2026-12-02T00:00:00Z",
            "data": {"transaction": {"id": tx, "status": status, "amount_in_cents": cents, "reference": ref, "currency": "COP"}},
            "signature": {"properties": ["transaction.id", "transaction.status", "transaction.amount_in_cents"], "checksum": checksum}}


async def _sesion(w, **kw):
    oid = w["pedidos"].nueva(**kw)
    r = await w["c"].post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))
    assert r.status_code == 201, r.text
    return oid, r.json()


async def _eventos(redis):
    return [(i, f) for i, f in await redis.xrange("stream:pagos")]


# ---------------------------------------------------------------- checkout-session (Wompi)
async def test_checkout_session_firma_de_integridad_sha256(wompi):
    oid, s = await _sesion(wompi)
    assert s["amount_in_cents"] == 14_970_000 and s["monto_cop"] == "149700.00" and s["proveedor"] == "wompi"
    ref = s["referencia"]
    assert ref.startswith("TC-") and len(ref) <= 64
    esperado = hashlib.sha256(f"{ref}14970000COP{INTEGRIDAD}".encode()).hexdigest()
    p = s["parametros"]
    assert p["signature:integrity"] == esperado and p["public-key"] == "pub_test_123" and p["currency"] == "COP"
    assert s["modo"] == "redireccion" and esperado in s["checkout_url"] and "pub_test_123" in s["checkout_url"]
    assert INTEGRIDAD not in json.dumps(s)  # el secreto nunca sale del servidor


async def test_checkout_session_es_idempotente_por_pedido(wompi):
    oid, s1 = await _sesion(wompi)
    r2 = await wompi["c"].post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))
    assert r2.status_code == 200 and r2.json()["referencia"] == s1["referencia"] and r2.json()["sesion_id"] == s1["sesion_id"]


async def test_checkout_session_rbac_y_estado(wompi):
    c, ped = wompi["c"], wompi["pedidos"]
    oid = ped.nueva(usuario="cliente-1")
    assert (await c.post("/pagos/checkout-session", json={"pedido_id": oid})).status_code == 401
    assert (await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("o", ("operador",)))).status_code == 403
    assert (await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("otro", ("cliente",)))).status_code == 404  # pedido ajeno
    assert (await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("a", ("admin",)))).status_code == 201
    pagada = ped.nueva(estado="PAGADA")
    r = await c.post("/pagos/checkout-session", json={"pedido_id": pagada}, headers=auth("cliente-1"))
    assert r.status_code == 409 and r.json()["codigo"] == "ORDEN_NO_PAGABLE"
    assert (await c.post("/pagos/checkout-session", json={"pedido_id": str(uuid.uuid4())}, headers=auth("cliente-1"))).status_code == 404
    assert (await c.post("/pagos/checkout-session", json={"pedido_id": oid, "monto": 1}, headers=auth("cliente-1"))).status_code == 422  # el monto no se acepta del cliente


# ---------------------------------------------------------------- webhook Wompi
async def test_webhook_aprobado_actualiza_y_publica_una_sola_vez(wompi):
    oid, s = await _sesion(wompi)
    ev = evento_wompi(s["referencia"], "APPROVED", 14_970_000)
    r1 = await wompi["c"].post("/webhooks/pagos", json=ev)  # público: sin Authorization
    assert r1.status_code == 200 and r1.json()["resultado"] == "aprobado"
    r2 = await wompi["c"].post("/webhooks/pagos", json=ev)  # la pasarela reintenta
    assert r2.status_code == 200 and r2.json()["resultado"] == "duplicado"
    eventos = await _eventos(wompi["redis"])
    assert len(eventos) == 1
    campos = eventos[0][1]
    assert campos["event_type"] == "pago.aprobado" and campos["aggregate_id"] == oid
    payload = json.loads(campos["payload"])
    assert payload["orden_id"] == oid and payload["monto_cop"] == "149700.00" and payload["proveedor"] == "wompi"
    pagos = (await wompi["c"].get("/payments", params={"orden_id": oid}, headers=auth("cliente-1"))).json()
    assert len(pagos) == 1 and pagos[0]["estado"] == "APROBADO" and pagos[0]["referencia_externa"] == "tx-1"
    assert (await wompi["c"].get(f"/pagos/checkout-session/{s['sesion_id']}", headers=auth("cliente-1"))).json()["estado"] == "APROBADA"


async def test_webhook_firma_invalida_401_y_no_cambia_nada(wompi):
    oid, s = await _sesion(wompi)
    ev = evento_wompi(s["referencia"], "APPROVED", 14_970_000, secret="otro-secreto")
    r = await wompi["c"].post("/webhooks/pagos", json=ev)
    assert r.status_code == 401 and r.json()["codigo"] == "FIRMA_WEBHOOK_INVALIDA"
    assert await _eventos(wompi["redis"]) == []
    manipulado = evento_wompi(s["referencia"], "DECLINED", 14_970_000)
    manipulado["data"]["transaction"]["status"] = "APPROVED"  # cambia el estado sin recalcular el checksum
    assert (await wompi["c"].post("/webhooks/pagos", json=manipulado)).status_code == 401
    assert (await wompi["c"].get(f"/pagos/checkout-session/{s['sesion_id']}", headers=auth("cliente-1"))).json()["estado"] == "CREADA"


async def test_webhook_cuerpo_invalido_y_monto_distinto_400(wompi):
    _, s = await _sesion(wompi)
    assert (await wompi["c"].post("/webhooks/pagos", content=b"no-json")).status_code == 400
    r = await wompi["c"].post("/webhooks/pagos", json=evento_wompi(s["referencia"], "APPROVED", 100))
    assert r.status_code == 400 and r.json()["codigo"] == "WEBHOOK_INVALIDO"
    assert await _eventos(wompi["redis"]) == []


async def test_webhook_referencia_desconocida_200_sin_efectos(wompi):
    r = await wompi["c"].post("/webhooks/pagos", json=evento_wompi("TC-NO-EXISTE-1", "APPROVED", 100))
    assert r.status_code == 200 and r.json()["resultado"] == "referencia_desconocida"
    assert await _eventos(wompi["redis"]) == []


async def test_webhook_rechazado_publica_y_permite_reintentar_con_nueva_referencia(wompi):
    oid, s1 = await _sesion(wompi)
    r = await wompi["c"].post("/webhooks/pagos", json=evento_wompi(s1["referencia"], "DECLINED", 14_970_000, tx="tx-9"))
    assert r.json()["resultado"] == "rechazado"
    assert (await _eventos(wompi["redis"]))[0][1]["event_type"] == "pago.rechazado"
    r2 = await wompi["c"].post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))
    assert r2.status_code == 201 and r2.json()["referencia"] != s1["referencia"] and r2.json()["referencia"].endswith("-2")
    ok = await wompi["c"].post("/webhooks/pagos", json=evento_wompi(r2.json()["referencia"], "APPROVED", 14_970_000, tx="tx-10"))
    assert ok.json()["resultado"] == "aprobado"
    r3 = await wompi["c"].post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))
    assert r3.status_code == 409 and r3.json()["codigo"] == "ORDEN_YA_PAGADA"


async def test_webhook_pendiente_no_cambia_estado(wompi):
    _, s = await _sesion(wompi)
    r = await wompi["c"].post("/webhooks/pagos", json=evento_wompi(s["referencia"], "PENDING", 14_970_000))
    assert r.json()["resultado"] == "pendiente" and await _eventos(wompi["redis"]) == []


async def test_redis_caido_en_webhook_se_completa_en_el_reintento(tmp_path):
    app, pedidos, _ = await _montar(tmp_path, "wompi", redis=RedisCaido())
    async with app.router.lifespan_context(app):
        transporte = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transporte, base_url="http://t") as c:
            oid = pedidos.nueva()
            s = (await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))).json()
            ev = evento_wompi(s["referencia"], "APPROVED", 14_970_000)
            assert (await c.post("/webhooks/pagos", json=ev)).status_code == 500  # la pasarela reintentará
            buena = fakeredis.aioredis.FakeRedis(decode_responses=True)
            app.state.checkout._redis = buena
            r = await c.post("/webhooks/pagos", json=ev)
            assert r.status_code == 200 and r.json()["resultado"] == "duplicado"  # el estado ya estaba aplicado...
            assert len(await buena.xrange("stream:pagos")) == 1  # ...y el evento pendiente se publicó ahora
            assert (await c.get("/payments", params={"orden_id": oid}, headers=auth("cliente-1"))).json()[0]["estado"] == "APROBADO"


# ---------------------------------------------------------------- simulador
async def test_simulador_boton_de_prueba_aprueba_por_el_mismo_camino(sim):
    c = sim["c"]
    oid = sim["pedidos"].nueva()
    s = (await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))).json()
    assert s["modo"] == "simulador" and s["checkout_url"] is None
    assert (await c.post(f"/pagos/checkout-session/{s['sesion_id']}/simular", json={"resultado": "aprobar"}, headers=auth("otro"))).status_code == 404
    r = await c.post(f"/pagos/checkout-session/{s['sesion_id']}/simular", json={"resultado": "aprobar"}, headers=auth("cliente-1"))
    assert r.status_code == 200 and r.json()["resultado"] == "aprobado"
    again = await c.post(f"/pagos/checkout-session/{s['sesion_id']}/simular", json={"resultado": "aprobar"}, headers=auth("cliente-1"))
    assert again.json()["resultado"] == "duplicado"
    assert len(await _eventos(sim["redis"])) == 1
    assert (await c.post("/webhooks/pagos", json={})).status_code == 400  # el simulador no recibe webhooks


async def test_simulador_rechazo(sim):
    oid = sim["pedidos"].nueva()
    s = (await sim["c"].post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))).json()
    r = await sim["c"].post(f"/pagos/checkout-session/{s['sesion_id']}/simular", json={"resultado": "rechazar"}, headers=auth("cliente-1"))
    assert r.json()["resultado"] == "rechazado"
    assert (await _eventos(sim["redis"]))[0][1]["event_type"] == "pago.rechazado"


async def test_simular_no_existe_con_pasarela_real(wompi):
    oid, s = await _sesion(wompi)
    r = await wompi["c"].post(f"/pagos/checkout-session/{s['sesion_id']}/simular", json={"resultado": "aprobar"}, headers=auth("cliente-1"))
    assert r.status_code == 409 and r.json()["codigo"] == "SIMULACION_NO_PERMITIDA"


async def test_cors_permite_la_tienda(sim):
    r = await sim["c"].options("/pagos/checkout-session", headers={"Origin": "http://localhost:8080", "Access-Control-Request-Method": "POST"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:8080"


# ---------------------------------------------------------------- Mercado Pago (API simulada con MockTransport)
def _firma_mp(data_id, request_id, ts, secret=MP_SECRET):
    manifiesto = f"id:{data_id};request-id:{request_id};ts:{ts};"
    return hmac.new(secret.encode(), manifiesto.encode(), hashlib.sha256).hexdigest()


async def test_mercadopago_preferencia_y_webhook(tmp_path):
    estado = {"status": "approved", "caido": False}
    ref_holder: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer TEST-token"
        if estado["caido"]:
            return httpx.Response(503)
        if req.method == "POST" and req.url.path == "/checkout/preferences":
            cuerpo = json.loads(req.content)
            ref_holder["ref"] = cuerpo["external_reference"]
            assert cuerpo["items"][0]["currency_id"] == "COP" and cuerpo["items"][0]["unit_price"] == 149700.0
            return httpx.Response(201, json={"id": "pref-1", "init_point": "https://www.mercadopago.com.co/checkout/v1/redirect?pref_id=pref-1"})
        if req.method == "GET" and req.url.path == "/v1/payments/12345":
            return httpx.Response(200, json={"id": 12345, "status": estado["status"], "status_detail": "x",
                                             "external_reference": ref_holder["ref"], "transaction_amount": 149700})
        return httpx.Response(404, json={})

    app, pedidos, redis = await _montar(tmp_path, "mercadopago", transport=httpx.MockTransport(handler))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            oid = pedidos.nueva()
            s = (await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))).json()
            assert s["modo"] == "redireccion" and "pref_id=pref-1" in s["checkout_url"]
            again = await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))
            assert again.status_code == 200 and again.json()["checkout_url"] == s["checkout_url"]  # no crea otra preferencia
            ts = str(int(time.time()))
            cab = {"x-request-id": "req-1", "x-signature": f"ts={ts},v1={_firma_mp('12345', 'req-1', ts)}"}
            mala = {"x-request-id": "req-1", "x-signature": f"ts={ts},v1={'0' * 64}"}
            q = {"data.id": "12345", "type": "payment"}
            assert (await c.post("/webhooks/pagos", params=q, headers=mala, json={})).status_code == 401
            r = await c.post("/webhooks/pagos", params=q, headers=cab, json={"type": "payment", "data": {"id": "12345"}})
            assert r.status_code == 200 and r.json()["resultado"] == "aprobado"
            assert len(await redis.xrange("stream:pagos")) == 1
            otro = await c.post("/webhooks/pagos", params={"data.id": "12345", "type": "merchant_order"}, headers=cab, json={})
            assert otro.json()["resultado"] == "ignorado"


async def test_mercadopago_caido_responde_degradado_503(tmp_path):
    def handler(req):
        return httpx.Response(503)

    app, pedidos, _ = await _montar(tmp_path, "mercadopago", transport=httpx.MockTransport(handler))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/pagos/checkout-session", json={"pedido_id": pedidos.nueva()}, headers=auth("cliente-1"))
            assert r.status_code == 503 and r.json()["codigo"] == "PASARELA_NO_DISPONIBLE" and "Retry-After" in r.headers


# ---------------------------------------------------------------- configuración
async def test_proveedor_sin_llaves_503_y_proveedor_invalido_falla_al_arrancar(tmp_path):
    st = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'q.db'}", db_schema="", otel_enabled=False, payment_provider="wompi")
    app = create_app(st, redis_client=fakeredis.aioredis.FakeRedis(decode_responses=True), pasarela=PasarelaFalsa(), pedidos_client=PedidosFalso())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            ped = app.state.checkout._pedidos
            oid = ped.nueva()
            r = await c.post("/pagos/checkout-session", json={"pedido_id": oid}, headers=auth("cliente-1"))
            assert r.status_code == 503 and r.json()["codigo"] == "PROVEEDOR_NO_CONFIGURADO"
    with pytest.raises(ValueError):
        crear_proveedor(Settings(payment_provider="paypal"))
