"""El seed solo inserta cuando la tabla está vacía y es idempotente."""
from sqlalchemy import func, select

from app.models import Producto
from app.seed import sembrar_si_vacio
from tests.conftest import auth


async def test_seed_inserta_seis_y_no_repite(env_vacio):
    f = env_vacio["factory"]
    assert await sembrar_si_vacio(f) == 6
    assert await sembrar_si_vacio(f) == 0
    async with f() as s:
        assert (await s.execute(select(func.count(Producto.id)))).scalar_one() == 6


async def test_seed_no_toca_un_catalogo_existente(env_vacio):
    c = env_vacio["client"]
    nuevo = {"sku": "UNICO-1", "nombre": "Producto único", "categoria": "peluches", "precio_cop": "10000.00", "stock": 1}
    assert (await c.post("/productos", json=nuevo, headers=auth())).status_code == 201
    assert await sembrar_si_vacio(env_vacio["factory"]) == 0
    assert (await c.get("/productos")).json()["total"] == 1


async def test_seed_tiene_cosmeticos_y_peluches_con_precio_en_cop(env_vacio):
    await sembrar_si_vacio(env_vacio["factory"])
    items = (await env_vacio["client"].get("/productos")).json()["items"]
    assert sum(p["categoria"] == "cosmeticos" for p in items) == 3
    assert sum(p["categoria"] == "peluches" for p in items) == 3
    assert all(float(p["precio_cop"]) >= 1000 and p["stock"] > 0 and p["imagen_url"] for p in items)
