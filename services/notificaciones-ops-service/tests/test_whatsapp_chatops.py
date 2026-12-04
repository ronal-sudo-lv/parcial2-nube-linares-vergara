"""Webhook de Meta, ChatOps de administrador (propuesta -> CONFIRMAR) y consultas de clientes."""
import hashlib
import hmac
import json
import uuid

import httpx
import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeRedis
from httpx import ASGITransport, AsyncClient

from app.catalogo_client import CatalogoOps, PedidosLectura
from app.config import Settings
from app.main import create_app
from app.pagos_consumer import procesar_lote_pagos
from tests.conftest import TEST_JWT_SECRET, make_token

ADMIN, CLIENTE = "573001112233", "573009998877"
VERIFY, APP_SECRET = "mi-token-de-verificacion", "app-secret-de-meta"


class CatalogoFalso:
    def __init__(self):
        self.productos = {
            "p-1": {"id": "p-1", "sku": "COS-001", "nombre": "Labial Mate Rosa Nude", "precio_cop": "34900.00", "stock": 40, "activo": True, "categoria": "cosmeticos"},
            "p-2": {"id": "p-2", "sku": "PEL-001", "nombre": "Oso de Peluche Clásico", "precio_cop": "79900.00", "stock": 30, "activo": True, "categoria": "peluches"},
            "p-3": {"id": "p-3", "sku": "PEL-002", "nombre": "Oso Polar", "precio_cop": "59900.00", "stock": 5, "activo": True, "categoria": "peluches"},
        }
        self.llamadas: list[tuple[str, str, dict | None]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        import jwt
        claims = jwt.decode(req.headers["authorization"].split()[1], TEST_JWT_SECRET, algorithms=["HS256"], audience="techcore-services", issuer="techcore-auth")
        assert "admin" in claims["roles"]  # JWT interno de servicio con rol admin
        cuerpo = json.loads(req.content) if req.content else None
        self.llamadas.append((req.method, req.url.path, cuerpo))
        if req.method == "GET" and req.url.path == "/productos":
            q = (req.url.params.get("q") or "").lower()
            items = [p for p in self.productos.values() if q in p["nombre"].lower() or q in p["sku"].lower()]
            return httpx.Response(200, json={"items": items, "total": len(items)})
        if req.method == "GET":
            return httpx.Response(200, json=self.productos[req.url.path.split("/")[-1]])
        if req.method == "POST" and req.url.path == "/productos":
            nuevo = {"id": f"p-{len(self.productos) + 1}", "activo": True, **cuerpo}
            self.productos[nuevo["id"]] = nuevo
            return httpx.Response(201, json=nuevo)
        if req.method == "PATCH":
            p = self.productos[req.url.path.split("/")[-1]]
            p.update(cuerpo)
            return httpx.Response(200, json=p)
        return httpx.Response(404, json={"detail": "x"})


class PedidosFalso:
    def __init__(self, orden_id):
        self.orden_id = orden_id

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == f"/orders/{self.orden_id}":
            return httpx.Response(200, json={"id": self.orden_id, "estado": "PAGADA", "total_cop": "149700.00"})
        return httpx.Response(404, json={"detail": "Orden no encontrada"})


def _settings(tmp_path, **kw):
    return Settings(redis_url="redis://localhost:6379/0", consumer_enabled=False, trello_enabled=False, jwt_secret=TEST_JWT_SECRET,
                    jwt_issuer="techcore-auth", jwt_audience="techcore-services", whatsapp_verify_token=VERIFY, whatsapp_admin_phone=ADMIN,
                    catalogo_url="http://catalogo-service:8000", pedidos_url="http://pedidos-service:8000", tienda_url="http://localhost:8080",
                    media_dir=str(tmp_path), otel_enabled=False, **kw)


@pytest_asyncio.fixture
async def env(tmp_path):
    redis = FakeRedis(decode_responses=True)
    st = _settings(tmp_path)
    cat, orden = CatalogoFalso(), str(uuid.uuid4())
    app = create_app(custom_settings=st, custom_redis=redis, enable_background_worker=False,
                     custom_catalogo=CatalogoOps(st, httpx.MockTransport(cat.handler)),
                     custom_pedidos=PedidosLectura(st, httpx.MockTransport(PedidosFalso(orden).handler)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield {"c": c, "redis": redis, "cat": cat, "orden": orden, "app": app, "wa": app.state.whatsapp, "st": st}
    await redis.aclose()


def meta(de, texto=None, msg_id=None, tipo="text", **extra):
    msg = {"from": de, "id": msg_id or f"wamid.{uuid.uuid4().hex}", "type": tipo, **extra}
    if tipo == "text":
        msg["text"] = {"body": texto}
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {"messages": [msg]}}]}]}


async def enviar(env, de, texto, **kw):
    return await env["c"].post("/webhooks/whatsapp", json=meta(de, texto, **kw))


def ultimo(env):
    return env["wa"].salida[-1]


def texto_de(m):
    return m["text"]["body"] if m["type"] == "text" else m["interactive"]["body"]["text"]


def codigo_de(env):
    import re
    return re.search(r"CONFIRMAR ([A-Z0-9]{6})", texto_de(ultimo(env))).group(1)


# ---------------------------------------------------------------- verificación GET
async def test_verificacion_devuelve_challenge(env):
    r = await env["c"].get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1158201444"})
    assert r.status_code == 200 and r.text == "1158201444"


async def test_verificacion_rechaza_token_o_modo_incorrecto(env):
    c = env["c"]
    assert (await c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "malo", "hub.challenge": "1"})).status_code == 403
    assert (await c.get("/webhooks/whatsapp", params={"hub.mode": "unsubscribe", "hub.verify_token": VERIFY, "hub.challenge": "1"})).status_code == 403
    assert (await c.get("/webhooks/whatsapp")).status_code == 403


async def test_verificacion_sin_token_configurado_siempre_403(tmp_path):
    app = create_app(custom_settings=Settings(whatsapp_verify_token="", otel_enabled=False, consumer_enabled=False), custom_redis=FakeRedis(decode_responses=True), enable_background_worker=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"})).status_code == 403


# ---------------------------------------------------------------- admin: propuesta y confirmación
async def test_admin_precio_exige_confirmacion_y_luego_actualiza(env):
    await enviar(env, ADMIN, "precio COS-001 39.900")
    assert env["cat"].productos["p-1"]["precio_cop"] == "34900.00"  # nada cambia solo con proponer
    assert ultimo(env)["type"] == "interactive" and "34.900 → $39.900" in texto_de(ultimo(env))
    botones = ultimo(env)["interactive"]["action"]["buttons"]
    assert [b["reply"]["title"] for b in botones] == ["Confirmar", "Cancelar"]
    codigo = codigo_de(env)
    ttl = await env["redis"].ttl(f"chatops:propuesta:{codigo}")
    assert 0 < ttl <= 600  # TTL de 10 minutos
    await enviar(env, ADMIN, f"CONFIRMAR {codigo}")
    assert env["cat"].productos["p-1"]["precio_cop"] == "39900.00"
    assert "Tienda actualizada" in texto_de(ultimo(env)) and "http://localhost:8080" in texto_de(ultimo(env))
    assert ultimo(env)["to"] == ADMIN


async def test_codigo_es_de_un_solo_uso(env):
    await enviar(env, ADMIN, "precio COS-001 40000")
    codigo = codigo_de(env)
    await enviar(env, ADMIN, f"confirmar {codigo}")
    n = len([x for x in env["cat"].llamadas if x[0] == "PATCH"])
    await enviar(env, ADMIN, f"confirmar {codigo}")
    assert len([x for x in env["cat"].llamadas if x[0] == "PATCH"]) == n  # no se aplica dos veces
    assert "no existe" in texto_de(ultimo(env))


async def test_boton_interactivo_confirma(env):
    await enviar(env, ADMIN, "stock COS-001 25")
    codigo = codigo_de(env)
    payload = meta(ADMIN, tipo="interactive", interactive={"type": "button_reply", "button_reply": {"id": f"confirmar:{codigo}", "title": "Confirmar"}})
    assert (await env["c"].post("/webhooks/whatsapp", json=payload)).status_code == 200
    assert env["cat"].productos["p-1"]["stock"] == 25


async def test_cancelar_descarta_la_propuesta(env):
    await enviar(env, ADMIN, "pausar COS-001")
    codigo = codigo_de(env)
    await enviar(env, ADMIN, f"cancelar {codigo}")
    assert env["cat"].productos["p-1"]["activo"] is True
    assert await env["redis"].get(f"chatops:propuesta:{codigo}") is None
    await enviar(env, ADMIN, f"confirmar {codigo}")
    assert env["cat"].productos["p-1"]["activo"] is True


async def test_propuesta_vencida_no_se_ejecuta(env):
    await enviar(env, ADMIN, "precio COS-001 1000")
    codigo = codigo_de(env)
    await env["redis"].delete(f"chatops:propuesta:{codigo}")  # equivale a que pasaron 10 minutos
    await enviar(env, ADMIN, f"confirmar {codigo}")
    assert env["cat"].productos["p-1"]["precio_cop"] == "34900.00"


async def test_stock_relativo_se_calcula_al_confirmar_con_el_valor_actual(env):
    await enviar(env, ADMIN, "stock COS-001 -5")
    codigo = codigo_de(env)
    env["cat"].productos["p-1"]["stock"] = 10  # mientras tanto se vendieron unidades
    await enviar(env, ADMIN, f"confirmar {codigo}")
    assert env["cat"].productos["p-1"]["stock"] == 5


async def test_stock_negativo_se_rechaza(env):
    await enviar(env, ADMIN, "stock PEL-002 -10")
    assert "negativo" in texto_de(ultimo(env)) and await env["redis"].keys("chatops:propuesta:*") == []


async def test_pausar_y_activar(env):
    await enviar(env, ADMIN, "pausar PEL-001")
    await enviar(env, ADMIN, f"confirmar {codigo_de(env)}")
    assert env["cat"].productos["p-2"]["activo"] is False
    await enviar(env, ADMIN, "activar PEL-001")
    await enviar(env, ADMIN, f"confirmar {codigo_de(env)}")
    assert env["cat"].productos["p-2"]["activo"] is True


async def test_nombre_ambiguo_pide_sku(env):
    await enviar(env, ADMIN, "precio oso 50000")  # Oso Clásico y Oso Polar
    assert "varios productos" in texto_de(ultimo(env)) and "PEL-001" in texto_de(ultimo(env)) and "PEL-002" in texto_de(ultimo(env))
    assert await env["redis"].keys("chatops:propuesta:*") == []


async def test_crear_producto_con_texto(env):
    await enviar(env, ADMIN, "crear peluches | Pingüino 30 cm | 54.900 | 12 | Suave y abrazable")
    assert "Pingüino 30 cm" in texto_de(ultimo(env)) and "$54.900" in texto_de(ultimo(env))
    await enviar(env, ADMIN, f"CONFIRMAR {codigo_de(env)}")
    creado = env["cat"].llamadas[-1]
    assert creado[0] == "POST" and creado[2]["categoria"] == "peluches" and creado[2]["precio_cop"] == "54900.00" and creado[2]["stock"] == 12
    assert creado[2]["sku"].startswith("PEL-") and "imagen_url" not in creado[2]
    assert any(p["nombre"] == "Pingüino 30 cm" for p in env["cat"].productos.values())


async def test_crear_producto_con_foto_la_guarda_en_el_volumen_compartido(env, tmp_path):
    foto = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    llamadas = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/messages"):  # envíos de respuestas (el modo real está activo en esta prueba)
            return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
        llamadas.append(str(req.url))
        if req.url.path.endswith("/MEDIA-1"):
            return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1", "mime_type": "image/jpeg"})
        return httpx.Response(200, content=foto)

    wa = env["wa"]
    wa._s.whatsapp_access_token, wa._s.whatsapp_phone_number_id = "EAAG-token", "10987"
    wa._client = httpx.AsyncClient(base_url="https://graph.facebook.com/v21.0", transport=httpx.MockTransport(handler))
    payload = meta(ADMIN, tipo="image", image={"id": "MEDIA-1", "mime_type": "image/jpeg", "caption": "crear cosmeticos | Gloss Cereza | 22000 | 8"})
    await env["c"].post("/webhooks/whatsapp", json=payload)
    assert "con la foto adjunta" in texto_de([m for m in wa.salida if m["type"] == "interactive"][-1])
    await enviar(env, ADMIN, f"confirmar {codigo_de(env)}")
    creado = [x for x in env["cat"].llamadas if x[0] == "POST"][-1][2]
    assert creado["imagen_url"].startswith("/img/uploads/") and creado["imagen_url"].endswith(".jpg")
    assert (tmp_path / creado["imagen_url"].rsplit("/", 1)[1]).read_bytes() == foto
    assert len(llamadas) == 2  # metadatos + binario


async def test_crear_con_formato_invalido_no_propone(env):
    for texto in ("crear ropa | Camisa | 1000 | 3", "crear peluches | Solo nombre", "crear peluches | Algo | gratis | 3"):
        await enviar(env, ADMIN, texto)
        assert await env["redis"].keys("chatops:propuesta:*") == []


async def test_lista_y_ayuda(env):
    await enviar(env, ADMIN, "lista")
    assert "COS-001" in texto_de(ultimo(env)) and "PEL-002" in texto_de(ultimo(env))
    await enviar(env, ADMIN, "qué puedo hacer")
    assert "Administración de la tienda" in texto_de(ultimo(env))


async def test_un_cliente_no_puede_usar_comandos_de_admin(env):
    await enviar(env, CLIENTE, "precio COS-001 1")
    await enviar(env, CLIENTE, "CONFIRMAR ABC234")
    assert all(x[0] == "GET" for x in env["cat"].llamadas)
    assert env["cat"].productos["p-1"]["precio_cop"] == "34900.00"
    assert "Administración" not in texto_de(ultimo(env))


async def test_sin_admin_configurado_nadie_es_admin(tmp_path):
    st = _settings(tmp_path)
    st.whatsapp_admin_phone = ""
    cat = CatalogoFalso()
    app = create_app(custom_settings=st, custom_redis=FakeRedis(decode_responses=True), enable_background_worker=False, custom_catalogo=CatalogoOps(st, httpx.MockTransport(cat.handler)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await c.post("/webhooks/whatsapp", json=meta(ADMIN, "precio COS-001 1"))
    assert cat.llamadas == []


# ---------------------------------------------------------------- clientes
async def test_cliente_consulta_estado_por_id(env):
    await enviar(env, CLIENTE, f"Hola, mi pedido es {env['orden']}")
    t = texto_de(ultimo(env))
    assert ultimo(env)["to"] == CLIENTE and "pago confirmado" in t and "$149.700" in t and env["orden"][:8] in t


async def test_cliente_pedido_inexistente_y_id_incompleto(env):
    await enviar(env, CLIENTE, str(uuid.uuid4()))
    assert "No encontré" in texto_de(ultimo(env))
    await enviar(env, CLIENTE, "mi pedido #abcd1234")
    assert "ID completo" in texto_de(ultimo(env))


async def test_cliente_recibe_enlaces_de_la_tienda(env):
    await enviar(env, CLIENTE, "hola, quiero ver la tienda")
    t = texto_de(ultimo(env))
    assert "http://localhost:8080/?categoria=peluches" in t and "http://localhost:8080/?categoria=cosmeticos" in t


# ---------------------------------------------------------------- robustez del webhook
async def test_reintento_de_meta_no_se_procesa_dos_veces(env):
    payload = meta(ADMIN, "precio COS-001 45000", msg_id="wamid.FIJO")
    r1, r2 = await env["c"].post("/webhooks/whatsapp", json=payload), await env["c"].post("/webhooks/whatsapp", json=payload)
    assert r1.json()["procesados"] == 1 and r2.json()["procesados"] == 0
    assert len(await env["redis"].keys("chatops:propuesta:*")) == 1


async def test_statuses_y_basura_responden_200(env):
    estado = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x", "status": "delivered"}]}}]}]}
    assert (await env["c"].post("/webhooks/whatsapp", json=estado)).json()["procesados"] == 0
    assert (await env["c"].post("/webhooks/whatsapp", content=b"no-json")).status_code == 200
    assert (await env["c"].post("/webhooks/whatsapp", json=[1, 2])).status_code == 200


async def test_catalogo_caido_responde_error_amable_sin_romper_el_webhook(tmp_path):
    st = _settings(tmp_path)

    def caido(req):
        raise httpx.ConnectError("down")

    app = create_app(custom_settings=st, custom_redis=FakeRedis(decode_responses=True), enable_background_worker=False, custom_catalogo=CatalogoOps(st, httpx.MockTransport(caido)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/webhooks/whatsapp", json=meta(ADMIN, "lista"))
    assert r.status_code == 200 and "No pude completar" in texto_de(app.state.whatsapp.salida[-1])


async def test_firma_x_hub_signature_256_cuando_hay_app_secret(tmp_path):
    st = _settings(tmp_path, whatsapp_app_secret=APP_SECRET)
    app = create_app(custom_settings=st, custom_redis=FakeRedis(decode_responses=True), enable_background_worker=False)
    cuerpo = json.dumps(meta(CLIENTE, "hola")).encode()
    firma = "sha256=" + hmac.new(APP_SECRET.encode(), cuerpo, hashlib.sha256).hexdigest()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.post("/webhooks/whatsapp", content=cuerpo)).status_code == 401
        assert (await c.post("/webhooks/whatsapp", content=cuerpo, headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})).status_code == 401
        ok = await c.post("/webhooks/whatsapp", content=cuerpo, headers={"X-Hub-Signature-256": firma})
        assert ok.status_code == 200 and ok.json()["procesados"] == 1


async def test_cors_permite_la_tienda(env):
    r = await env["c"].options("/notifications", headers={"Origin": "http://localhost:8080", "Access-Control-Request-Method": "GET"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:8080"


# ---------------------------------------------------------------- eventos de pago
async def test_consumidor_de_pagos_notifica_y_avisa_al_admin(env):
    redis, st, wa = env["redis"], env["st"], env["wa"]
    historial = env["app"].state.historial
    orden = str(uuid.uuid4())
    await redis.xadd(st.pagos_stream, {"event_id": "e1", "event_type": "pago.aprobado", "aggregate_id": orden, "trace_id": "t" * 32,
                                       "payload": json.dumps({"orden_id": orden, "monto_cop": "149700.00", "usuario_id": "guest-1"})})
    await redis.xadd(st.pagos_stream, {"event_id": "e2", "event_type": "pago.rechazado", "aggregate_id": orden, "trace_id": "t" * 32,
                                       "payload": json.dumps({"orden_id": orden, "monto_cop": "149700.00"})})
    assert await procesar_lote_pagos(redis, st, historial, wa) == 2
    tipos = [n["event_type"] for n in historial]
    assert tipos == ["pago.aprobado", "pago.rechazado"]
    assert "pago aprobado" in historial[0]["mensaje"] and "no fue aprobado" in historial[1]["mensaje"]
    avisos = [m for m in wa.salida if m["to"] == ADMIN]
    assert len(avisos) == 1 and "149700.00" in avisos[0]["text"]["body"]  # solo el aprobado avisa al admin
    assert (await redis.xpending(st.pagos_stream, st.pagos_consumer_group))["pending"] == 0
    assert await procesar_lote_pagos(redis, st, historial, wa) == 0  # sin reprocesar
