"""Repositorio: único punto de acceso a PostgreSQL para pagos y reembolsos."""

import uuid  # Tipo UUID
from decimal import Decimal  # Dinero exacto

from sqlalchemy import func, select  # Construcción de consultas
from sqlalchemy.ext.asyncio import AsyncSession  # Tipo de sesión

from .models import Pago, Reembolso  # Modelos


class PagoRepository:  # Acceso a datos de pagos/reembolsos sobre una sesión
    def __init__(self, session: AsyncSession) -> None:  # Recibe la sesión del caso de uso
        self._s = session  # La guarda

    # ---- Pagos ----
    async def obtener_por_id(self, pago_id: uuid.UUID, *, para_actualizar: bool = False) -> Pago | None:  # Busca un pago por id
        stmt = select(Pago).where(Pago.id == pago_id)  # SELECT ... WHERE id = ?
        if para_actualizar:  # Si se va a modificar
            stmt = stmt.with_for_update()  # SELECT ... FOR UPDATE (se ignora en SQLite): bloquea la fila
        return (await self._s.execute(stmt)).scalar_one_or_none()  # El pago o None

    async def obtener_por_key(self, idempotency_key: str) -> Pago | None:  # Busca por llave de idempotencia
        stmt = select(Pago).where(Pago.idempotency_key == idempotency_key)  # WHERE llave = ?
        return (await self._s.execute(stmt)).scalar_one_or_none()  # El pago o None (la llave es UNIQUE)

    async def obtener_aprobado_por_orden(self, orden_id: uuid.UUID) -> Pago | None:  # Pago APROBADO de una orden
        stmt = select(Pago).where(Pago.orden_id == orden_id, Pago.estado == "APROBADO")  # Solo aprobados
        return (await self._s.execute(stmt)).scalar_one_or_none()  # A lo sumo uno (índice único parcial)

    async def listar_por_orden(self, orden_id: uuid.UUID) -> list[Pago]:  # Todos los pagos de una orden
        stmt = select(Pago).where(Pago.orden_id == orden_id).order_by(Pago.creado_en)  # Más antiguos primero
        return list((await self._s.execute(stmt)).scalars())  # Lista materializada

    async def agregar_pago(self, pago: Pago) -> None:  # Inserta un pago
        """INSERT inmediato: las violaciones UNIQUE saltan aquí (IntegrityError)."""
        self._s.add(pago)  # Encola el INSERT
        await self._s.flush()  # Lo ejecuta ya, para detectar conflictos UNIQUE aquí

    # ---- Reembolsos ----
    async def obtener_reembolso_por_key(self, idempotency_key: str) -> Reembolso | None:  # Reembolso por llave
        stmt = select(Reembolso).where(Reembolso.idempotency_key == idempotency_key)  # WHERE llave = ?
        return (await self._s.execute(stmt)).scalar_one_or_none()  # El reembolso o None

    async def total_reembolsado(self, pago_id: uuid.UUID) -> Decimal:  # Suma de reembolsos COMPLETADOS
        stmt = select(func.coalesce(func.sum(Reembolso.monto_cop), 0)).where(  # SUM con 0 si no hay filas
            Reembolso.pago_id == pago_id, Reembolso.estado == "COMPLETADO"  # Solo los completados de este pago
        )  # Fin de la consulta
        valor = (await self._s.execute(stmt)).scalar_one()  # Un único valor
        return Decimal(str(valor)).quantize(Decimal("0.01"))  # Normaliza a 2 decimales

    async def agregar_reembolso(self, reembolso: Reembolso) -> None:  # Inserta un reembolso
        self._s.add(reembolso)  # Encola el INSERT
        await self._s.flush()  # Lo ejecuta ya (detecta UNIQUE de llave)
