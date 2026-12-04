"""Modelos del esquema `catalogo_schema`: productos y movimientos_inventario.

`movimientos_inventario` es el libro mayor del stock. Su UNIQUE (producto_id, referencia, tipo)
convierte reservar/liberar en operaciones idempotentes: repetir la misma petición (misma orden)
nunca descuenta dos veces.
"""
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

CATEGORIAS = ("cosmeticos", "peluches")
TIPOS_MOVIMIENTO = ("RESERVA", "LIBERACION", "AJUSTE")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Producto(Base):
    __tablename__ = "productos"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sku: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    nombre: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    descripcion: Mapped[str] = mapped_column(Text, nullable=False, default="")
    categoria: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    precio_cop: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    imagen_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    actualizado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        CheckConstraint("stock >= 0", name="stock_no_negativo"),
        CheckConstraint("precio_cop > 0", name="precio_positivo"),
        CheckConstraint("categoria IN ('cosmeticos','peluches')", name="categoria_valida"),
    )


class MovimientoInventario(Base):
    __tablename__ = "movimientos_inventario"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    producto_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("productos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tipo: Mapped[str] = mapped_column(String(12), nullable=False)
    cantidad: Mapped[int] = mapped_column(Integer, nullable=False)
    referencia: Mapped[str] = mapped_column(String(120), nullable=False)  # p. ej. el id de la orden
    stock_resultante: Mapped[int] = mapped_column(Integer, nullable=False)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        UniqueConstraint("producto_id", "referencia", "tipo", name="uq_movimientos_inventario_producto_referencia_tipo"),
        CheckConstraint("cantidad > 0", name="cantidad_positiva"),
        CheckConstraint("tipo IN ('RESERVA','LIBERACION','AJUSTE')", name="tipo_valido"),
    )
