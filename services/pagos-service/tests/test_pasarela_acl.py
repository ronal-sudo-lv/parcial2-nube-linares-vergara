"""ACL de la pasarela: traducción, reintentos (tenacity) y Circuit Breaker (pybreaker).

Se usa httpx.MockTransport para controlar exactamente qué responde la "pasarela externa".
"""

import asyncio
import time
from decimal import Decimal

import httpx
import pytest

from app.acl.pasarela_http import PasarelaACL
from app.acl.puerto import (
    PasarelaErrorPermanente,
    PasarelaNoDisponibleError,
    SolicitudCobro,
    SolicitudReembolso,
)
from app.config import Settings


def _settings(**cambios) -> Settings:
    base = dict(
        db_schema="", otel_enabled=False, pasarela_base_url="http://pasarela.test/v1",
        pasarela_max_intentos=3, pasarela_backoff_base_s=0.01, pasarela_backoff_max_s=0.02,
        breaker_fail_max=5, breaker_reset_timeout_s=30,
    )
    base.update(cambios)
    return Settings(**base)


class Pasarela:
    """Pasarela externa programable; registra cada petición recibida."""

    def __init__(self, *respuestas) -> None:
        self._respuestas = list(respuestas)   # cada item: (status, json) | Exception | callable
        self.peticiones: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.peticiones.append(request)
        item = self._respuestas.pop(0) if len(self._respuestas) > 1 else self._respuestas[0]
        if isinstance(item, Exception):
            item.request = request
            raise item
        status, cuerpo = item
        return httpx.Response(status, json=cuerpo)


OK = (200, {"status": "APPROVED", "transaction_id": "TX-1", "sandbox_mode": "NORMAL"})
ERROR_503 = (503, {"status": "ERROR"})
TIMEOUT = httpx.ReadTimeout("lento")
COBRO = SolicitudCobro(referencia="key-abc-12345", monto_cop=Decimal("2500000.00"), descripcion="Orden X")


def _acl(pasarela: Pasarela, **cambios) -> PasarelaACL:
    return PasarelaACL(_settings(**cambios), transport=httpx.MockTransport(pasarela))


async def test_traduce_monto_a_centavos_y_envia_idempotency_key():
    p = Pasarela(OK)
    acl = _acl(p)
    r = await acl.cobrar(COBRO)
    assert r.aprobado and r.referencia_externa == "TX-1" and r.modo == "NORMAL"
    peticion = p.peticiones[0]
    assert peticion.headers["Idempotency-Key"] == "key-abc-12345"
    assert peticion.url.path == "/v1/charges"
    import json
    cuerpo = json.loads(peticion.content)
    assert cuerpo["amount_in_cents"] == 250_000_000 and cuerpo["merchant_reference"] == "key-abc-12345"
    await acl.aclose()


async def test_rechazo_de_negocio_no_reintenta_ni_cuenta_como_fallo():
    p = Pasarela((402, {"status": "DECLINED", "decline_code": "INSUFFICIENT_FUNDS", "transaction_id": "D-1"}))
    acl = _acl(p)
    r = await acl.cobrar(COBRO)
    assert r.aprobado is False and r.motivo_rechazo == "INSUFFICIENT_FUNDS"
    assert len(p.peticiones) == 1
    assert acl.estado_circuito()["totales"]["fallos"] == 0
    await acl.aclose()


async def test_fallo_transitorio_se_recupera_con_reintentos():
    p = Pasarela(ERROR_503, ERROR_503, OK)
    acl = _acl(p)
    r = await acl.cobrar(COBRO)
    assert r.aprobado
    assert len(p.peticiones) == 3                       # 2 fallos + 1 éxito
    assert acl.estado_circuito()["estado"] == "closed"
    await acl.aclose()


async def test_timeouts_agotan_reintentos_y_dan_respuesta_degradada():
    p = Pasarela(TIMEOUT)
    acl = _acl(p)
    with pytest.raises(PasarelaNoDisponibleError) as exc:
        await acl.cobrar(COBRO)
    assert exc.value.motivo.startswith("REINTENTOS_AGOTADOS")
    assert len(p.peticiones) == 3                       # respeta pasarela_max_intentos
    await acl.aclose()


async def test_error_4xx_inesperado_es_permanente_y_no_se_reintenta():
    p = Pasarela((400, {"error": "BAD_REQUEST"}))
    acl = _acl(p)
    with pytest.raises(PasarelaErrorPermanente):
        await acl.cobrar(COBRO)
    assert len(p.peticiones) == 1
    await acl.aclose()


async def test_circuit_breaker_se_abre_tras_5_fallos_y_falla_rapido():
    """RNF-02: 5 fallos consecutivos abren el circuito; después se responde sin tocar la red."""
    p = Pasarela(ERROR_503)
    acl = _acl(p, pasarela_max_intentos=1)
    for _ in range(5):
        with pytest.raises(PasarelaNoDisponibleError) as exc:
            await acl.cobrar(COBRO)
        assert exc.value.motivo.startswith("REINTENTOS_AGOTADOS")
    assert acl.estado_circuito()["estado"] == "open"
    assert len(p.peticiones) == 5

    inicio = time.perf_counter()
    with pytest.raises(PasarelaNoDisponibleError) as exc:
        await acl.cobrar(COBRO)
    elapsed = time.perf_counter() - inicio
    assert exc.value.motivo == "CIRCUITO_ABIERTO"
    assert exc.value.retry_after_s >= 1
    assert elapsed < 0.5                                # respuesta degradada en < 500 ms
    assert len(p.peticiones) == 5                       # NO hubo petición de red
    assert acl.estado_circuito()["totales"]["rechazados_por_circuito_abierto"] == 1
    await acl.aclose()


async def test_un_exito_reinicia_la_cuenta_de_fallos_consecutivos():
    p = Pasarela(ERROR_503, ERROR_503, ERROR_503, ERROR_503, OK, ERROR_503, ERROR_503, ERROR_503, ERROR_503, OK)
    acl = _acl(p, pasarela_max_intentos=1)
    for _ in range(4):
        with pytest.raises(PasarelaNoDisponibleError):
            await acl.cobrar(COBRO)
    assert (await acl.cobrar(COBRO)).aprobado
    for _ in range(4):
        with pytest.raises(PasarelaNoDisponibleError):
            await acl.cobrar(COBRO)
    assert acl.estado_circuito()["estado"] == "closed"  # 4 + éxito + 4: nunca llegó a 5 seguidos
    await acl.aclose()


async def test_half_open_se_cierra_con_un_exito():
    p = Pasarela(ERROR_503, ERROR_503, OK)
    acl = _acl(p, pasarela_max_intentos=1, breaker_fail_max=2, breaker_reset_timeout_s=1)
    for _ in range(2):
        with pytest.raises(PasarelaNoDisponibleError):
            await acl.cobrar(COBRO)
    assert acl.estado_circuito()["estado"] == "open"

    await asyncio.sleep(1.1)                            # vence reset_timeout -> half-open
    r = await acl.cobrar(COBRO)
    assert r.aprobado
    assert acl.estado_circuito()["estado"] == "closed"
    await acl.aclose()


async def test_half_open_vuelve_a_abrirse_si_la_prueba_falla():
    p = Pasarela(ERROR_503)
    acl = _acl(p, pasarela_max_intentos=1, breaker_fail_max=2, breaker_reset_timeout_s=1)
    for _ in range(2):
        with pytest.raises(PasarelaNoDisponibleError):
            await acl.cobrar(COBRO)
    await asyncio.sleep(1.1)
    with pytest.raises(PasarelaNoDisponibleError):
        await acl.cobrar(COBRO)                         # intento de prueba: falla
    assert acl.estado_circuito()["estado"] == "open"
    with pytest.raises(PasarelaNoDisponibleError) as exc:
        await acl.cobrar(COBRO)
    assert exc.value.motivo == "CIRCUITO_ABIERTO"
    await acl.aclose()


async def test_reiniciar_circuito_manualmente():
    p = Pasarela(ERROR_503)
    acl = _acl(p, pasarela_max_intentos=1, breaker_fail_max=1)
    with pytest.raises(PasarelaNoDisponibleError):
        await acl.cobrar(COBRO)
    assert acl.estado_circuito()["estado"] == "open"
    acl.reiniciar_circuito()
    assert acl.estado_circuito()["estado"] == "closed"
    await acl.aclose()


async def test_reembolso_traduccion_y_rechazo():
    p = Pasarela((200, {"status": "REFUNDED", "refund_id": "R-1"}),
                (402, {"status": "REFUND_DECLINED", "decline_code": "REFUND_NOT_ALLOWED"}))
    acl = _acl(p)
    sol = SolicitudReembolso("rkey-12345", "TX-1", Decimal("100.50"), "Cortesía")
    ok = await acl.reembolsar(sol)
    assert ok.completado and ok.referencia_externa == "R-1"
    assert p.peticiones[0].url.path == "/v1/refunds"
    no = await acl.reembolsar(sol)
    assert not no.completado and no.motivo_fallo == "REFUND_NOT_ALLOWED"
    await acl.aclose()
