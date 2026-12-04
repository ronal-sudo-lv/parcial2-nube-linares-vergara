"""Reserva/liberación atómica: sin sobreventa, idempotente y con RBAC."""
import asyncio

from sqlalchemy import select

from app.models import MovimientoInventario, Producto
from tests.conftest import auth

SERVICIO = lambda: auth("pedidos-service", ("servicio",))  # noqa: E731


async def _producto(env, sku="PEL-003"):
    items = (await env["client"].get("/productos", params={"q": sku})).json()["items"]
    return items[0]


async def test_reservar_descuenta_stock(env):
    p = await _producto(env)
    r = await env["client"].post(f"/productos/{p['id']}/reservar", json={"cantidad": 3, "referencia": "orden-1"}, headers=SERVICIO())
    assert r.status_code == 200
    assert r.json()["stock_resultante"] == p["stock"] - 3 and r.json()["idempotente"] is False
    assert (await env["client"].get(f"/productos/{p['id']}")).json()["stock"] == p["stock"] - 3


async def test_reservar_es_idempotente_por_referencia(env):
    p = await _producto(env)
    url, cuerpo = f"/productos/{p['id']}/reservar", {"cantidad": 2, "referencia": "orden-2"}
    a = await env["client"].post(url, json=cuerpo, headers=SERVICIO())
    b = await env["client"].post(url, json=cuerpo, headers=SERVICIO())
    assert a.status_code == b.status_code == 200
    assert b.json()["idempotente"] is True
    assert (await env["client"].get(f"/productos/{p['id']}")).json()["stock"] == p["stock"] - 2  # una sola vez
    otra = await env["client"].post(url, json={"cantidad": 5, "referencia": "orden-2"}, headers=SERVICIO())
    assert otra.status_code == 409 and otra.json()["detail"]["codigo"] == "REFERENCIA_REUTILIZADA"


async def test_stock_insuficiente_409_y_no_cambia_nada(env):
    p = await _producto(env)  # stock 10
    r = await env["client"].post(f"/productos/{p['id']}/reservar", json={"cantidad": 11, "referencia": "orden-3"}, headers=SERVICIO())
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d["codigo"] == "STOCK_INSUFICIENTE" and d["disponible"] == 10 and d["solicitado"] == 11
    assert (await env["client"].get(f"/productos/{p['id']}")).json()["stock"] == 10


async def test_liberar_devuelve_stock_y_es_idempotente(env):
    p = await _producto(env)
    base = f"/productos/{p['id']}"
    await env["client"].post(f"{base}/reservar", json={"cantidad": 4, "referencia": "orden-4"}, headers=SERVICIO())
    a = await env["client"].post(f"{base}/liberar", json={"cantidad": 4, "referencia": "orden-4"}, headers=SERVICIO())
    b = await env["client"].post(f"{base}/liberar", json={"cantidad": 4, "referencia": "orden-4"}, headers=SERVICIO())
    assert a.status_code == 200 and a.json()["idempotente"] is False
    assert b.status_code == 200 and b.json()["idempotente"] is True
    assert (await env["client"].get(base)).json()["stock"] == p["stock"]  # sin doble devolución


async def test_liberar_sin_reserva_404_y_cantidad_distinta_409(env):
    p = await _producto(env)
    base = f"/productos/{p['id']}"
    sin = await env["client"].post(f"{base}/liberar", json={"cantidad": 1, "referencia": "nunca"}, headers=SERVICIO())
    assert sin.status_code == 404 and sin.json()["detail"]["codigo"] == "RESERVA_NO_ENCONTRADA"
    await env["client"].post(f"{base}/reservar", json={"cantidad": 2, "referencia": "orden-5"}, headers=SERVICIO())
    mal = await env["client"].post(f"{base}/liberar", json={"cantidad": 1, "referencia": "orden-5"}, headers=SERVICIO())
    assert mal.status_code == 409 and mal.json()["detail"]["codigo"] == "CANTIDAD_NO_COINCIDE"


async def test_producto_pausado_no_se_reserva(env):
    p = await _producto(env)
    await env["client"].patch(f"/productos/{p['id']}", json={"activo": False}, headers=auth())
    r = await env["client"].post(f"/productos/{p['id']}/reservar", json={"cantidad": 1, "referencia": "orden-6"}, headers=SERVICIO())
    assert r.status_code == 409 and r.json()["detail"]["codigo"] == "PRODUCTO_NO_DISPONIBLE"


async def test_rbac_reservar(env):
    p = await _producto(env)
    url, cuerpo = f"/productos/{p['id']}/reservar", {"cantidad": 1, "referencia": "orden-7"}
    assert (await env["client"].post(url, json=cuerpo)).status_code == 401
    assert (await env["client"].post(url, json=cuerpo, headers=auth("c", ("cliente",)))).status_code == 403
    assert (await env["client"].post(url, json=cuerpo, headers=auth("o", ("operador",)))).status_code == 403
    assert (await env["client"].post(url, json=cuerpo, headers=auth())).status_code == 200  # admin


async def test_sin_sobreventa_con_peticiones_concurrentes(env):
    """30 compradores simultáneos de 1 unidad sobre stock 10: exactamente 10 ganan, nunca stock < 0."""
    p = await _producto(env)  # PEL-003 tiene stock 10
    url = f"/productos/{p['id']}/reservar"

    async def comprar(i: int):
        return await env["client"].post(url, json={"cantidad": 1, "referencia": f"carrera-{i}"}, headers=SERVICIO())

    respuestas = await asyncio.gather(*(comprar(i) for i in range(30)))
    ok = [r for r in respuestas if r.status_code == 200]
    sin_stock = [r for r in respuestas if r.status_code == 409]
    assert len(ok) == 10 and len(sin_stock) == 20
    async with env["factory"]() as s:
        assert (await s.execute(select(Producto.stock).where(Producto.sku == "PEL-003"))).scalar_one() == 0
        reservas = (await s.execute(select(MovimientoInventario).where(MovimientoInventario.tipo == "RESERVA"))).scalars().all()
        assert len(reservas) == 10
    assert await env["redis"].keys("lock:catalogo:*") == []  # no quedan locks colgados


async def test_misma_referencia_en_paralelo_descuenta_una_sola_vez(env):
    p = await _producto(env)
    url, cuerpo = f"/productos/{p['id']}/reservar", {"cantidad": 2, "referencia": "orden-doble"}
    rs = await asyncio.gather(*(env["client"].post(url, json=cuerpo, headers=SERVICIO()) for _ in range(8)))
    assert all(r.status_code == 200 for r in rs)
    assert sum(1 for r in rs if r.json()["idempotente"] is False) == 1
    assert (await env["client"].get(f"/productos/{p['id']}")).json()["stock"] == p["stock"] - 2


async def test_redis_caido_degrada_y_sigue_vendiendo(env_sin_redis):
    c = env_sin_redis["client"]
    p = (await c.get("/productos", params={"q": "PEL-003"})).json()["items"][0]
    r = await c.post(f"/productos/{p['id']}/reservar", json={"cantidad": 1, "referencia": "sin-redis"}, headers=SERVICIO())
    assert r.status_code == 200 and r.json()["stock_resultante"] == p["stock"] - 1
