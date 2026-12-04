"""Consumidor de stream:pagos: cuando pagos-service confirma un pago, la orden pasa a PAGADA.

Reglas:
  * pago.aprobado  -> PENDIENTE_PAGO => PAGADA (+ evento OrdenPagada en el Outbox, misma transacción).
                      Si ya estaba pagada/avanzada es un duplicado: se confirma sin cambiar nada (idempotente).
  * pago.rechazado -> no cambia el estado: la orden sigue PENDIENTE_PAGO para que el cliente reintente.
Mensajes que fallan N veces van a la DLQ (stream:pagos:dlq) para no bloquear la cola.
"""
import asyncio
import json
import logging
import uuid

from redis.exceptions import ResponseError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.logging_config import trace_id_var
from app.models import EstadoOrden, Orden, OutboxEvent, utc_now

logger = logging.getLogger(__name__)


async def asegurar_grupo(redis_client, stream: str, grupo: str) -> None:
    try:
        await redis_client.xgroup_create(stream, grupo, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):  # ya existe: es lo normal al reiniciar
            raise


async def aplicar_evento_pago(session_factory: async_sessionmaker[AsyncSession], campos: dict) -> str:
    """Aplica un evento de pago. Devuelve: 'pagada' | 'ignorado' | 'rechazo_registrado' | 'orden_inexistente'."""
    tipo = campos.get("event_type", "")
    payload = json.loads(campos.get("payload") or "{}")
    if tipo == "pago.rechazado":
        logger.info("Pago rechazado: la orden sigue pendiente", extra={"extra_fields": {"orden_id": payload.get("orden_id")}})
        return "rechazo_registrado"
    if tipo != "pago.aprobado":
        return "ignorado"
    orden_id = uuid.UUID(str(payload["orden_id"]))
    async with session_factory() as session:
        orden = (await session.execute(select(Orden).where(Orden.id == orden_id).with_for_update())).scalar_one_or_none()
        if orden is None:
            logger.warning("Pago aprobado para una orden inexistente", extra={"extra_fields": {"orden_id": str(orden_id)}})
            return "orden_inexistente"
        if orden.estado == EstadoOrden.CANCELADA.value:  # Cobrada pero cancelada: requiere reembolso manual
            logger.error("Pago aprobado sobre orden CANCELADA: reembolsar", extra={"extra_fields": {"orden_id": str(orden_id)}})
            return "ignorado"
        if orden.estado != EstadoOrden.PENDIENTE_PAGO.value:
            return "ignorado"  # duplicado: ya está PAGADA o más avanzada
        ahora = utc_now()
        orden.estado = EstadoOrden.PAGADA.value
        orden.actualizada_en = ahora
        session.add(OutboxEvent(
            id=uuid.uuid4(), aggregate_id=orden.id, event_type="OrdenPagada",
            payload={"order_id": str(orden.id), "usuario_id": orden.usuario_id, "estado": EstadoOrden.PAGADA.value,
                     "total_cop": str(orden.total_cop), "trello_card_id": orden.trello_card_id,
                     "trace_id": campos.get("trace_id", "")},
            published=False, created_at=ahora,
        ))
        await session.commit()
    return "pagada"


async def procesar_lote_pagos(session_factory, redis_client, settings: Settings, intentos: dict[str, int], leer: str = ">", bloqueo_ms: int | None = None) -> int:
    """Lee un lote del grupo y lo procesa. Devuelve cuántos mensajes se confirmaron (XACK)."""
    kwargs = {"count": 20}
    if bloqueo_ms:
        kwargs["block"] = bloqueo_ms
    respuesta = await redis_client.xreadgroup(settings.pagos_consumer_group, settings.pagos_consumer_name, {settings.pagos_stream: leer}, **kwargs)
    confirmados = 0
    for _stream, mensajes in respuesta or []:
        for msg_id, campos in mensajes:
            if not campos:  # entrada ya borrada del stream
                await redis_client.xack(settings.pagos_stream, settings.pagos_consumer_group, msg_id)
                continue
            token = trace_id_var.set(campos.get("trace_id", ""))
            try:
                await aplicar_evento_pago(session_factory, campos)
                await redis_client.xack(settings.pagos_stream, settings.pagos_consumer_group, msg_id)
                intentos.pop(msg_id, None)
                confirmados += 1
            except Exception as exc:
                intentos[msg_id] = intentos.get(msg_id, 0) + 1
                logger.error("Fallo al procesar evento de pago", extra={"extra_fields": {"id": msg_id, "intento": intentos[msg_id], "error": str(exc)}})
                if intentos[msg_id] >= settings.pagos_max_entregas:
                    await redis_client.xadd(settings.pagos_dlq_stream, {**campos, "error": str(exc)[:300], "origen_id": msg_id})
                    await redis_client.xack(settings.pagos_stream, settings.pagos_consumer_group, msg_id)
                    intentos.pop(msg_id, None)
            finally:
                trace_id_var.reset(token)
    return confirmados


async def ejecutar_consumidor_pagos(session_factory, redis_client, settings: Settings, stop_event: asyncio.Event) -> None:
    intentos: dict[str, int] = {}
    logger.info("Consumidor de pagos iniciado", extra={"extra_fields": {"stream": settings.pagos_stream, "grupo": settings.pagos_consumer_group}})
    while not stop_event.is_set():
        try:
            await asegurar_grupo(redis_client, settings.pagos_stream, settings.pagos_consumer_group)
            await procesar_lote_pagos(session_factory, redis_client, settings, intentos, leer="0")  # pendientes propios (reintentos)
            await procesar_lote_pagos(session_factory, redis_client, settings, intentos, leer=">", bloqueo_ms=1000)
        except Exception as exc:
            logger.error("Error en el consumidor de pagos", extra={"extra_fields": {"error": str(exc)}})
            await asyncio.sleep(settings.outbox_poll_interval_seconds)
