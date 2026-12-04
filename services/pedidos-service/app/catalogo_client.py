"""Cliente HTTP de catalogo-service (precios y stock). Propaga el traceparent de OpenTelemetry."""
import asyncio
import logging
import uuid
from typing import Any

import httpx
from opentelemetry.propagate import inject

from app.config import Settings
from app.service_auth import emitir_token_servicio

logger = logging.getLogger(__name__)


class CatalogoError(Exception):
    """Respuesta de negocio del catálogo (4xx) con su código estable."""

    def __init__(self, http_status: int, codigo: str, mensaje: str, detalle: dict | None = None) -> None:
        super().__init__(mensaje)
        self.http_status = http_status
        self.codigo = codigo
        self.mensaje = mensaje
        self.detalle = detalle or {}


class CatalogoNoDisponible(Exception):
    """Catálogo caído, lento o con 5xx tras agotar reintentos."""


class CatalogoClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._s = settings
        self._client = httpx.AsyncClient(
            base_url=settings.catalogo_url.rstrip("/"),
            timeout=httpx.Timeout(connect=1.0, read=settings.catalogo_timeout_s, write=2.0, pool=1.0),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _llamar(self, metodo: str, ruta: str, json: dict | None = None) -> Any:
        headers = {"Authorization": f"Bearer {emitir_token_servicio(self._s)}"}
        inject(headers)  # traceparent: el span de catalogo queda dentro de la misma traza en Jaeger
        ultimo: Exception | None = None
        for intento in range(1, max(1, self._s.catalogo_max_intentos) + 1):
            try:
                resp = await self._client.request(metodo, ruta, json=json, headers=headers)
            except httpx.HTTPError as exc:
                ultimo = exc
            else:
                if resp.status_code < 500:
                    if resp.status_code >= 400:
                        detalle = _detalle(resp)
                        raise CatalogoError(resp.status_code, str(detalle.get("codigo", f"HTTP_{resp.status_code}")),
                                            str(detalle.get("mensaje", "Error del catálogo")), detalle)
                    return resp.json()
                ultimo = RuntimeError(f"HTTP {resp.status_code}")
            logger.warning("Catálogo no respondió; se reintenta", extra={"extra_fields": {"intento": intento, "error": str(ultimo)}})
            await asyncio.sleep(0.1 * intento)
        raise CatalogoNoDisponible(str(ultimo))

    async def obtener_producto(self, producto_id: uuid.UUID) -> dict:
        return await self._llamar("GET", f"/productos/{producto_id}")

    async def reservar(self, producto_id: uuid.UUID, cantidad: int, referencia: str) -> dict:
        return await self._llamar("POST", f"/productos/{producto_id}/reservar", {"cantidad": cantidad, "referencia": referencia})

    async def liberar(self, producto_id: uuid.UUID, cantidad: int, referencia: str) -> dict:
        return await self._llamar("POST", f"/productos/{producto_id}/liberar", {"cantidad": cantidad, "referencia": referencia})


def _detalle(resp: httpx.Response) -> dict:
    try:
        d = resp.json().get("detail")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {"mensaje": str(d)}
