"""Lectura pública, filtros, paginación y escritura protegida por RBAC."""
from tests.conftest import auth

NUEVO = {"sku": "COS-900", "nombre": "Crema de Manos", "descripcion": "Hidratante", "categoria": "cosmeticos",
         "precio_cop": "15900.00", "stock": 12, "imagen_url": "/img/labial.svg"}


async def test_health(env):
    r = await env["client"].get("/health")
    assert r.status_code == 200
    assert r.json()["service"] == "catalogo-service"
    assert r.json()["redis"] is True and r.json()["db"] is True


async def test_lista_publica_con_seed_de_seis_productos(env):
    r = await env["client"].get("/productos")  # sin token: la vitrina es pública
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["total"] == 6 and len(cuerpo["items"]) == 6
    assert {p["categoria"] for p in cuerpo["items"]} == {"cosmeticos", "peluches"}


async def test_filtro_por_categoria(env):
    r = await env["client"].get("/productos", params={"categoria": "peluches"})
    assert r.json()["total"] == 3
    assert all(p["categoria"] == "peluches" for p in r.json()["items"])


async def test_categoria_invalida_422(env):
    assert (await env["client"].get("/productos", params={"categoria": "ropa"})).status_code == 422


async def test_busqueda_q(env):
    r = await env["client"].get("/productos", params={"q": "unicornio"})
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["sku"] == "PEL-003"


async def test_paginacion(env):
    p1 = (await env["client"].get("/productos", params={"por_pagina": 4, "pagina": 1})).json()
    p2 = (await env["client"].get("/productos", params={"por_pagina": 4, "pagina": 2})).json()
    assert p1["total"] == 6 and len(p1["items"]) == 4 and len(p2["items"]) == 2
    assert not {p["id"] for p in p1["items"]} & {p["id"] for p in p2["items"]}


async def test_obtener_producto_y_404(env):
    primero = (await env["client"].get("/productos")).json()["items"][0]
    ok = await env["client"].get(f"/productos/{primero['id']}")
    assert ok.status_code == 200 and ok.json()["sku"] == primero["sku"]
    assert (await env["client"].get("/productos/00000000-0000-0000-0000-000000000000")).status_code == 404


async def test_escritura_sin_token_401(env):
    assert (await env["client"].post("/productos", json=NUEVO)).status_code == 401


async def test_escritura_como_cliente_403(env):
    r = await env["client"].post("/productos", json=NUEVO, headers=auth("c1", ("cliente",)))
    assert r.status_code == 403


async def test_admin_crea_actualiza_y_elimina(env):
    c, h = env["client"], auth()
    creado = await c.post("/productos", json=NUEVO, headers=h)
    assert creado.status_code == 201
    pid = creado.json()["id"]
    assert (await c.post("/productos", json=NUEVO, headers=h)).status_code == 409  # sku duplicado
    mod = await c.patch(f"/productos/{pid}", json={"precio_cop": "17900.00", "stock": 5}, headers=h)
    assert mod.status_code == 200 and float(mod.json()["precio_cop"]) == 17900.0
    assert mod.json()["stock"] == 5 and mod.json()["nombre"] == "Crema de Manos"  # PATCH parcial
    assert (await c.delete(f"/productos/{pid}", headers=h)).status_code == 204
    assert (await c.get(f"/productos/{pid}")).status_code == 404


async def test_pausar_oculta_de_la_vitrina_pero_el_admin_lo_ve(env):
    c, h = env["client"], auth()
    pid = (await c.get("/productos", params={"q": "oso"})).json()["items"][0]["id"]
    assert (await c.patch(f"/productos/{pid}", json={"activo": False}, headers=h)).status_code == 200
    assert (await c.get("/productos", params={"q": "oso"})).json()["total"] == 0
    assert (await c.get("/productos", params={"q": "oso", "incluir_inactivos": "true"}, headers=h)).json()["total"] == 1
    assert (await c.get("/productos", params={"q": "oso", "incluir_inactivos": "true"})).json()["total"] == 0  # anónimo no


async def test_validacion_precio_y_stock(env):
    h = auth()
    assert (await env["client"].post("/productos", json={**NUEVO, "sku": "X-1", "precio_cop": "0"}, headers=h)).status_code == 422
    assert (await env["client"].post("/productos", json={**NUEVO, "sku": "X-2", "stock": -1}, headers=h)).status_code == 422


async def test_cors_permite_el_origen_del_frontend(env):
    r = await env["client"].options("/productos", headers={
        "Origin": "http://localhost:8080", "Access-Control-Request-Method": "GET"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://localhost:8080"
    r2 = await env["client"].options("/productos", headers={
        "Origin": "http://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in r2.headers
