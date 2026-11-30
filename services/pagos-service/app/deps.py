"""Dependencias FastAPI compartidas por los routers."""

import re  # Expresiones regulares

from fastapi import Request  # Petición

from .errors import IdempotencyKeyInvalidaError  # Error 400 de llave inválida
from .service import PagoService  # Servicio de pagos

_PATRON_KEY = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")  # 8-128 caracteres: letras, dígitos, . _ : -


def obtener_servicio(request: Request) -> PagoService:  # Entrega el servicio de la app
    return request.app.state.servicio  # Creado en create_app


def validar_idempotency_key(valor: str | None) -> str:  # Valida la cabecera Idempotency-Key
    if valor is None or not _PATRON_KEY.match(valor):  # Ausente o con formato inválido
        raise IdempotencyKeyInvalidaError()  # 400
    return valor  # Llave válida
