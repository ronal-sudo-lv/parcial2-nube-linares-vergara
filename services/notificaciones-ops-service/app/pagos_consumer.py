"""Consumidor de stream:pagos: reacciona a pago.aprobado / pago.rechazado.

  * Registra la notificación para el cliente en el historial (mismo formato que las órdenes).
  * Avisa por WhatsApp al administrador cuando entra un pago aprobado.
Grupo propio (cg-notificaciones-pagos): no interfiere con el consumo de stream:ordenes.
"""
import asyncio
import json
import logging

from redis.exceptions import ResponseError

from app.config import Settings
from app.logging_config import trace_id_var
from app.whatsapp import construir_notificacion_pago
from app.whatsapp_cloud import WhatsAppCloudClient

logger = logging.getLogger(__name__)
_INTENTOS: dict[str, int] = {}


async def asegurar_grupo_pagos(redis_client, settings: Settings) -> None:
    try:
        await redis_client.xgroup_create(settings.pagos_stream, settings.pagos_consumer_group, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def _procesar(redis_client, settings: Settings, historial, wa: WhatsAppCloudClient | None, stream_key, message_id, fields) -> bool:
    grupo = settings.pagos_consumer_group
    if not fields:
        await redis_client.xack(stream_key, grupo, message_id)
        return False
    token = trace_id_var.set(str(fields.get("trace_id", "")))
    try:
        tipo = str(fields.get("event_type", ""))
        payload = json.loads(fields.get("payload") or "{}")
        notif = construir_notificacion_pago(tipo, payload, settings.whatsapp_default_phone)
        notif["message_id"] = str(message_id)
        notif["trace_id"] = str(fields.get("trace_id", ""))
        if not any(n.get("message_id") == str(message_id) for n in historial):
            historial.append(notif)
            if wa is not None and tipo == "pago.aprobado" and settings.whatsapp_admin_phone:
                await wa.enviar_texto(settings.whatsapp_admin_phone,
                                      f"💰 Pago aprobado: ${payload.get('monto_cop')} COP — pedido #{str(payload.get('orden_id', ''))[:8]}")
        await redis_client.xack(stream_key, grupo, message_id)
        _INTENTOS.pop(f"{grupo}:{message_id}", None)
        return True
    except Exception as exc:
        clave = f"{grupo}:{message_id}"
        _INTENTOS[clave] = _INTENTOS.get(clave, 0) + 1
        if _INTENTOS[clave] >= settings.consumer_max_entregas:
            campos = {str(k): str(v) for k, v in fields.items()}
            campos.update(origen_message_id=str(message_id), motivo=f"{type(exc).__name__}: {str(exc)[:200]}")
            await redis_client.xadd(f"{settings.pagos_stream}:dlq", campos)
            await redis_client.xack(stream_key, grupo, message_id)
            _INTENTOS.pop(clave, None)
            logger.error("Evento de pago enviado a la DLQ", extra={"extra_fields": {"message_id": str(message_id)}})
        return False
    finally:
        trace_id_var.reset(token)


async def procesar_lote_pagos(redis_client, settings: Settings, historial, wa=None, count: int = 20) -> int:
    await asegurar_grupo_pagos(redis_client, settings)
    procesados = 0
    for desde in ("0", ">"):  # Primero los pendientes propios (reintentos), luego los nuevos
        respuesta = await redis_client.xreadgroup(
            groupname=settings.pagos_consumer_group, consumername=settings.consumer_name,
            streams={settings.pagos_stream: desde}, count=count, block=None,
        )
        for stream_key, entradas in respuesta or []:
            for message_id, fields in entradas:
                if await _procesar(redis_client, settings, historial, wa, stream_key, message_id, fields):
                    procesados += 1
    return procesados


async def ejecutar_consumidor_pagos(redis_client, settings: Settings, historial, wa, stop_event: asyncio.Event) -> None:
    logger.info("Consumidor de pagos iniciado", extra={"extra_fields": {"stream": settings.pagos_stream}})
    while not stop_event.is_set():
        try:
            await procesar_lote_pagos(redis_client, settings, historial, wa)
        except Exception as exc:
            logger.error("Error en el consumidor de pagos", extra={"extra_fields": {"error": str(exc)}})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.poll_interval_seconds)
        except asyncio.TimeoutError:
            continue
