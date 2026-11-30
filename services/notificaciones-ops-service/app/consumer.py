import asyncio  # asyncio: Event de parada y wait_for del ciclo
import contextlib  # contextlib.nullcontext: "lock" vacío cuando no se pasa uno
import json  # json: decodifica el payload de cada mensaje
import logging  # logging: trazas del consumidor
from collections.abc import MutableSequence  # Tipo del historial (lista o deque acotada)
from redis.exceptions import ResponseError  # Error de Redis (BUSYGROUP al crear el grupo)

from app.config import Settings  # Configuración del consumidor
from app.logging_config import trace_id_var  # Contextvar para correlacionar logs con el trace del evento
from app.trello_client import TrelloAdapter  # Adaptador de Trello
from app.whatsapp import construir_notificacion_whatsapp  # Construye la notificación de WhatsApp

logger = logging.getLogger(__name__)  # Logger del módulo
_INTENTOS: dict[str, int] = {}  # Fallos por mensaje (clave grupo:id) para decidir cuándo mandarlo a la DLQ
_MAX_INTENTOS_REGISTRADOS = 10_000  # Tope del diccionario para que no crezca sin límite


async def asegurar_grupo_consumidor(redis_client, stream_name: str, group_name: str) -> None:  # Crea el grupo si no existe
    try:  # XGROUP CREATE puede fallar si ya existe
        await redis_client.xgroup_create(name=stream_name, groupname=group_name, id="0", mkstream=True)  # Crea grupo (y stream vacío si falta) leyendo desde el inicio
    except ResponseError as exc:  # Error devuelto por Redis
        if "BUSYGROUP" not in str(exc):  # BUSYGROUP = el grupo ya existe (caso normal)
            raise  # Cualquier otro error sí se propaga


def _contar_intento(clave: str) -> int:  # Suma un fallo y devuelve el total
    _INTENTOS[clave] = _INTENTOS.get(clave, 0) + 1  # Incrementa el contador
    if len(_INTENTOS) > _MAX_INTENTOS_REGISTRADOS:  # Excede el tope
        _INTENTOS.pop(next(iter(_INTENTOS)))  # Descarta el registro más antiguo
    return _INTENTOS[clave]  # Fallos acumulados


async def _enviar_a_dlq(redis_client, settings: Settings, stream_key, message_id, fields: dict | None, motivo: str) -> None:  # Mueve un mensaje a la DLQ y lo confirma
    campos = {str(k): str(v) for k, v in (fields or {}).items()}  # Copia los campos originales como texto
    campos["origen_stream"] = str(stream_key)  # De dónde vino
    campos["origen_message_id"] = str(message_id)  # Id original
    campos["motivo"] = motivo[:300]  # Por qué falló (truncado)
    await redis_client.xadd(settings.ordenes_dlq_stream, campos)  # Guarda en la DLQ (si falla, el mensaje sigue pendiente)
    await redis_client.xack(stream_key, settings.consumer_group, message_id)  # Lo confirma para que no quede pendiente
    _INTENTOS.pop(f"{settings.consumer_group}:{message_id}", None)  # Olvida su contador
    logger.error(  # Deja evidencia
        "Mensaje enviado a la DLQ",  # Mensaje
        extra={"extra_fields": {"message_id": str(message_id), "dlq": settings.ordenes_dlq_stream, "motivo": motivo[:300]}},  # Contexto
    )  # Fin del log


async def _procesar_mensaje(  # Procesa un mensaje; True si quedó confirmado (xack)
    redis_client,  # Cliente Redis
    settings: Settings,  # Configuración
    trello: TrelloAdapter,  # Adaptador de Trello
    historial_notificaciones: MutableSequence[dict],  # Historial en memoria
    stream_key,  # Stream de origen
    message_id,  # Id del mensaje
    fields: dict | None,  # Campos del mensaje
) -> bool:  # Resultado
    clave = f"{settings.consumer_group}:{message_id}"  # Clave del contador de fallos
    if not fields:  # Mensaje vacío o ya borrado del stream
        await redis_client.xack(stream_key, settings.consumer_group, message_id)  # Se confirma para que no quede pendiente
        return False  # No cuenta como procesado

    event_type = str(fields.get("event_type", ""))  # Tipo de evento
    trace_id = str(fields.get("trace_id", ""))  # Trace id del productor
    try:  # Decodifica el payload
        raw_payload = fields.get("payload", "{}")  # Payload crudo
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else dict(raw_payload)  # JSON o mapeo
        if not isinstance(payload, dict):  # Debe ser un objeto JSON
            raise ValueError("el payload no es un objeto JSON")  # Se trata como permanente
    except (ValueError, TypeError) as exc:  # JSON roto o tipo inválido: reintentar no sirve
        await _enviar_a_dlq(redis_client, settings, stream_key, message_id, fields, f"payload inválido: {exc}")  # Mensaje "venenoso" -> DLQ
        return False  # No cuenta como procesado

    token = trace_id_var.set(trace_id)  # Correlaciona los logs con el trace del evento
    try:  # Procesamiento real
        card_id = await trello.sincronizar_orden(event_type=event_type, payload=payload)  # Tarjeta de Trello (si aplica)
        notif = construir_notificacion_whatsapp(  # Notificación de WhatsApp
            event_type=event_type,  # Tipo de evento
            payload=payload,  # Datos del evento
            default_phone=settings.whatsapp_default_phone,  # Teléfono de respaldo
        )  # Fin de la construcción
        notif["message_id"] = str(message_id)  # Id del mensaje en el Stream
        notif["trace_id"] = trace_id  # Trace id
        notif["trello_card_id"] = card_id  # Tarjeta asociada
        if not any(n.get("message_id") == str(message_id) for n in historial_notificaciones):  # Evita duplicar si el mensaje se reentrega
            historial_notificaciones.append(notif)  # Guarda en el historial

        await redis_client.xack(stream_key, settings.consumer_group, message_id)  # Confirma: ya no se reentrega
        _INTENTOS.pop(clave, None)  # Olvida su contador de fallos
        return True  # Procesado
    except Exception as exc:  # Fallo (Trello caído, circuito abierto, Redis...)
        intentos = _contar_intento(clave)  # Suma el fallo
        if intentos >= settings.consumer_max_entregas:  # Demasiados fallos
            await _enviar_a_dlq(redis_client, settings, stream_key, message_id, fields, f"{intentos} intentos fallidos: {type(exc).__name__}")  # Se aparta en la DLQ
        else:  # Aún quedan intentos
            logger.warning(  # Se reintentará en el próximo ciclo (sigue pendiente)
                "Fallo procesando mensaje; quedará pendiente para reintento",  # Mensaje
                extra={"extra_fields": {"message_id": str(message_id), "intentos": intentos, "error": str(exc)[:200]}},  # Contexto
            )  # Fin del log
        return False  # No cuenta como procesado
    finally:  # Siempre
        trace_id_var.reset(token)  # Restaura el contexto


async def procesar_lote_stream(  # Lee y procesa un lote; devuelve cuántos mensajes se procesaron
    redis_client,  # Cliente Redis (o None)
    settings: Settings,  # Configuración
    trello: TrelloAdapter,  # Adaptador de Trello
    historial_notificaciones: MutableSequence[dict],  # Historial en memoria
    count: int = 20,  # Máximo de mensajes por lectura
    lock: asyncio.Lock | None = None,  # Candado compartido entre el worker y /stream/poll
) -> int:  # Número de mensajes procesados
    if redis_client is None:  # Sin Redis no hay nada que leer
        return 0  # Nada que hacer

    async with (lock or contextlib.nullcontext()):  # Un solo procesamiento a la vez evita duplicados entre worker y endpoint
        await asegurar_grupo_consumidor(redis_client, settings.ordenes_stream, settings.consumer_group)  # El grupo existe (también tras un reinicio/flush de Redis)
        procesados = 0  # Contador de éxitos
        for desde in ("0", ">"):  # Primero los pendientes propios ("0"), luego los nuevos (">")
            mensajes = await redis_client.xreadgroup(  # Lee del grupo
                groupname=settings.consumer_group,  # Grupo
                consumername=settings.consumer_name,  # Consumidor
                streams={settings.ordenes_stream: desde},  # Desde dónde leer
                count=count,  # Tamaño de lote
                block=None,  # No bloquea
            )  # Fin de xreadgroup
            for stream_key, entradas in mensajes or []:  # Un elemento por stream
                for message_id, fields in entradas:  # Cada mensaje del lote
                    if await _procesar_mensaje(redis_client, settings, trello, historial_notificaciones, stream_key, message_id, fields):  # Un mensaje malo no aborta el resto
                        procesados += 1  # Cuenta el éxito
        return procesados  # Total procesado


async def ejecutar_consumidor_stream(  # Bucle de fondo que consume el Stream periódicamente
    redis_client,  # Cliente Redis
    settings: Settings,  # Configuración
    trello: TrelloAdapter,  # Adaptador de Trello
    historial_notificaciones: MutableSequence[dict],  # Historial en memoria
    stop_event: asyncio.Event,  # Señal de apagado ordenado
    lock: asyncio.Lock | None = None,  # Candado compartido con /stream/poll
) -> None:  # Corre hasta que stop_event se active
    logger.info(  # Log de arranque
        "Consumidor Redis Stream iniciado",  # Mensaje
        extra={"extra_fields": {"stream": settings.ordenes_stream, "group": settings.consumer_group}},  # Parámetros efectivos
    )  # Fin del log
    while not stop_event.is_set():  # Repite mientras no se pida parar
        try:  # Un ciclo de consumo
            await procesar_lote_stream(  # Procesa un lote
                redis_client=redis_client,  # Cliente Redis
                settings=settings,  # Configuración
                trello=trello,  # Trello
                historial_notificaciones=historial_notificaciones,  # Historial
                lock=lock,  # Candado compartido
            )  # Fin de la llamada
        except Exception as exc:  # Un error (Redis caído...) no debe matar el consumidor
            logger.error("Error en ciclo consumidor Redis Stream", extra={"extra_fields": {"error": str(exc)}})  # Se registra y se reintenta

        try:  # Espera hasta el próximo ciclo
            await asyncio.wait_for(stop_event.wait(), timeout=settings.poll_interval_seconds)  # Se interrumpe antes si llega la señal de parada
        except asyncio.TimeoutError:  # Venció el intervalo sin señal de parada
            continue  # Siguiente ciclo
