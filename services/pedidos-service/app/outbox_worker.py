import asyncio  # asyncio: Event de parada y wait_for del ciclo del worker
import json  # json: serializa el payload del evento para el Stream
import logging  # logging: trazas del worker
from datetime import datetime, timezone  # Marca de publicación en UTC
from sqlalchemy import select  # select: construye la consulta de eventos pendientes
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker  # Tipos de sesión/fábrica

from app.config import Settings  # Configuración del worker
from app.logging_config import trace_id_var  # Contextvar para correlacionar logs con el trace del evento
from app.models import OutboxEvent  # Modelo de la tabla outbox_events

logger = logging.getLogger(__name__)  # Logger del módulo


async def publicar_eventos_pendientes(  # Lee eventos no publicados y los envía al Redis Stream; devuelve cuántos publicó
    session_factory: async_sessionmaker[AsyncSession],  # Fábrica para abrir su propia sesión
    redis_client,  # Cliente Redis asíncrono (o None)
    stream_name: str,  # Stream destino, p. ej. "stream:ordenes"
    batch_size: int = 50,  # Máximo de eventos por llamada
) -> int:  # Número de eventos publicados
    if redis_client is None:  # Sin Redis no se puede publicar
        return 0  # Nada que hacer

    async with session_factory() as session:  # Sesión propia (independiente de la del request)
        stmt = (  # Consulta de pendientes
            select(OutboxEvent)  # Filas de outbox_events
            .where(OutboxEvent.published.is_(False))  # Solo las no publicadas
            .order_by(OutboxEvent.created_at.asc())  # Más antiguas primero (preserva el orden de creación)
            .limit(batch_size)  # Tamaño de lote
            .with_for_update(skip_locked=True)  # Bloquea las filas del lote; otro publicador concurrente (worker vs /outbox/flush) las salta y no duplica eventos
        )  # Fin de la consulta
        result = await session.execute(stmt)  # Ejecuta la consulta (abre transacción)
        eventos = list(result.scalars().all())  # Materializa los objetos OutboxEvent
        if not eventos:  # Nada pendiente
            return 0  # Termina (la sesión hace rollback al cerrar y libera locks)

        publicados = 0  # Contador de éxitos
        for evento in eventos:  # Procesa uno a uno
            trace_id = str(evento.payload.get("trace_id") or "")  # Trace id guardado al crear el evento
            token = trace_id_var.set(trace_id)  # Lo fija en el contexto para que los logs salgan correlacionados
            try:  # Publicación del evento
                stream_fields = {  # Campos del mensaje en el Stream (todos texto)
                    "event_id": str(evento.id),  # Id único del evento (permite deduplicar al consumir)
                    "aggregate_id": str(evento.aggregate_id),  # Id de la orden
                    "event_type": evento.event_type,  # Tipo de evento
                    "trace_id": trace_id,  # Para continuar la traza en el consumidor
                    "payload": json.dumps(evento.payload, ensure_ascii=False, default=str),  # Cuerpo completo como JSON
                }  # Fin de campos
                await redis_client.xadd(stream_name, stream_fields)  # XADD: agrega el mensaje al Stream
                evento.published = True  # Marca como publicado (se persiste en el commit)
                evento.published_at = datetime.now(timezone.utc)  # Registra cuándo
                evento.error_detail = None  # Limpia errores previos
                publicados += 1  # Cuenta el éxito
            except Exception as exc:  # Cualquier fallo de Redis para este evento
                evento.error_detail = str(exc)[:500]  # Guarda el motivo (truncado a 500 caracteres)
                logger.warning(  # Deja constancia sin detener el lote
                    "Fallo publicando evento Outbox en Redis Stream",  # Mensaje
                    extra={"extra_fields": {"event_id": str(evento.id), "stream": stream_name, "error": str(exc)}},  # Contexto estructurado
                )  # Fin del log
            finally:  # Siempre se restaura el contexto
                trace_id_var.reset(token)  # Evita filtrar el trace_id al siguiente evento

        await session.commit()  # Persiste published/published_at/error_detail y libera los locks de fila
        return publicados  # Informa cuántos se publicaron


async def ejecutar_worker_outbox(  # Bucle de fondo que publica eventos periódicamente
    session_factory: async_sessionmaker[AsyncSession],  # Fábrica de sesiones
    redis_client,  # Cliente Redis
    settings: Settings,  # Intervalo, lote y nombre del stream
    stop_event: asyncio.Event,  # Señal de apagado ordenado
) -> None:  # Corre hasta que stop_event se active
    logger.info(  # Log de arranque
        "Worker de Transactional Outbox iniciado",  # Mensaje
        extra={"extra_fields": {"stream": settings.outbox_stream, "interval": settings.outbox_poll_interval_seconds}},  # Parámetros efectivos
    )  # Fin del log
    while not stop_event.is_set():  # Repite mientras no se pida parar
        try:  # Un ciclo de publicación
            await publicar_eventos_pendientes(  # Publica el lote pendiente
                session_factory=session_factory,  # Fábrica de sesiones
                redis_client=redis_client,  # Cliente Redis
                stream_name=settings.outbox_stream,  # Stream destino
                batch_size=settings.outbox_batch_size,  # Tamaño de lote
            )  # Fin de la llamada
        except Exception as exc:  # Un error (BD caída, tabla ausente...) no debe matar el worker
            logger.error("Error inesperado en ciclo del worker Outbox", extra={"extra_fields": {"error": str(exc)}})  # Se registra y se reintenta

        try:  # Espera hasta el próximo ciclo
            await asyncio.wait_for(stop_event.wait(), timeout=settings.outbox_poll_interval_seconds)  # Se interrumpe antes si llega la señal de parada
        except asyncio.TimeoutError:  # Venció el intervalo sin señal de parada
            continue  # Siguiente ciclo
