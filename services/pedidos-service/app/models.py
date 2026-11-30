from datetime import datetime, timezone  # datetime: tipo de fecha/hora; timezone: para trabajar siempre en UTC
from decimal import Decimal  # Decimal: tipo exacto para dinero (evita errores de coma flotante)
from enum import Enum  # Enum: base para el catálogo cerrado de estados de la orden
import uuid  # uuid: genera identificadores únicos para las filas
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, Uuid  # Tipos de columna SQL que se usan abajo
from sqlalchemy.dialects.postgresql import JSONB  # JSONB: JSON binario indexable propio de PostgreSQL
from sqlalchemy.orm import Mapped, mapped_column, relationship  # Mapped/mapped_column: columnas tipadas; relationship: vínculo entre tablas
from sqlalchemy.types import JSON  # JSON genérico (lo usa SQLite en tests)

from app.database import Base  # Base declarativa con el esquema pedidos_schema ya configurado

JsonPayload = JSON().with_variant(JSONB, "postgresql")  # JSON en general, pero JSONB cuando el dialecto es PostgreSQL


class EstadoOrden(str, Enum):  # Estados posibles de una orden (hereda de str para serializarse como texto)
    PENDIENTE_PAGO = "PENDIENTE_PAGO"  # Recién creada, esperando el cobro
    PAGADA = "PAGADA"  # Cobro confirmado
    EN_ALISTAMIENTO = "EN_ALISTAMIENTO"  # Se está preparando el pedido
    ENVIADA = "ENVIADA"  # Despachada al cliente (estado final)
    CANCELADA = "CANCELADA"  # Anulada (estado final)


TRANSICIONES_PERMITIDAS: dict[EstadoOrden, set[EstadoOrden]] = {  # Máquina de estados: desde cada estado, a cuáles se puede pasar
    EstadoOrden.PENDIENTE_PAGO: {EstadoOrden.PAGADA, EstadoOrden.CANCELADA},  # Pendiente -> pagada o cancelada
    EstadoOrden.PAGADA: {EstadoOrden.EN_ALISTAMIENTO, EstadoOrden.CANCELADA},  # Pagada -> alistamiento o cancelada
    EstadoOrden.EN_ALISTAMIENTO: {EstadoOrden.ENVIADA, EstadoOrden.CANCELADA},  # Alistamiento -> enviada o cancelada
    EstadoOrden.ENVIADA: set(),  # Enviada es terminal: no admite más cambios
    EstadoOrden.CANCELADA: set(),  # Cancelada es terminal: no admite más cambios
}  # Fin de la tabla de transiciones


def utc_now() -> datetime:  # Devuelve la fecha/hora actual con zona horaria UTC
    return datetime.now(timezone.utc)  # "Aware" datetime: se guarda en columnas DateTime(timezone=True)


class Orden(Base):  # Tabla pedidos_schema.ordenes: cabecera de cada pedido
    __tablename__ = "ordenes"  # Nombre físico de la tabla

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)  # PK UUID; se genera automáticamente si no se pasa
    usuario_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)  # Dueño de la orden (claim "sub" del JWT); indexado para consultas por usuario
    estado: Mapped[str] = mapped_column(String(32), nullable=False, default=EstadoOrden.PENDIENTE_PAGO.value)  # Estado actual como texto; por defecto PENDIENTE_PAGO
    total_cop: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # Total en pesos: 14 dígitos, 2 decimales (máx 999.999.999.999,99)
    trello_card_id: Mapped[str | None] = mapped_column(String(120), nullable=True)  # Id de la tarjeta de Trello asociada (la rellena operaciones)
    creada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)  # Momento de creación (UTC)
    actualizada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)  # Última modificación (UTC)

    items: Mapped[list["OrdenItem"]] = relationship(back_populates="orden", cascade="all, delete-orphan", lazy="selectin")  # Líneas de la orden; se cargan en una consulta extra y se borran en cascada


class OrdenItem(Base):  # Tabla pedidos_schema.orden_items: una fila por producto de la orden
    __tablename__ = "orden_items"  # Nombre físico de la tabla

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)  # PK UUID de la línea
    orden_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ordenes.id", ondelete="CASCADE"), nullable=False, index=True)  # FK a la orden; si se borra la orden se borran sus líneas
    producto_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)  # Id del producto en catálogo (sin FK: es otro servicio/esquema)
    nombre_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)  # Nombre del producto al momento de comprar (no cambia si el catálogo cambia)
    cantidad: Mapped[int] = mapped_column(Integer, nullable=False)  # Unidades compradas
    precio_unitario_cop: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)  # Precio por unidad al momento de comprar

    orden: Mapped["Orden"] = relationship(back_populates="items")  # Lado inverso: la orden dueña de esta línea


class OutboxEvent(Base):  # Tabla pedidos_schema.outbox_events: bandeja de salida del patrón Transactional Outbox
    __tablename__ = "outbox_events"  # Nombre físico de la tabla (la que daba UndefinedTableError si no se creaba)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)  # Id único del evento (event_id en el Stream)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)  # Id de la orden a la que pertenece el evento
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)  # Tipo: OrdenCreada, OrdenPagada, OrdenEnAlistamiento, OrdenEnviada, OrdenCancelada
    payload: Mapped[dict] = mapped_column(JsonPayload, nullable=False)  # Cuerpo JSON del evento (order_id, usuario_id, estado, total_cop, trace_id, ...)
    published: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)  # False = pendiente de publicar en Redis; indexado para el polling
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)  # Cuándo se registró el evento (define el orden de publicación)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # Cuándo se publicó en Redis (None si aún no)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)  # Último error al publicar (None si no hubo)
