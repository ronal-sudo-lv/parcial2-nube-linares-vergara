"""Cliente de catalogo-service para ChatOps (JWT interno con rol admin) y de pedidos-service (rol operador)."""
import uuid
from typing import Any

import httpx
from opentelemetry.propagate import inject

from app.config import Settings
from app.service_auth import emitir_token_servicio


class ServicioError(Exception):
    def __init__(self, http_status: int, mensaje: str) -> None:
        super().__init__(mensaje)
        self.http_status = http_status
        self.mensaje = mensaje


class _ClienteBase:
    def __init__(self, settings: Settings, base_url: str, roles: tuple[str, ...], transport: httpx.AsyncBaseTransport | None) -> None:
        self._s = settings
        self._roles = roles
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(connect=1.5, read=4.0, write=3.0, pool=1.0),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _llamar(self, metodo: str, ruta: str, **kw: Any) -> Any:
        headers = {"Authorization": f"Bearer {emitir_token_servicio(self._s, self._roles)}"}
        inject(headers)
        try:
            resp = await self._client.request(metodo, ruta, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise ServicioError(503, f"servicio no disponible ({type(exc).__name__})") from exc
        if resp.status_code >= 400:
            try:
                detalle = resp.json().get("detail")
            except ValueError:
                detalle = None
            texto = detalle.get("mensaje") if isinstance(detalle, dict) else detalle
            raise ServicioError(resp.status_code, str(texto or f"HTTP {resp.status_code}"))
        return resp.json() if resp.content else None


class CatalogoOps(_ClienteBase):
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(settings, settings.catalogo_url, ("admin",), transport)

    async def buscar(self, q: str) -> list[dict]:
        return (await self._llamar("GET", "/productos", params={"q": q, "incluir_inactivos": "true", "por_pagina": 10}))["items"]

    async def listar(self, limite: int = 20) -> list[dict]:
        return (await self._llamar("GET", "/productos", params={"incluir_inactivos": "true", "por_pagina": limite}))["items"]

    async def obtener_por_sku(self, sku: str) -> dict | None:
        for p in await self.buscar(sku):
            if p["sku"].lower() == sku.lower():
                return p
        return None

    async def obtener(self, producto_id: str) -> dict:
        return await self._llamar("GET", f"/productos/{producto_id}")

    async def crear(self, datos: dict) -> dict:
        return await self._llamar("POST", "/productos", json=datos)

    async def actualizar(self, producto_id: str, cambios: dict) -> dict:
        return await self._llamar("PATCH", f"/productos/{producto_id}", json=cambios)


class PedidosLectura(_ClienteBase):
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(settings, settings.pedidos_url, ("operador",), transport)

    async def obtener_orden(self, orden_id: uuid.UUID) -> dict:
        return await self._llamar("GET", f"/orders/{orden_id}")
