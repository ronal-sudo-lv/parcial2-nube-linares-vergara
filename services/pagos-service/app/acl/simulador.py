"""Pasarela de pagos SIMULADA (sistema externo ficticio) con 4 modos.

  NORMAL             aprueba de inmediato.
  LENTO              responde tras `latencia_lenta_ms` (> timeout de lectura => timeout en el ACL).
  FALLO_TRANSITORIO  devuelve 503 las primeras `fallos_transitorios` veces POR REFERENCIA y luego aprueba
                     (con 2 y 3 intentos, tenacity se recupera; con un valor alto simula caída total
                     y hace que se abra el Circuit Breaker).
  RECHAZO            declina el cobro (402 DECLINED / INSUFFICIENT_FUNDS) y también los reembolsos.

Como una pasarela real, es idempotente por cabecera `Idempotency-Key`: repetir una operación
terminada devuelve el mismo resultado sin volver a ejecutarla.

Estado en memoria del proceso. El esquema de este API (centavos, APPROVED/DECLINED...) es el
"idioma extranjero" que el ACL traduce; el dominio nunca lo ve.
"""

import asyncio  # asyncio.sleep para simular latencia
import uuid  # Ids simulados
from collections import OrderedDict  # Diccionario ordenado (expulsa los más antiguos)
from dataclasses import dataclass  # Clase de datos
from typing import Annotated, Any  # Tipos

from fastapi import APIRouter, Header, Request  # Router y cabeceras
from fastapi.responses import JSONResponse  # Respuesta JSON explícita
from pydantic import BaseModel, Field  # Modelos de entrada

from ..config import Settings  # Configuración
from .puerto import ModoPasarela  # Enum de modos

_MAX_RESULTADOS = 5_000  # Tope de resultados/intentos en memoria


@dataclass  # Mutable: se cambia en caliente desde /admin/pasarela
class ConfigSimulador:  # Configuración viva del simulador
    modo: ModoPasarela  # Modo actual
    latencia_lenta_ms: int  # Latencia del modo LENTO
    fallos_transitorios: int  # Nº de 503 por referencia


class EstadoSimulador:  # Estado en memoria del simulador
    def __init__(self, settings: Settings) -> None:  # Inicializa desde Settings
        self.config = ConfigSimulador(  # Configuración inicial
            modo=ModoPasarela(settings.pasarela_modo_inicial),  # Modo inicial (ValueError si es inválido)
            latencia_lenta_ms=settings.sim_latencia_lenta_ms,  # Latencia
            fallos_transitorios=settings.sim_fallos_transitorios,  # Fallos
        )  # Fin de ConfigSimulador
        self._intentos: dict[str, int] = {}  # Intentos por referencia
        self._resultados: OrderedDict[str, tuple[int, dict[str, Any]]] = OrderedDict()  # Resultados guardados (idempotencia)

    def resultado_previo(self, clave: str) -> tuple[int, dict[str, Any]] | None:  # Resultado ya guardado
        return self._resultados.get(clave)  # (status, cuerpo) o None

    def guardar(self, clave: str, status: int, body: dict[str, Any]) -> None:  # Guarda un resultado
        self._resultados[clave] = (status, body)  # Inserta
        while len(self._resultados) > _MAX_RESULTADOS:  # Excede el tope
            self._resultados.popitem(last=False)  # Expulsa el más antiguo

    def contar_intento(self, clave: str) -> int:  # Cuenta intentos por referencia
        self._intentos[clave] = self._intentos.get(clave, 0) + 1  # Incrementa
        if len(self._intentos) > _MAX_RESULTADOS:  # Excede el tope
            self._intentos.pop(next(iter(self._intentos)))  # Expulsa la clave más antigua
        return self._intentos[clave]  # Intentos acumulados


class ChargeIn(BaseModel):  # Cuerpo de /charges
    merchant_reference: str  # Referencia del comercio
    amount_in_cents: int = Field(gt=0)  # Monto en centavos > 0
    currency: str = "COP"  # Moneda
    description: str | None = None  # Descripción


class RefundIn(BaseModel):  # Cuerpo de /refunds
    merchant_reference: str  # Referencia del comercio
    transaction_id: str | None = None  # Cobro original
    amount_in_cents: int = Field(gt=0)  # Monto en centavos > 0
    reason: str | None = None  # Motivo


router = APIRouter(prefix="/pasarela-sim/v1", tags=["pasarela-simulada (sistema externo)"])  # Rutas del simulador


def _sim(request: Request) -> EstadoSimulador:  # Obtiene el estado del simulador
    return request.app.state.simulador  # Creado en create_app


async def _aplicar_modo(sim: EstadoSimulador, clave: str) -> JSONResponse | None:  # Aplica latencia o fallo del modo
    """Aplica latencia / fallo transitorio. Devuelve respuesta de error o None si debe continuar."""
    cfg = sim.config  # Configuración viva
    if cfg.modo == ModoPasarela.LENTO:  # Modo lento
        await asyncio.sleep(cfg.latencia_lenta_ms / 1000)  # Espera la latencia configurada
    elif cfg.modo == ModoPasarela.FALLO_TRANSITORIO:  # Modo de fallos transitorios
        if sim.contar_intento(clave) <= cfg.fallos_transitorios:  # Aún dentro de los fallos programados
            return JSONResponse(  # Responde 503
                {"status": "ERROR", "error": "TEMPORARILY_UNAVAILABLE", "sandbox_mode": cfg.modo.value},  # Cuerpo de error
                status_code=503,  # Servicio no disponible
            )  # Fin de JSONResponse
    return None  # Continúa con el flujo normal


@router.post("/charges")  # Crear un cargo
async def crear_cargo(  # Handler del cobro simulado
    body: ChargeIn, request: Request, idempotency_key: Annotated[str, Header()]  # Cuerpo, petición y cabecera obligatoria
) -> JSONResponse:  # Respuesta JSON
    sim = _sim(request)  # Estado del simulador
    clave = f"charge:{idempotency_key}"  # Clave de idempotencia del cobro
    previo = sim.resultado_previo(clave)  # ¿Ya se procesó?
    if previo:  # Repetición
        return JSONResponse(previo[1], status_code=previo[0], headers={"Idempotent-Replayed": "true"})  # Mismo resultado sin reejecutar

    error = await _aplicar_modo(sim, clave)  # Latencia / fallo transitorio
    if error is not None:  # Hay que fallar
        return error  # 503

    modo = sim.config.modo.value  # Modo actual como texto
    if sim.config.modo == ModoPasarela.RECHAZO:  # Modo rechazo
        status, data = 402, {  # Declinado
            "status": "DECLINED",  # Estado
            "decline_code": "INSUFFICIENT_FUNDS",  # Motivo
            "transaction_id": f"SIM-DEC-{uuid.uuid4().hex[:10].upper()}",  # Id simulado
            "sandbox_mode": modo,  # Modo
        }  # Fin del cuerpo
    else:  # Aprobado
        status, data = 200, {  # Aprobado
            "status": "APPROVED",  # Estado
            "transaction_id": f"SIM-{uuid.uuid4().hex[:12].upper()}",  # Id simulado
            "amount_in_cents": body.amount_in_cents,  # Monto
            "currency": body.currency,  # Moneda
            "sandbox_mode": modo,  # Modo
        }  # Fin del cuerpo
    sim.guardar(clave, status, data)  # Guarda para idempotencia
    return JSONResponse(data, status_code=status)  # Responde


@router.post("/refunds")  # Crear un reembolso
async def crear_reembolso(  # Handler del reembolso simulado
    body: RefundIn, request: Request, idempotency_key: Annotated[str, Header()]  # Cuerpo, petición y cabecera obligatoria
) -> JSONResponse:  # Respuesta JSON
    sim = _sim(request)  # Estado del simulador
    clave = f"refund:{idempotency_key}"  # Clave de idempotencia del reembolso
    previo = sim.resultado_previo(clave)  # ¿Ya se procesó?
    if previo:  # Repetición
        return JSONResponse(previo[1], status_code=previo[0], headers={"Idempotent-Replayed": "true"})  # Mismo resultado

    error = await _aplicar_modo(sim, clave)  # Latencia / fallo transitorio
    if error is not None:  # Hay que fallar
        return error  # 503

    modo = sim.config.modo.value  # Modo actual
    if sim.config.modo == ModoPasarela.RECHAZO:  # Modo rechazo
        status, data = 402, {  # Declinado
            "status": "REFUND_DECLINED",  # Estado
            "decline_code": "REFUND_NOT_ALLOWED",  # Motivo
            "refund_id": f"SIM-RFD-DEC-{uuid.uuid4().hex[:8].upper()}",  # Id simulado
            "sandbox_mode": modo,  # Modo
        }  # Fin del cuerpo
    else:  # Reembolsado
        status, data = 200, {  # Reembolsado
            "status": "REFUNDED",  # Estado
            "refund_id": f"SIM-RFD-{uuid.uuid4().hex[:10].upper()}",  # Id simulado
            "transaction_id": body.transaction_id,  # Cobro original
            "amount_in_cents": body.amount_in_cents,  # Monto
            "sandbox_mode": modo,  # Modo
        }  # Fin del cuerpo
    sim.guardar(clave, status, data)  # Guarda para idempotencia
    return JSONResponse(data, status_code=status)  # Responde
