"""OpenTelemetry de notificaciones-ops-service: trazas OTLP/HTTP hacia Jaeger sin el 404 de ruta."""
import logging  # logging: informa si la telemetría quedó activa o deshabilitada
from fastapi import FastAPI  # Tipo de la app que se instrumenta
from opentelemetry import trace  # API global de trazas
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # Exporter OTLP sobre HTTP/protobuf
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # Un span por petición HTTP entrante
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor  # Un span por llamada httpx (Trello)
from opentelemetry.instrumentation.redis import RedisInstrumentor  # Un span por comando Redis
from opentelemetry.sdk.resources import Resource  # Atributos que identifican al servicio en Jaeger
from opentelemetry.sdk.trace import TracerProvider  # Proveedor de trazas del SDK
from opentelemetry.sdk.trace.export import BatchSpanProcessor  # Envía spans en lotes y en segundo plano

from app.config import Settings  # Configuración (endpoint, nombre, interruptor)

logger = logging.getLogger(__name__)  # Logger del módulo
SUFIJO_TRAZAS_OTLP = "/v1/traces"  # Ruta OTLP/HTTP que Jaeger expone para recibir trazas


def normalizar_endpoint_otlp(endpoint: str) -> str:  # Convierte una URL base en la URL completa de trazas
    base = endpoint.strip().rstrip("/")  # Quita espacios y barras finales
    if base.endswith(SUFIJO_TRAZAS_OTLP):  # Si ya trae la ruta no se duplica
        return base  # Tal cual
    return f"{base}{SUFIJO_TRAZAS_OTLP}"  # Añade /v1/traces: sin esto el exporter hace POST a "/" y Jaeger responde 404


def configurar_telemetria(app: FastAPI, settings: Settings) -> TracerProvider | None:  # Activa trazas; devuelve el provider o None
    if not settings.otel_enabled:  # OTEL_ENABLED=false
        logger.info("OpenTelemetry deshabilitado")  # Constancia
        return None  # No se instrumenta nada

    resource = Resource.create({"service.name": settings.service_name})  # Identidad del servicio en Jaeger
    provider = TracerProvider(resource=resource)  # Proveedor propio de este servicio
    if settings.otel_exporter_otlp_endpoint:  # Solo se exporta si hay endpoint
        exporter = OTLPSpanExporter(endpoint=normalizar_endpoint_otlp(settings.otel_exporter_otlp_endpoint), timeout=5)  # URL completa; timeout 5 s
        provider.add_span_processor(BatchSpanProcessor(exporter))  # Cola en segundo plano que envía por lotes
    trace.set_tracer_provider(provider)  # Registra el provider como global (solo el primero cuenta en el proceso)

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health")  # Spans por petición; /health excluido
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)  # Spans por llamada saliente a Trello
    RedisInstrumentor().instrument(tracer_provider=provider)  # Spans por comando Redis
    return provider  # El llamador hace shutdown() al apagar para vaciar el lote
