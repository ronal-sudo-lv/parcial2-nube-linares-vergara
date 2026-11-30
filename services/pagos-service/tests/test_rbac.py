"""RNF-05: sin token válido o con rol insuficiente => 401/403."""

import time
import uuid

import jwt

from tests.conftest import SECRETO, auth, hacer_token, nueva_key


async def test_sin_token_401(client, cuerpo_pago):
    r = await client.post("/payments", json=cuerpo_pago, headers={"Idempotency-Key": nueva_key()})
    assert r.status_code == 401
    assert r.json()["codigo"] == "NO_AUTENTICADO"
    assert r.headers["WWW-Authenticate"] == "Bearer"


async def test_token_invalido_y_expirado_401(client, cuerpo_pago):
    malo = jwt.encode({"sub": "x", "roles": ["admin"], "exp": int(time.time()) + 60,
                    "iss": "techcore-cloud", "aud": "techcore-api"},
                    "otro-secreto-distinto-de-mas-de-32-caracteres-xx", algorithm="HS256")
    expirado = jwt.encode({"sub": "x", "roles": ["admin"], "exp": int(time.time()) - 3600,
                        "iss": "techcore-cloud", "aud": "techcore-api"}, SECRETO, algorithm="HS256")
    for token in (malo, expirado, "no-es-un-jwt"):
        r = await client.post("/payments", json=cuerpo_pago,
                            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": nueva_key()})
        assert r.status_code == 401


async def test_operador_no_puede_cobrar_403(client, cuerpo_pago):
    r = await client.post("/payments", json=cuerpo_pago,
                        headers={**auth("op-1", ("operador",)), "Idempotency-Key": nueva_key()})
    assert r.status_code == 403 and r.json()["codigo"] == "ROL_INSUFICIENTE"


async def test_cliente_no_puede_reembolsar_ni_administrar_403(client):
    h = {**auth(), "Idempotency-Key": nueva_key()}
    r = await client.post(f"/payments/{uuid.uuid4()}/refunds", json={"motivo": "Intento"}, headers=h)
    assert r.status_code == 403
    assert (await client.get("/admin/pasarela", headers=auth())).status_code == 403
    assert (await client.put("/admin/pasarela", json={"modo": "RECHAZO"}, headers=auth())).status_code == 403


async def test_cliente_solo_ve_sus_pagos_staff_ve_todos(client, cuerpo_pago):
    r = await client.post("/payments", json=cuerpo_pago, headers={**auth("ana", ("cliente",)), "Idempotency-Key": nueva_key()})
    pago_id = r.json()["id"]

    assert (await client.get(f"/payments/{pago_id}", headers=auth("ana", ("cliente",)))).status_code == 200
    assert (await client.get(f"/payments/{pago_id}", headers=auth("beto", ("cliente",)))).status_code == 404
    assert (await client.get(f"/payments/{pago_id}", headers=auth("op", ("operador",)))).status_code == 200
    assert (await client.get(f"/payments/{pago_id}", headers=auth("adm", ("admin",)))).status_code == 200

    lista_beto = await client.get("/payments", params={"orden_id": cuerpo_pago["orden_id"]}, headers=auth("beto", ("cliente",)))
    lista_op = await client.get("/payments", params={"orden_id": cuerpo_pago["orden_id"]}, headers=auth("op", ("operador",)))
    assert lista_beto.json() == [] and len(lista_op.json()) == 1


async def test_rol_desconocido_se_ignora(client, cuerpo_pago):
    token = hacer_token("hacker", ("superadmin",))
    r = await client.post("/payments", json=cuerpo_pago,
                        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": nueva_key()})
    assert r.status_code == 403


async def test_health_no_requiere_token(client):
    assert (await client.get("/health")).status_code == 200
    ready = await client.get("/health/ready")
    assert ready.status_code == 200 and ready.json()["dependencias"] == {"postgres": "ok", "redis": "ok"}
