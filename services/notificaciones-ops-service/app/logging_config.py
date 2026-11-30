import contextvars  # contextvars: variable ligada al contexto asíncrono (cada petición/mensaje ve su valor)
import json  # json: serializa cada log como una línea JSON
import logging  # logging: infraestructura estándar de logs
from datetime import datetime, timezone  # Marca de tiempo UTC de cada log

trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="")  # Trace id en curso; "" si no hay


class JsonTraceFormatter(logging.Formatter):  # Formateador que emite logs JSON con trace_id
    def format(self, record: logging.LogRecord) -> str:  # Recibe el registro; devuelve la línea final
        payload: dict[str, object] = {  # Campos base de cada log
            "timestamp": datetime.now(timezone.utc).isoformat(),  # Hora ISO-8601 UTC
            "level": record.levelname,  # INFO, WARNING, ERROR...
            "logger": record.name,  # Módulo que emitió el log
            "message": record.getMessage(),  # Mensaje con argumentos aplicados
            "trace_id": getattr(record, "trace_id", None) or trace_id_var.get() or None,  # Prioridad: explícito > contextvar > null
        }  # Fin del payload base
        if hasattr(record, "extra_fields") and isinstance(record.extra_fields, dict):  # Campos estructurados vía extra={"extra_fields": {...}}
            payload.update(record.extra_fields)  # Se fusionan en el JSON
        if record.exc_info:  # Si el log trae una excepción
            payload["exception"] = self.formatException(record.exc_info)  # Traceback como texto
        return json.dumps(payload, ensure_ascii=False, default=str)  # Una línea JSON; default=str serializa tipos raros


def configure_logging(level_name: str) -> None:  # Configura el root logger con el formato JSON
    root = logging.getLogger()  # Logger raíz
    root.handlers.clear()  # Quita handlers previos (evita duplicados al recrear la app)
    root.setLevel(getattr(logging, level_name.upper(), logging.INFO))  # Nivel pedido; si es inválido usa INFO

    handler = logging.StreamHandler()  # Escribe en stderr (lo recoge Docker)
    handler.setFormatter(JsonTraceFormatter())  # Aplica el formato JSON
    root.addHandler(handler)  # Activa el handler

    for noisy in ("uvicorn.access", "httpx", "httpcore"):  # Loggers muy verbosos
        logging.getLogger(noisy).setLevel(logging.WARNING)  # Solo advertencias o peores
