"""Pasarela simulada: sus 4 modos y su integración real con el ACL (sin red)."""

import time
from decimal import Decimal

import httpx
import pytest

from app.acl.pasarela_http import PasarelaACL
from app.acl.puerto import PasarelaNoDisponibleError, SolicitudCobro
from tests.conftest import auth

CARGO = {"merchant_reference": "r1", "amount_in_cents": 100000, "currency": "COP"}


def _h(key: str) -> dict:
    return {"Idempotency-Key": key}


async def _modo(client, **cuerpo):
    r = await client.put("/admin/pasarela", json=cuerpo, headers=auth("adm", ("admin",)))
    assert r.status_code == 200
    return r.json()


async def test_modo_normal_aprueba_y_es_idempotente(client):
    r1 = await client.post("/pasarela-sim/v1/charges", json=CARGO, headers=_h("n-1"))
    r2 = await client.post("/pasarela-sim/v1/charges", json=CARGO, headers=_h("n-1"))
    assert r1.status_code == 200 and r1.json()["status"] == "APPROVED"
    assert r2.headers["Idempotent-Replayed"] == "true"
    assert r1.json()["transaction_id"] == r2.json()["transaction_id"]


async def test_modo_rechazo_declina_cobros_y_reembolsos(client):
    await _modo(client, modo="RECHAZO")
    r = await client.post("/pasarela-sim/v1/charges", json=CARGO, headers=_h("r-1"))
    assert r.status_code == 402 and r.json()["status"] == "DECLINED"
    rf = await client.post("/pasarela-sim/v1/refunds",
                        json={"merchant_reference": "x", "amount_in_cents": 10}, headers=_h("rf-1"))
    assert rf.status_code == 402 and rf.json()["status"] == "REFUND_DECLINED"


async def test_modo_fallo_transitorio_falla_n_veces_por_referencia(client):
    vista = await _modo(client, modo="FALLO_TRANSITORIO", fallos_transitorios=2)
    assert vista["simulador"]["modo"] == "FALLO_TRANSITORIO"
    codigos = [(await client.post("/pasarela-sim/v1/charges", json=CARGO, headers=_h("t-1"))).status_code for _ in range(3)]
    assert codigos == [503, 503, 200]
    # otra referencia tiene su propio contador
    assert (await client.post("/pasarela-sim/v1/charges", json=CARGO, headers=_h("t-2"))).status_code == 503


async def test_modo_lento_demora_la_respuesta(client):
    await _modo(client, modo="LENTO", latencia_lenta_ms=200)
    inicio = time.perf_counter()
    r = await client.post("/pasarela-sim/v1/charges", json=CARGO, headers=_h("l-1"))
    assert r.status_code == 200 and time.perf_counter() - inicio >= 0.2


async def test_acl_contra_simulador_real_recupera_fallos_transitorios(app, client):
    await _modo(client, modo="FALLO_TRANSITORIO", fallos_transitorios=2)
    s = app.state.settings.model_copy(update={"pasarela_base_url": "http://testserver/pasarela-sim/v1",
                                            "pasarela_max_intentos": 3})
    acl = PasarelaACL(s, transport=httpx.ASGITransport(app=app))
    r = await acl.cobrar(SolicitudCobro("e2e-key-0001", Decimal("1500.00")))
    assert r.aprobado and r.modo == "FALLO_TRANSITORIO"
    assert acl.estado_circuito()["totales"]["fallos"] == 2   # 2 fallos absorbidos por los reintentos
    await acl.aclose()


async def test_acl_contra_simulador_caida_total_abre_el_circuito(app, client):
    await _modo(client, modo="FALLO_TRANSITORIO", fallos_transitorios=1000)
    s = app.state.settings.model_copy(update={"pasarela_base_url": "http://testserver/pasarela-sim/v1",
                                            "pasarela_max_intentos": 3, "breaker_fail_max": 5})
    acl = PasarelaACL(s, transport=httpx.ASGITransport(app=app))
    for i in range(2):                       # 2 llamadas x 3 intentos = 6 fallos >= 5
        with pytest.raises(PasarelaNoDisponibleError):
            await acl.cobrar(SolicitudCobro(f"caida-key-{i:04d}", Decimal("1.00")))
    assert acl.estado_circuito()["estado"] == "open"
    with pytest.raises(PasarelaNoDisponibleError) as exc:
        await acl.cobrar(SolicitudCobro("caida-key-9999", Decimal("1.00")))
    assert exc.value.motivo == "CIRCUITO_ABIERTO"
    await acl.aclose()


async def test_admin_expone_estado_del_circuito(client):
    r = await client.get("/admin/pasarela", headers=auth("adm", ("admin",)))
    assert r.status_code == 200
    assert set(r.json()) == {"simulador", "circuito"}
    r = await client.post("/admin/pasarela/circuito/reiniciar", headers=auth("adm", ("admin",)))
    assert r.status_code == 200
