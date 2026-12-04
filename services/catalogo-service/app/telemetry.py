"""OpenTelemetry de catalogo-service: exporta trazas OTLP/HTTP a Jaeger sin el 404 de ruta."""
import logging  # logging: informa si la telemetría quedó activa o deshabilitada
from fastapi import FastAPI  # FastAPI: tipo de la app que se instrumenta
from opentelemetry import trace  # API global de trazas (registro del TracerProvider)
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # Exporter OTLP sobre HTTP/protobuf
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # Crea un span por petición HTTP entrante
from opentelemetry.instrumentation.redis import RedisInstrumentor  # Crea un span por comando Redis
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor  # Crea un span por consulta SQL
from opentelemetry.sdk.resources import Resource  # Atributos que identifican al servicio en Jaeger
from opentelemetry.sdk.trace import TracerProvider  # Proveedor de trazas del SDK
from opentelemetry.sdk.trace.export import BatchSpanProcessor  # Envía spans en lotes y en segundo plano
from sqlalchemy.ext.asyncio import AsyncEngine  # Tipo del engine que se instrumenta

from app.config import Settings  # Configuración (endpoint, nombre del servicio, interruptor)

logger = logging.getLogger(__name__)  # Logger del módulo
SUFIJO_TRAZAS_OTLP = "/v1/traces"  # Ruta que Jaeger/OTLP-HTTP expone para recibir trazas


def normalizar_endpoint_otlp(endpoint: str) -> str:  # Convierte una URL base en la URL completa de trazas
    base = endpoint.strip().rstrip("/")  # Quita espacios y barras finales: "http://jaeger:4318/" -> "http://jaeger:4318"
    if base.endswith(SUFIJO_TRAZAS_OTLP):  # Si ya incluye la ruta completa no se duplica
        return base  # Devuelve tal cual
    return f"{base}{SUFIJO_TRAZAS_OTLP}"  # Añade /v1/traces: sin esto el exporter hace POST a "/" y Jaeger responde 404


def configurar_telemetria(app: FastAPI, settings: Settings, db_engine: AsyncEngine) -> TracerProvider | None:  # Activa trazas; devuelve el provider (o None si está apagada)
    if not settings.otel_enabled:  # Interruptor OTEL_ENABLED=false
        logger.info("OpenTelemetry deshabilitado")  # Deja constancia
        return None  # No se instrumenta nada

    resource = Resource.create({"service.name": settings.service_name})  # Identidad del servicio que verá Jaeger
    provider = TracerProvider(resource=resource)  # Proveedor propio de este servicio
    if settings.otel_exporter_otlp_endpoint:  # Solo se exporta si hay endpoint configurado
        exporter = OTLPSpanExporter(endpoint=normalizar_endpoint_otlp(settings.otel_exporter_otlp_endpoint), timeout=5)  # Endpoint completo; timeout 5 s para no colgar el lote
        provider.add_span_processor(BatchSpanProcessor(exporter))  # Cola en segundo plano que envía spans por lotes
    trace.set_tracer_provider(provider)  # Registra el provider como global (solo el primero cuenta en el proceso)

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health")  # Spans por petición; /health excluido para no inundar Jaeger
    SQLAlchemyInstrumentor().instrument(engine=db_engine.sync_engine, tracer_provider=provider)  # Spans por consulta SQL sobre el engine síncrono subyacente
    RedisInstrumentor().instrument(tracer_provider=provider)  # Spans por comando Redis (XADD, PING, ...)
    return provider  # El llamador lo guarda para hacer shutdown() y vaciar el lote al apagar
