"""Pagos de la tienda web: sesiones de checkout y procesamiento idempotente de webhooks.

Flujo:
  1. POST /pagos/checkout-session {pedido_id}  -> monto desde pedidos-service, referencia única, firma.
  2. El comprador paga en el checkout alojado de la pasarela (o con el botón de prueba del simulador).
  3. La pasarela llama POST /webhooks/pagos -> firma verificada -> checkout_sessions + pagos se
     actualizan una sola vez -> se publica pago.aprobado / pago.rechazado en stream:pagos.
  4. pedidos-service (orden PAGADA) y notificaciones-ops-service reaccionan al evento.

Idempotencia (tres capas): referencia UNIQUE por intento; el estado terminal de la sesión no se
reescribe; el evento se publica una vez (`evento_publicado`, mini-outbox: si Redis falla se responde
503, la pasarela reintenta y la publicación pendiente se completa).
"""
import hashlib
import json
import logging
import uuid
from decimal import Decimal
from typing import Any

from opentelemetry import trace
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from .acl.proveedores import APROBADO, PENDIENTE, RECHAZADO, EventoPago, a_centavos
from .config import Settings
from .errors import (
    OrdenNoEncontradaError, OrdenNoPagableError, OrdenYaPagadaError, PedidosNoDisponibleError,
    SesionNoEncontradaError, SimulacionNoPermitidaError, WebhookInvalidoError,
)
from .models import CheckoutSession, Pago
from .security import Principal

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("pagos-service")


def _trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def _vista(s: CheckoutSession, checkout=None) -> dict[str, Any]:
    return {
        "sesion_id": str(s.id), "pedido_id": str(s.orden_id), "referencia": s.referencia, "proveedor": s.proveedor,
        "estado": s.estado, "monto_cop": format(s.monto_cop.quantize(Decimal("0.01")), "f"),
        "amount_in_cents": a_centavos(s.monto_cop), "moneda": "COP",
        "modo": checkout.modo if checkout else ("simulador" if s.proveedor == "simulador" else "redireccion"),
        "checkout_url": checkout.checkout_url if checkout else s.checkout_url,
        "parametros": checkout.parametros if checkout else {},
    }


class CheckoutService:
    def __init__(self, session_factory: async_sessionmaker, proveedor, pedidos, redis, settings: Settings) -> None:
        self._sf = session_factory
        self._prov = proveedor
        self._pedidos = pedidos
        self._redis = redis
        self._s = settings

    # ------------------------------------------------------------------ crear sesión
    async def crear_sesion(self, pedido_id: uuid.UUID, principal: Principal) -> tuple[dict[str, Any], bool]:
        """Devuelve (vista, creada). Repetir la llamada con la misma orden reutiliza la sesión abierta."""
        if self._pedidos is None:
            raise PedidosNoDisponibleError(motivo="PEDIDOS_URL no configurada")
        with tracer.start_as_current_span("pagos.checkout_session") as span:
            span.set_attribute("pagos.orden_id", str(pedido_id))
            orden = await self._pedidos.obtener_orden(pedido_id)
            if not principal.es_personal and orden.get("usuario_id") != principal.sub:
                raise OrdenNoEncontradaError(orden_id=str(pedido_id))  # 404: no se revela que existe
            if orden.get("estado") != "PENDIENTE_PAGO":
                raise OrdenNoPagableError(estado_actual=orden.get("estado"))
            monto = Decimal(str(orden["total_cop"])).quantize(Decimal("0.01"))  # Monto autoritativo
            async with self._sf() as session:
                previas = list((await session.execute(select(CheckoutSession).where(CheckoutSession.orden_id == pedido_id))).scalars())
            if any(p.estado == "APROBADA" for p in previas):
                raise OrdenYaPagadaError(orden_id=str(pedido_id))
            abierta = next((p for p in previas if p.estado == "CREADA" and p.proveedor == self._prov.nombre and p.monto_cop == monto), None)
            if abierta is not None:
                return await self._reabrir(abierta, f"Pedido {str(pedido_id)[:8]}"), False
            referencia = f"TC-{pedido_id.hex[:12]}-{len(previas) + 1}"
            checkout = await self._prov.crear_checkout(referencia, monto, f"TechCore Tienda - pedido {str(pedido_id)[:8]}")
            sesion = CheckoutSession(
                id=uuid.uuid4(), orden_id=pedido_id, usuario_id=orden.get("usuario_id"), referencia=referencia,
                proveedor=self._prov.nombre, monto_cop=monto, estado="CREADA",
                checkout_url=(checkout.checkout_url or None), trace_id=_trace_id(),
            )
            async with self._sf() as session:
                session.add(sesion)
                try:
                    await session.commit()
                except IntegrityError:  # Carrera: otra petición creó la misma referencia
                    await session.rollback()
                    existente = (await session.execute(select(CheckoutSession).where(CheckoutSession.referencia == referencia))).scalar_one()
                    return await self._reabrir(existente, f"Pedido {str(pedido_id)[:8]}"), False
            logger.info("checkout_session_creada", extra={"orden_id": str(pedido_id), "referencia": referencia, "proveedor": sesion.proveedor})
            return _vista(sesion, checkout), True

    async def _reabrir(self, sesion: CheckoutSession, descripcion: str) -> dict[str, Any]:
        if sesion.proveedor == "mercadopago" and sesion.checkout_url:  # no se crea otra preferencia
            return _vista(sesion)
        checkout = await self._prov.crear_checkout(sesion.referencia, sesion.monto_cop, descripcion)  # Wompi/simulador: determinista, sin red
        return _vista(sesion, checkout)

    async def obtener_sesion(self, sesion_id: uuid.UUID, principal: Principal) -> dict[str, Any]:
        async with self._sf() as session:
            s = (await session.execute(select(CheckoutSession).where(CheckoutSession.id == sesion_id))).scalar_one_or_none()
        if s is None or (not principal.es_personal and s.usuario_id != principal.sub):
            raise SesionNoEncontradaError(sesion_id=str(sesion_id))
        return _vista(s)

    # ------------------------------------------------------------------ webhook / simulación
    async def procesar_evento(self, evento: EventoPago) -> dict[str, Any]:
        """Aplica el resultado de un pago. Idempotente: repetirlo no duplica pagos ni eventos."""
        if evento.estado == PENDIENTE:
            return {"resultado": "pendiente", "referencia": evento.referencia}
        with tracer.start_as_current_span("pagos.procesar_webhook") as span:
            span.set_attribute("pagos.referencia", evento.referencia)
            duplicado = True
            async with self._sf() as session:
                sesion = (await session.execute(
                    select(CheckoutSession).where(CheckoutSession.referencia == evento.referencia).with_for_update()
                )).scalar_one_or_none()
                if sesion is None:
                    logger.warning("webhook_referencia_desconocida", extra={"referencia": evento.referencia})
                    return {"resultado": "referencia_desconocida", "referencia": evento.referencia}  # 200: reintentar no ayuda
                if evento.monto_cop is not None and evento.monto_cop.quantize(Decimal("0.01")) != sesion.monto_cop:
                    logger.error("webhook_monto_no_coincide", extra={"referencia": evento.referencia})
                    raise WebhookInvalidoError("El monto del evento no coincide con la sesión.")
                if sesion.estado == "CREADA":
                    duplicado = False
                    aprobado = evento.estado == APROBADO
                    sesion.estado = "APROBADA" if aprobado else "RECHAZADA"
                    sesion.transaccion_externa = evento.transaccion_id
                    sesion.motivo = (evento.motivo or None) if not aprobado else None
                    pago = Pago(
                        id=uuid.uuid4(), orden_id=sesion.orden_id, usuario_id=sesion.usuario_id,
                        idempotency_key=f"wh:{sesion.proveedor}:{evento.transaccion_id or evento.referencia}"[:128],
                        request_hash=hashlib.sha256(f"{sesion.referencia}|{sesion.monto_cop}".encode()).hexdigest(),
                        monto_cop=sesion.monto_cop, moneda="COP", modo_pasarela="NORMAL",
                        estado="APROBADO" if aprobado else "RECHAZADO", referencia_externa=evento.transaccion_id,
                        motivo_rechazo=(evento.motivo or "RECHAZADO")[:200] if not aprobado else None, trace_id=_trace_id(),
                    )
                    try:
                        async with session.begin_nested():  # SAVEPOINT: un choque UNIQUE no tumba la sesión
                            session.add(pago)
                            await session.flush()
                        sesion.pago_id = pago.id
                    except IntegrityError:
                        logger.error("webhook_pago_duplicado_o_orden_ya_pagada", extra={"orden_id": str(sesion.orden_id), "referencia": evento.referencia})
                    await session.commit()
            await self._publicar_pendiente(sesion.id)
            return {"resultado": "duplicado" if duplicado else ("aprobado" if evento.estado == APROBADO else "rechazado"),
                    "referencia": evento.referencia, "estado": sesion.estado}

    async def _publicar_pendiente(self, sesion_id: uuid.UUID) -> None:
        """Mini-outbox: publica en stream:pagos una sola vez. Si Redis falla lanza error -> 503 -> la pasarela reintenta."""
        async with self._sf() as session:
            s = (await session.execute(select(CheckoutSession).where(CheckoutSession.id == sesion_id).with_for_update())).scalar_one()
            if s.evento_publicado or s.estado == "CREADA":
                return
            tipo = "pago.aprobado" if s.estado == "APROBADA" else "pago.rechazado"
            payload = {"orden_id": str(s.orden_id), "pago_id": str(s.pago_id) if s.pago_id else None, "sesion_id": str(s.id),
                       "referencia": s.referencia, "proveedor": s.proveedor, "usuario_id": s.usuario_id, "estado": s.estado,
                       "monto_cop": format(s.monto_cop.quantize(Decimal("0.01")), "f"), "motivo": s.motivo}
            await self._redis.xadd(getattr(self._s, "pagos_stream", getattr(self._s, "stream_pagos", "stream:pagos")), {
                "event_id": f"{s.id}:{tipo}", "aggregate_id": str(s.orden_id), "event_type": tipo,
                "trace_id": s.trace_id or _trace_id() or "", "payload": json.dumps(payload, ensure_ascii=False),
            })
            s.evento_publicado = True
            await session.commit()
            logger.info("evento_pago_publicado", extra={"tipo": tipo, "orden_id": str(s.orden_id)})

    async def simular(self, sesion_id: uuid.UUID, resultado: str, principal: Principal) -> dict[str, Any]:
        """Botón de pago de prueba: recorre el MISMO camino que un webhook real."""
        if self._prov.nombre != "simulador":
            raise SimulacionNoPermitidaError(proveedor=self._prov.nombre)
        async with self._sf() as session:
            s = (await session.execute(select(CheckoutSession).where(CheckoutSession.id == sesion_id))).scalar_one_or_none()
        if s is None or (not principal.es_personal and s.usuario_id != principal.sub):
            raise SesionNoEncontradaError(sesion_id=str(sesion_id))
        aprobar = resultado == "aprobar"
        evento = EventoPago(s.referencia, APROBADO if aprobar else RECHAZADO, f"SIM-{s.referencia}", s.monto_cop,
                            None if aprobar else "RECHAZO_SIMULADO")
        return await self.procesar_evento(evento)
