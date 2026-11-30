import uuid

from tests.conftest import auth, nueva_key

ADMIN = lambda: auth("admin-1", ("admin",))  # noqa: E731


async def _pago_aprobado(client, monto="1000000.00"):
    cuerpo = {"orden_id": str(uuid.uuid4()), "monto_cop": monto}
    r = await client.post("/payments", json=cuerpo, headers={**auth(), "Idempotency-Key": nueva_key()})
    assert r.status_code == 201
    return r.json()


async def test_reembolso_parcial_y_total_cambian_estado(client, pasarela):
    pago = await _pago_aprobado(client)
    url = f"/payments/{pago['id']}/refunds"

    r1 = await client.post(url, json={"monto_cop": "400000.00", "motivo": "Producto defectuoso"},
                        headers={**ADMIN(), "Idempotency-Key": nueva_key()})
    assert r1.status_code == 201 and r1.json()["estado"] == "COMPLETADO"
    estado = await client.get(f"/payments/{pago['id']}", headers=ADMIN())
    assert estado.json()["estado"] == "APROBADO"           # parcial: sigue aprobado

    r2 = await client.post(url, json={"motivo": "Devolución del saldo"},   # sin monto = saldo restante
                        headers={**ADMIN(), "Idempotency-Key": nueva_key()})
    assert r2.status_code == 201 and r2.json()["monto_cop"] == "600000.00"
    estado = await client.get(f"/payments/{pago['id']}", headers=ADMIN())
    assert estado.json()["estado"] == "REEMBOLSADO"
    assert len(pasarela.reembolsos) == 2


async def test_reembolso_excedido_es_422(client):
    pago = await _pago_aprobado(client)
    r = await client.post(f"/payments/{pago['id']}/refunds",
                        json={"monto_cop": "1000000.01", "motivo": "Demasiado"},
                        headers={**ADMIN(), "Idempotency-Key": nueva_key()})
    assert r.status_code == 422 and r.json()["codigo"] == "MONTO_REEMBOLSO_EXCEDIDO"


async def test_reembolso_idempotente(client, pasarela):
    pago = await _pago_aprobado(client)
    h = {**ADMIN(), "Idempotency-Key": nueva_key()}
    url = f"/payments/{pago['id']}/refunds"
    cuerpo = {"monto_cop": "100000.00", "motivo": "Cortesía comercial"}
    r1 = await client.post(url, json=cuerpo, headers=h)
    r2 = await client.post(url, json=cuerpo, headers=h)
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    assert len(pasarela.reembolsos) == 1


async def test_reembolso_rechazado_por_pasarela_queda_fallido(client, pasarela):
    pago = await _pago_aprobado(client)
    pasarela.reembolso_ok = False
    r = await client.post(f"/payments/{pago['id']}/refunds",
                        json={"motivo": "Prueba de rechazo"},
                        headers={**ADMIN(), "Idempotency-Key": nueva_key()})
    assert r.status_code == 402 and r.json()["estado"] == "FALLIDO"
    estado = await client.get(f"/payments/{pago['id']}", headers=ADMIN())
    assert estado.json()["estado"] == "APROBADO"           # no cambió


async def test_no_se_reembolsa_un_pago_rechazado(client, pasarela):
    pasarela.aprobar = False
    r = await client.post("/payments", json={"orden_id": str(uuid.uuid4()), "monto_cop": "50000.00"},
                        headers={**auth(), "Idempotency-Key": nueva_key()})
    pago_id = r.json()["id"]
    r = await client.post(f"/payments/{pago_id}/refunds", json={"motivo": "No aplica"},
                        headers={**ADMIN(), "Idempotency-Key": nueva_key()})
    assert r.status_code == 409 and r.json()["codigo"] == "PAGO_NO_REEMBOLSABLE"


async def test_reembolso_de_pago_inexistente_404(client):
    r = await client.post(f"/payments/{uuid.uuid4()}/refunds", json={"motivo": "Fantasma"},
                        headers={**ADMIN(), "Idempotency-Key": nueva_key()})
    assert r.status_code == 404
