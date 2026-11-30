"""Contratos HTTP (Pydantic v2)."""

import uuid  # Tipo UUID
from datetime import datetime  # Tipo fecha/hora
from decimal import Decimal  # Dinero exacto
from typing import Literal  # Literal: valores fijos permitidos

from pydantic import BaseModel, ConfigDict, Field  # Modelos y restricciones

from .acl.puerto import ModoPasarela  # Enum de modos del simulador


class PagoCrear(BaseModel):  # Cuerpo de POST /payments
    model_config = ConfigDict(extra="forbid")  # Campos desconocidos -> 422

    orden_id: uuid.UUID  # Orden a pagar
    monto_cop: Decimal = Field(gt=0, max_digits=14, decimal_places=2)  # > 0 y cabe en Numeric(14,2)
    moneda: Literal["COP"] = "COP"  # Solo pesos colombianos
    descripcion: str | None = Field(default=None, max_length=200)  # Texto opcional para la pasarela


class PagoOut(BaseModel):  # Pago devuelto por la API
    model_config = ConfigDict(from_attributes=True)  # Se construye desde objetos ORM

    id: uuid.UUID  # Id del pago
    orden_id: uuid.UUID  # Orden
    usuario_id: str | None  # Pagador
    estado: str  # Estado
    monto_cop: Decimal  # Monto
    moneda: str  # Moneda
    modo_pasarela: str  # Modo de la pasarela
    referencia_externa: str | None  # Id externo
    motivo_rechazo: str | None  # Motivo de rechazo
    trace_id: str | None  # Trace id
    creado_en: datetime  # Creación


class ReembolsoCrear(BaseModel):  # Cuerpo de POST /payments/{id}/refunds
    model_config = ConfigDict(extra="forbid")  # Rechaza campos desconocidos

    # None = reembolso del saldo restante
    monto_cop: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)  # Monto parcial o None = todo el saldo
    motivo: str = Field(min_length=3, max_length=200)  # Motivo obligatorio


class ReembolsoOut(BaseModel):  # Reembolso devuelto por la API
    model_config = ConfigDict(from_attributes=True)  # Desde ORM

    id: uuid.UUID  # Id del reembolso
    pago_id: uuid.UUID  # Pago asociado
    monto_cop: Decimal  # Monto
    motivo: str  # Motivo
    estado: str  # COMPLETADO | FALLIDO
    referencia_externa: str | None  # Id externo
    motivo_fallo: str | None  # Motivo de fallo
    trace_id: str | None  # Trace id
    creado_en: datetime  # Creación


class ConfigPasarelaIn(BaseModel):  # Cuerpo de PUT /admin/pasarela
    model_config = ConfigDict(extra="forbid")  # Rechaza campos desconocidos

    modo: ModoPasarela | None = None  # Nuevo modo (opcional)
    latencia_lenta_ms: int | None = Field(default=None, ge=0, le=60_000)  # Latencia del modo LENTO
    fallos_transitorios: int | None = Field(default=None, ge=0, le=1_000)  # Nº de 503 por referencia


class ErrorOut(BaseModel):  # Formato uniforme de error
    codigo: str  # Código estable para máquinas
    mensaje: str  # Mensaje para personas
    detalle: dict = Field(default_factory=dict)  # Datos adicionales
