"""OpenTelemetry: trazas OTLP -> Jaeger y propagación de contexto W3C (traceparent)."""

import logging  # logging: informa del estado de la telemetría

from fastapi import FastAPI  # Tipo de la app a instrumentar
from opentelemetry import trace  # API global de trazas
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # Exporter OTLP/HTTP
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # Span por petición entrante
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor  # Span + traceparent en llamadas httpx
from opentelemetry.instrumentation.redis import RedisInstrumentor  # Span por comando Redis
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor  # Span por consulta SQL
from opentelemetry.propagate import set_global_textmap  # Define el propagador global
from opentelemetry.propagators.composite import CompositePropagator  # Combina varios propagadores
from opentelemetry.sdk.resources import Resource  # Identidad del servicio
from opentelemetry.sdk.trace import TracerProvider  # Proveedor de trazas del SDK
from opentelemetry.sdk.trace.export import BatchSpanProcessor  # Envío por lotes en segundo plano
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator  # Propagador W3C traceparent
from opentelemetry.baggage.propagation import W3CBaggagePropagator  # Propagador W3C baggage
from sqlalchemy.ext.asyncio import AsyncEngine  # Tipo del engine

from . import __version__  # Versión del servicio
from .config import Settings  # Configuración

logger = logging.getLogger(__name__)  # Logger del módulo
SUFIJO_TRAZAS_OTLP = "/v1/traces"  # Ruta OTLP/HTTP de trazas


def normalizar_endpoint_otlp(endpoint: str) -> str:  # URL base -> URL completa de trazas
    base = endpoint.strip().rstrip("/")  # Quita espacios y barras finales
    if base.endswith(SUFIJO_TRAZAS_OTLP):  # Si ya trae la ruta no se duplica (evitaría /v1/traces/v1/traces -> 404)
        return base  # Tal cual
    return f"{base}{SUFIJO_TRAZAS_OTLP}"  # Añade /v1/traces


def setup_telemetry(app: FastAPI, settings: Settings, engine: AsyncEngine) -> TracerProvider | None:  # Activa trazas; devuelve el provider o None
    """Configura el TracerProvider e instrumenta FastAPI, httpx, SQLAlchemy y Redis.

    - FastAPI: extrae `traceparent` entrante (el BFF) y crea el span servidor.
    - httpx: inyecta `traceparent` en la llamada a la pasarela.
    - SQLAlchemy / Redis: spans hijos por consulta y comando.
    """
    if not settings.otel_enabled:  # OTEL_ENABLED=false
        logger.info("otel_deshabilitado")  # Constancia
        return None  # Sin instrumentación

    resource = Resource.create(  # Atributos del servicio
        {  # Abre el diccionario de atributos
            "service.name": settings.service_name,  # Nombre que aparece en Jaeger
            "service.version": __version__,  # Versión
            "deployment.environment": settings.environment,  # Entorno
        }  # Cierra el diccionario de atributos
    )  # Fin de Resource
    provider = TracerProvider(resource=resource)  # Proveedor propio
    exporter = OTLPSpanExporter(  # Exporter hacia Jaeger
        endpoint=normalizar_endpoint_otlp(settings.otel_exporter_otlp_endpoint),  # URL completa: sin la ruta Jaeger respondería 404
        timeout=5,  # Timeout por exportación
    )  # Fin del exporter
    provider.add_span_processor(  # Registra el procesador de spans
        BatchSpanProcessor(exporter, max_queue_size=1024, schedule_delay_millis=2000)  # Lotes cada 2 s, cola de 1024
    )  # Fin de add_span_processor
    trace.set_tracer_provider(provider)  # Provider global
    set_global_textmap(  # Propagador global
        CompositePropagator([TraceContextTextMapPropagator(), W3CBaggagePropagator()])  # traceparent + baggage
    )  # Fin de set_global_textmap

    FastAPIInstrumentor.instrument_app(app, excluded_urls="health")  # Spans por petición; /health y /health/ready excluidos
    HTTPXClientInstrumentor().instrument()  # Instrumenta httpx (llamadas a la pasarela)
    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)  # Instrumenta el engine síncrono subyacente
    RedisInstrumentor().instrument()  # Instrumenta redis-py
    logger.info("otel_habilitado", extra={"otlp": settings.otel_exporter_otlp_endpoint})  # Constancia con el endpoint base
    return provider  # El llamador hace shutdown() al apagar para vaciar el lote
