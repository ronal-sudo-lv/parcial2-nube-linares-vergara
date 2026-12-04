"""Control atómico de inventario: lock distribuido en Redis + transacción PostgreSQL.

Dos defensas contra la sobreventa (cada una cubre el fallo de la otra):
  1. Lock distribuido por producto (Redis SET NX PX): serializa a los competidores entre réplicas
     y evita que 100 peticiones lleguen a la fila a la vez. Si Redis cae, se degrada con un aviso y
     se sigue con la defensa 2 (nunca se bloquea la venta por una caché caída).
  2. `SELECT ... FOR UPDATE` + CHECK (stock >= 0) en PostgreSQL: la verdad final. Aunque el lock
     expire a mitad de operación, la fila bloqueada y la restricción impiden stock negativo.

Idempotencia: UNIQUE (producto_id, referencia, tipo) en movimientos_inventario. Reservar dos veces
con la misma referencia (misma orden) devuelve el resultado original sin volver a descontar.
"""
import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager

from opentelemetry import trace
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import MovimientoInventario, Producto, utc_now
from app.schemas import MovimientoOut

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("catalogo-service")


class InventarioError(Exception):
    """Error de negocio con código estable (lo interpreta pedidos-service)."""

    def __init__(self, codigo: str, mensaje: str, http_status: int = 409, **detalle) -> None:
        super().__init__(mensaje)
        self.codigo = codigo
        self.mensaje = mensaje
        self.http_status = http_status
        self.detalle = detalle


@asynccontextmanager
async def lock_producto(redis, producto_id: uuid.UUID, ttl_ms: int, espera_s: float):
    """Lock distribuido con token propietario. Redis caído => se degrada (sigue FOR UPDATE)."""
    if redis is None:
        yield
        return
    clave = f"lock:catalogo:producto:{producto_id}"
    token = uuid.uuid4().hex
    limite = time.monotonic() + espera_s
    adquirido = False
    while True:
        try:
            adquirido = bool(await redis.set(clave, token, nx=True, px=ttl_ms))
        except Exception as exc:  # Redis no disponible: degradar, no fallar la venta
            logger.warning("Lock distribuido no disponible; se continúa solo con FOR UPDATE", extra={"extra_fields": {"error": str(exc)}})
            yield
            return
        if adquirido:
            break
        if time.monotonic() >= limite:
            raise InventarioError("LOCK_OCUPADO", "El producto está siendo modificado; reintenta en un momento.", 503, producto_id=str(producto_id))
        await asyncio.sleep(0.05)
    try:
        yield
    finally:
        try:  # Solo libera si el lock sigue siendo nuestro (pudo expirar y ser de otro)
            if await redis.get(clave) == token:
                await redis.delete(clave)
        except Exception:  # El TTL lo liberará solo
            pass


async def _movimiento(session: AsyncSession, producto_id: uuid.UUID, referencia: str, tipo: str) -> MovimientoInventario | None:
    stmt = select(MovimientoInventario).where(
        MovimientoInventario.producto_id == producto_id,
        MovimientoInventario.referencia == referencia,
        MovimientoInventario.tipo == tipo,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


def _salida(m: MovimientoInventario, idempotente: bool) -> MovimientoOut:
    return MovimientoOut(
        producto_id=m.producto_id, tipo=m.tipo, cantidad=m.cantidad,
        referencia=m.referencia, stock_resultante=m.stock_resultante, idempotente=idempotente,
    )


class InventarioService:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], redis, settings: Settings) -> None:
        self._sf = session_factory
        self._redis = redis
        self._s = settings

    def usar_redis(self, redis) -> None:
        self._redis = redis

    async def reservar(self, producto_id: uuid.UUID, cantidad: int, referencia: str) -> MovimientoOut:
        with tracer.start_as_current_span("catalogo.reservar") as span:
            span.set_attribute("catalogo.producto_id", str(producto_id))
            span.set_attribute("catalogo.cantidad", cantidad)
            async with lock_producto(self._redis, producto_id, self._s.lock_ttl_ms, self._s.lock_espera_s):
                async with self._sf() as session:
                    previo = await _movimiento(session, producto_id, referencia, "RESERVA")
                    if previo is not None:
                        return self._replay(previo, cantidad)
                    producto = (
                        await session.execute(select(Producto).where(Producto.id == producto_id).with_for_update())
                    ).scalar_one_or_none()
                    if producto is None:
                        raise InventarioError("PRODUCTO_NO_ENCONTRADO", "Producto no encontrado.", 404, producto_id=str(producto_id))
                    if not producto.activo:
                        raise InventarioError("PRODUCTO_NO_DISPONIBLE", "El producto está pausado.", 409, producto_id=str(producto_id))
                    if producto.stock < cantidad:
                        raise InventarioError(
                            "STOCK_INSUFICIENTE", f"Stock insuficiente de «{producto.nombre}».", 409,
                            producto_id=str(producto_id), disponible=producto.stock, solicitado=cantidad,
                        )
                    producto.stock -= cantidad
                    producto.actualizado_en = utc_now()
                    mov = MovimientoInventario(
                        id=uuid.uuid4(), producto_id=producto_id, tipo="RESERVA", cantidad=cantidad,
                        referencia=referencia, stock_resultante=producto.stock,
                    )
                    session.add(mov)
                    try:
                        await session.commit()
                    except IntegrityError:  # Carrera: otra petición con la misma referencia ganó
                        await session.rollback()
                        previo = await _movimiento(session, producto_id, referencia, "RESERVA")
                        if previo is not None:
                            return self._replay(previo, cantidad)
                        raise
                    logger.info("Stock reservado", extra={"extra_fields": {"producto_id": str(producto_id), "cantidad": cantidad, "referencia": referencia, "stock": mov.stock_resultante}})
                    return _salida(mov, False)

    @staticmethod
    def _replay(previo: MovimientoInventario, cantidad: int) -> MovimientoOut:
        if previo.cantidad != cantidad:
            raise InventarioError("REFERENCIA_REUTILIZADA", "La referencia ya se usó con otra cantidad.", 409, cantidad_original=previo.cantidad)
        return _salida(previo, True)

    async def liberar(self, producto_id: uuid.UUID, cantidad: int, referencia: str) -> MovimientoOut:
        with tracer.start_as_current_span("catalogo.liberar") as span:
            span.set_attribute("catalogo.producto_id", str(producto_id))
            async with lock_producto(self._redis, producto_id, self._s.lock_ttl_ms, self._s.lock_espera_s):
                async with self._sf() as session:
                    ya = await _movimiento(session, producto_id, referencia, "LIBERACION")
                    if ya is not None:
                        return _salida(ya, True)
                    reserva = await _movimiento(session, producto_id, referencia, "RESERVA")
                    if reserva is None:
                        raise InventarioError("RESERVA_NO_ENCONTRADA", "No hay una reserva con esa referencia.", 404, referencia=referencia)
                    if reserva.cantidad != cantidad:
                        raise InventarioError("CANTIDAD_NO_COINCIDE", "La cantidad a liberar debe igualar la reservada.", 409, reservada=reserva.cantidad)
                    producto = (
                        await session.execute(select(Producto).where(Producto.id == producto_id).with_for_update())
                    ).scalar_one()
                    producto.stock += cantidad
                    producto.actualizado_en = utc_now()
                    mov = MovimientoInventario(
                        id=uuid.uuid4(), producto_id=producto_id, tipo="LIBERACION", cantidad=cantidad,
                        referencia=referencia, stock_resultante=producto.stock,
                    )
                    session.add(mov)
                    try:
                        await session.commit()
                    except IntegrityError:
                        await session.rollback()
                        ya = await _movimiento(session, producto_id, referencia, "LIBERACION")
                        if ya is not None:
                            return _salida(ya, True)
                        raise
                    logger.info("Stock liberado", extra={"extra_fields": {"producto_id": str(producto_id), "cantidad": cantidad, "referencia": referencia, "stock": mov.stock_resultante}})
                    return _salida(mov, False)
