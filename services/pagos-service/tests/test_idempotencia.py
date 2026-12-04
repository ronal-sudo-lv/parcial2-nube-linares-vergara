"""RNF-03: tres reintentos con la misma Idempotency-Key => el cobro se ejecuta UNA vez."""

import uuid

from tests.conftest import auth, nueva_key


async def test_tres_reintentos_cobran_una_sola_vez(client, pasarela, cuerpo_pago):
    key = nueva_key()
    h = {**auth(), "Idempotency-Key": key}

    r1 = await client.post("/payments", json=cuerpo_pago, headers=h)
    r2 = await client.post("/payments", json=cuerpo_pago, headers=h)
    r3 = await client.post("/payments", json=cuerpo_pago, headers=h)

    assert r1.status_code == 201
    assert r2.status_code == 200 and r3.status_code == 200
    assert r2.headers["Idempotent-Replay"] == "true"
    assert "Idempotent-Replay" not in r1.headers
    assert len(pasarela.cobros) == 1                       # un solo cobro en la pasarela
    assert r1.json()["id"] == r2.json()["id"] == r3.json()["id"]
    assert r1.json()["referencia_externa"] == r3.json()["referencia_externa"]
    assert pasarela.cobros[0].referencia == key            # la llave viaja a la pasarela


async def test_idempotencia_sobrevive_a_perdida_de_redis(client, redis_falso, pasarela, cuerpo_pago):
    """Si Redis pierde la llave, el UNIQUE/consulta en PostgreSQL evita el doble cobro."""
    h = {**auth(), "Idempotency-Key": nueva_key()}
    r1 = await client.post("/payments", json=cuerpo_pago, headers=h)
    await redis_falso.flushall()
    r2 = await client.post("/payments", json=cuerpo_pago, headers=h)

    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    assert len(pasarela.cobros) == 1


async def test_funciona_sin_redis_y_sigue_siendo_idempotente(client_sin_redis, pasarela, cuerpo_pago):
    h = {**auth(), "Idempotency-Key": nueva_key()}
    r1 = await client_sin_redis.post("/payments", json=cuerpo_pago, headers=h)
    r2 = await client_sin_redis.post("/payments", json=cuerpo_pago, headers=h)
    assert (r1.status_code, r2.status_code) == (201, 200)
    assert len(pasarela.cobros) == 1


async def test_misma_llave_con_otro_cuerpo_es_422(client, pasarela, cuerpo_pago):
    h = {**auth(), "Idempotency-Key": nueva_key()}
    await client.post("/payments", json=cuerpo_pago, headers=h)
    otro = {**cuerpo_pago, "monto_cop": "1.00"}
    r = await client.post("/payments", json=otro, headers=h)
    assert r.status_code == 422
    assert r.json()["codigo"] == "IDEMPOTENCY_KEY_REUTILIZADA"
    assert len(pasarela.cobros) == 1


async def test_peticion_en_curso_devuelve_409_con_retry_after(client, redis_falso, pasarela, cuerpo_pago):
    from app.service import _hash, _monto
    from decimal import Decimal

    key = nueva_key()
    req_hash = _hash(orden_id=cuerpo_pago["orden_id"], monto=_monto(Decimal(cuerpo_pago["monto_cop"])), moneda="COP")
    await redis_falso.set(f"idemp:pago:{key}", f'{{"status":"IN_PROGRESS","hash":"{req_hash}"}}', ex=60)

    r = await client.post("/payments", json=cuerpo_pago, headers={**auth(), "Idempotency-Key": key})
    assert r.status_code == 409
    assert r.json()["codigo"] == "OPERACION_EN_PROCESO"
    assert r.headers["Retry-After"] == "2"
    assert pasarela.cobros == []


async def test_llave_obligatoria_y_con_formato_valido(client, cuerpo_pago):
    r = await client.post("/payments", json=cuerpo_pago, headers=auth())
    assert r.status_code == 400 and r.json()["codigo"] == "IDEMPOTENCY_KEY_INVALIDA"
    r = await client.post("/payments", json=cuerpo_pago, headers={**auth(), "Idempotency-Key": "corta"})
    assert r.status_code == 400


async def test_misma_orden_con_otra_llave_no_se_cobra_dos_veces(client, pasarela, cuerpo_pago):
    r1 = await client.post("/payments", json=cuerpo_pago, headers={**auth(), "Idempotency-Key": nueva_key()})
    r2 = await client.post("/payments", json=cuerpo_pago, headers={**auth(), "Idempotency-Key": nueva_key()})
    assert r1.status_code == 201
    assert r2.status_code == 409 and r2.json()["codigo"] == "ORDEN_YA_PAGADA"
    assert len(pasarela.cobros) == 1


async def test_pago_rechazado_se_guarda_y_se_repite_igual(client, pasarela, cuerpo_pago):
    pasarela.aprobar = False
    h = {**auth(), "Idempotency-Key": nueva_key()}
    r1 = await client.post("/payments", json=cuerpo_pago, headers=h)
    r2 = await client.post("/payments", json=cuerpo_pago, headers=h)
    assert r1.status_code == 402 and r2.status_code == 402
    assert r1.json()["estado"] == "RECHAZADO"
    assert r1.json()["motivo_rechazo"] == "INSUFFICIENT_FUNDS"
    assert len(pasarela.cobros) == 1


async def test_rechazo_permite_reintentar_la_orden_con_otra_llave(client, pasarela, cuerpo_pago):
    pasarela.aprobar = False
    await client.post("/payments", json=cuerpo_pago, headers={**auth(), "Idempotency-Key": nueva_key()})
    pasarela.aprobar = True
    r = await client.post("/payments", json=cuerpo_pago, headers={**auth(), "Idempotency-Key": nueva_key()})
    assert r.status_code == 201 and r.json()["estado"] == "APROBADO"


async def test_pasarela_caida_responde_degradado_y_no_cachea_el_error(client, pasarela, cuerpo_pago):
    key = nueva_key()
    h = {**auth(), "Idempotency-Key": key}
    pasarela.caida = True
    r1 = await client.post("/payments", json=cuerpo_pago, headers=h)
    assert r1.status_code == 503
    assert r1.headers["Retry-After"] == "7"
    cuerpo = r1.json()
    assert cuerpo["codigo"] == "PASARELA_NO_DISPONIBLE"
    assert cuerpo["detalle"]["degradado"] is True and cuerpo["detalle"]["reintentable"] is True

    # Se recupera la pasarela: la MISMA llave ahora sí procesa el cobro.
    pasarela.caida = False
    r2 = await client.post("/payments", json=cuerpo_pago, headers=h)
    assert r2.status_code == 201
    assert len(pasarela.cobros) == 2   # el intento degradado no cobró; el segundo sí


async def test_peticion_invalida_monto_negativo(client):
    r = await client.post(
        "/payments",
        json={"orden_id": str(uuid.uuid4()), "monto_cop": "-5"},
        headers={**auth(), "Idempotency-Key": nueva_key()},
    )
    assert r.status_code == 422
