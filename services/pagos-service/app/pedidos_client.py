"""Cliente HTTP de pedidos-service: el monto a cobrar sale SIEMPRE del pedido, nunca del navegador."""
import logging
import uuid
from typing import Any

import httpx
from opentelemetry.propagate import inject

from .config import Settings
from .errors import OrdenNoEncontradaError, PedidosNoDisponibleError
from .service_auth import emitir_token_servicio

logger = logging.getLogger(__name__)


class PedidosClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._s = settings
        self._client = httpx.AsyncClient(
            base_url=settings.pedidos_url.rstrip("/"),
            timeout=httpx.Timeout(connect=1.0, read=settings.pedidos_timeout_s, write=2.0, pool=1.0),
            transport=transport,
        )

    async def obtener_orden(self, orden_id: uuid.UUID) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {emitir_token_servicio(self._s)}"}
        inject(headers)  # continúa la traza de OpenTelemetry hacia pedidos-service
        try:
            resp = await self._client.get(f"/orders/{orden_id}", headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("pedidos_no_disponible", extra={"error": type(exc).__name__})
            raise PedidosNoDisponibleError() from exc
        if resp.status_code == 404:
            raise OrdenNoEncontradaError(orden_id=str(orden_id))
        if resp.status_code != 200:
            logger.warning("pedidos_respuesta_inesperada", extra={"http_status": resp.status_code})
            raise PedidosNoDisponibleError(http_status=resp.status_code)
        return resp.json()

    async def aclose(self) -> None:
        await self._client.aclose()
