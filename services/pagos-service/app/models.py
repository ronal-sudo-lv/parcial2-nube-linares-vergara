"""Modelos SQLAlchemy 2.0 (async) del esquema `pagos_schema`.

Garantías de consistencia en PostgreSQL (segunda línea de defensa tras Redis):
  * UNIQUE(idempotency_key) en pagos y reembolsos -> un cobro por llave.
  * UNIQUE parcial (orden_id) WHERE estado='APROBADO' -> una orden no se cobra
    dos veces aunque lleguen dos Idempotency-Key distintas.
"""

import uuid  # Identificadores únicos
from datetime import datetime, timezone  # Fechas con zona horaria UTC
from decimal import Decimal  # Dinero exacto

from sqlalchemy import Boolean
from sqlalchemy import (  # Tipos y constraints de SQLAlchemy
    CheckConstraint,  # CHECK a nivel de BD
    DateTime,  # Fecha/hora
    ForeignKey,  # Clave foránea
    Index,  # Índice (aquí, único parcial)
    MetaData,  # Catálogo de tablas
    Numeric,  # Número decimal exacto
    String,  # Texto con longitud
    UniqueConstraint,  # Restricción UNIQUE
    Uuid,  # UUID nativo
    text,  # SQL literal para el WHERE parcial
)  # Fin de imports de sqlalchemy
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column  # Mapeo declarativo tipado

from .config import get_settings  # Para conocer el esquema al importar

_ESQUEMA = get_settings().esquema  # Esquema efectivo (None en tests con SQLite)


class Base(DeclarativeBase):  # Base de todos los modelos
    metadata = MetaData(schema=_ESQUEMA)  # Todas las tablas viven en el esquema propio


def _ahora() -> datetime:  # Fecha/hora actual UTC
    return datetime.now(timezone.utc)  # Datetime con zona horaria


ESTADOS_PAGO = ("APROBADO", "RECHAZADO", "REEMBOLSADO")  # Estados válidos de un pago
ESTADOS_REEMBOLSO = ("COMPLETADO", "FALLIDO")  # Estados válidos de un reembolso
MODOS_PASARELA = ("NORMAL", "LENTO", "FALLO_TRANSITORIO", "RECHAZO")  # Modos del simulador

_FK_PAGO = f"{_ESQUEMA}.pagos.id" if _ESQUEMA else "pagos.id"  # Destino de la FK, con esquema si existe


class Pago(Base):  # Tabla pagos: un intento de cobro
    __tablename__ = "pagos"  # Nombre físico

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)  # PK UUID
    orden_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)  # Orden que se paga (sin FK: otro servicio)
    usuario_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)  # Quién pagó (sub del JWT)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)  # Llave de idempotencia (única)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA-256 del cuerpo, para detectar reutilización de llave
    monto_cop: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # Monto en pesos
    moneda: Mapped[str] = mapped_column(String(3), nullable=False, default="COP")  # Moneda
    modo_pasarela: Mapped[str] = mapped_column(String(20), nullable=False, default="NORMAL")  # Modo con que respondió la pasarela
    estado: Mapped[str] = mapped_column(String(20), nullable=False)  # APROBADO | RECHAZADO | REEMBOLSADO
    referencia_externa: Mapped[str | None] = mapped_column(String(100), nullable=True)  # transaction_id de la pasarela
    motivo_rechazo: Mapped[str | None] = mapped_column(String(200), nullable=True)  # Código de rechazo
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # Trace de Jaeger de la operación
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_ahora)  # Creación
    actualizado_en: Mapped[datetime] = mapped_column(  # Última modificación
        DateTime(timezone=True), nullable=False, default=_ahora, onupdate=_ahora  # Se refresca en cada UPDATE
    )  # Fin de la columna

    __table_args__ = (  # Constraints e índices de la tabla
        UniqueConstraint("idempotency_key", name="uq_pagos_idempotency_key"),  # Un pago por llave
        Index(  # Único parcial: una sola fila APROBADA por orden
            "uq_pagos_orden_aprobado",  # Nombre del índice
            "orden_id",  # Columna
            unique=True,  # Único
            postgresql_where=text("estado = 'APROBADO'"),  # Condición parcial en PostgreSQL
            sqlite_where=text("estado = 'APROBADO'"),  # Misma condición en SQLite (tests)
        ),  # Fin del Index
        CheckConstraint("monto_cop > 0", name="ck_pagos_monto_positivo"),  # Monto positivo
        CheckConstraint(  # Estado restringido
            "estado IN ('APROBADO','RECHAZADO','REEMBOLSADO')", name="ck_pagos_estado"  # Valores permitidos
        ),  # Fin del check de estado
        CheckConstraint(  # Modo restringido
            "modo_pasarela IN ('NORMAL','LENTO','FALLO_TRANSITORIO','RECHAZO')",  # Valores permitidos
            name="ck_pagos_modo_pasarela",  # Nombre del check
        ),  # Fin del check de modo
    )  # Fin de __table_args__


class Reembolso(Base):  # Tabla reembolsos: devolución total o parcial de un pago
    __tablename__ = "reembolsos"  # Nombre físico

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)  # PK UUID
    pago_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey(_FK_PAGO), nullable=False, index=True)  # Pago reembolsado
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)  # Llave de idempotencia (única)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # Hash del cuerpo
    monto_cop: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # Monto devuelto
    motivo: Mapped[str] = mapped_column(String(200), nullable=False)  # Razón del reembolso
    estado: Mapped[str] = mapped_column(String(20), nullable=False)  # COMPLETADO | FALLIDO
    referencia_externa: Mapped[str | None] = mapped_column(String(100), nullable=True)  # refund_id de la pasarela
    motivo_fallo: Mapped[str | None] = mapped_column(String(200), nullable=True)  # Código de fallo
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # Trace de Jaeger
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_ahora)  # Creación

    __table_args__ = (  # Constraints de la tabla
        UniqueConstraint("idempotency_key", name="uq_reembolsos_idempotency_key"),  # Un reembolso por llave
        CheckConstraint("monto_cop > 0", name="ck_reembolsos_monto_positivo"),  # Monto positivo
        CheckConstraint("estado IN ('COMPLETADO','FALLIDO')", name="ck_reembolsos_estado"),  # Estados válidos
    )  # Fin de __table_args__


ESTADOS_SESION = ("CREADA", "APROBADA", "RECHAZADA")


class CheckoutSession(Base):
    """Intento de pago iniciado desde la tienda web (una fila por referencia única)."""

    __tablename__ = "checkout_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    orden_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    usuario_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    referencia: Mapped[str] = mapped_column(String(64), nullable=False)  # Referencia única enviada a la pasarela
    proveedor: Mapped[str] = mapped_column(String(20), nullable=False)
    monto_cop: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    estado: Mapped[str] = mapped_column(String(20), nullable=False, default="CREADA")
    transaccion_externa: Mapped[str | None] = mapped_column(String(100), nullable=True)
    motivo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    pago_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    evento_publicado: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # False = falta publicar en el stream (mini-outbox)
    checkout_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_ahora)
    actualizado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_ahora, onupdate=_ahora)

    __table_args__ = (
        UniqueConstraint("referencia", name="uq_checkout_sessions_referencia"),
        CheckConstraint("monto_cop > 0", name="ck_checkout_sessions_monto_positivo"),
        CheckConstraint("estado IN ('CREADA','APROBADA','RECHAZADA')", name="ck_checkout_sessions_estado"),
    )
