"""Logs estructurados (JSON) con trace_id/span_id de OpenTelemetry."""

import json  # Serializa cada log como JSON
import logging  # Logging estándar
import sys  # stdout como destino
from datetime import datetime, timezone  # Marca de tiempo UTC

from opentelemetry import trace  # Para leer el span activo

# Atributos estándar de LogRecord: lo que NO esté aquí se considera "extra".
_ESTANDAR = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}  # Nombres reservados del LogRecord


class TraceContextFilter(logging.Filter):  # Filtro que añade trace_id/span_id
    """Inyecta trace_id y span_id del span activo en cada registro."""

    def filter(self, record: logging.LogRecord) -> bool:  # Se ejecuta por cada log
        ctx = trace.get_current_span().get_span_context()  # Contexto del span activo
        if ctx.is_valid:  # Hay span real
            record.trace_id = format(ctx.trace_id, "032x")  # 32 hex
            record.span_id = format(ctx.span_id, "016x")  # 16 hex
        else:  # Sin span
            record.trace_id = "-"  # Marcador vacío
            record.span_id = "-"  # Marcador vacío
        return True  # Nunca descarta logs


class JsonFormatter(logging.Formatter):  # Formateador JSON
    def __init__(self, service: str) -> None:  # Recibe el nombre del servicio
        super().__init__()  # Inicializa la base
        self._service = service  # Lo guarda

    def format(self, record: logging.LogRecord) -> str:  # Registro -> línea JSON
        payload = {  # Campos base
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),  # Hora ISO con ms
            "level": record.levelname,  # Nivel
            "service": self._service,  # Servicio
            "logger": record.name,  # Logger
            "msg": record.getMessage(),  # Mensaje
            "trace_id": getattr(record, "trace_id", "-"),  # Trace id
            "span_id": getattr(record, "span_id", "-"),  # Span id
        }  # Fin del payload base
        for clave, valor in record.__dict__.items():  # Recorre atributos del registro
            if clave not in _ESTANDAR and clave not in payload:  # Solo los "extra" propios
                payload[clave] = valor  # Se añaden al JSON
        if record.exc_info:  # Si hay excepción
            payload["exc"] = self.formatException(record.exc_info)  # Traceback como texto
        return json.dumps(payload, ensure_ascii=False, default=str)  # Una línea JSON


def configure_logging(service: str, level: str = "INFO") -> None:  # Configura el root logger
    handler = logging.StreamHandler(sys.stdout)  # Escribe en stdout
    handler.setFormatter(JsonFormatter(service))  # Formato JSON
    handler.addFilter(TraceContextFilter())  # Añade trace_id/span_id

    root = logging.getLogger()  # Logger raíz
    root.handlers = [handler]  # Reemplaza handlers previos
    root.setLevel(level.upper())  # Nivel configurado

    # Uvicorn escribe por el mismo handler JSON; el access log lo hace nuestro middleware.
    for nombre in ("uvicorn", "uvicorn.error", "uvicorn.access"):  # Loggers de uvicorn
        lg = logging.getLogger(nombre)  # Logger concreto
        lg.handlers = []  # Sin handlers propios
        lg.propagate = True  # Suben al root (formato JSON)
    logging.getLogger("uvicorn.access").disabled = True  # Access log de uvicorn apagado (lo hace el middleware)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx solo advertencias
