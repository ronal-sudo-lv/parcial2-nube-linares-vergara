"""Cliente de la WhatsApp Business Cloud API (Meta) con Circuit Breaker.

Sin WHATSAPP_ACCESS_TOKEN / WHATSAPP_PHONE_NUMBER_ID funciona en modo SIMULADO: no sale a Internet y
deja cada mensaje en `salida` (útil en desarrollo y en las pruebas).
"""
import logging
import re
from collections import deque
from typing import Any

import httpx
import pybreaker

from app.circuito import CircuitoAsync
from app.config import Settings

logger = logging.getLogger(__name__)


def solo_digitos(valor: str) -> str:
    return re.sub(r"\D", "", valor or "")


class WhatsAppCloudClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._s = settings
        self.salida: deque[dict[str, Any]] = deque(maxlen=200)  # Mensajes enviados (o simulados)
        self._client = httpx.AsyncClient(
            base_url=settings.whatsapp_graph_url.rstrip("/"),
            timeout=httpx.Timeout(connect=2.0, read=8.0, write=5.0, pool=2.0),
            transport=transport,
        )
        self._circuito = CircuitoAsync("whatsapp-cloud", 5, 30)

    @property
    def real(self) -> bool:
        return bool(self._s.whatsapp_access_token and self._s.whatsapp_phone_number_id)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _enviar(self, cuerpo: dict[str, Any]) -> bool:
        """True si se entregó a Meta (o se simuló). False si falló: ChatOps nunca debe romper el webhook."""
        self.salida.append(cuerpo)
        if not self.real:
            logger.info("WhatsApp simulado", extra={"extra_fields": {"to": cuerpo.get("to"), "tipo": cuerpo.get("type")}})
            return True
        try:
            self._circuito.permitir()
        except pybreaker.CircuitBreakerError:
            logger.error("Circuito de WhatsApp abierto: mensaje no enviado")
            return False
        try:
            resp = await self._client.post(
                f"/{self._s.whatsapp_phone_number_id}/messages",
                json={"messaging_product": "whatsapp", **cuerpo},
                headers={"Authorization": f"Bearer {self._s.whatsapp_access_token}"},
            )
        except httpx.HTTPError as exc:
            self._circuito.registrar_fallo(exc)
            logger.error("WhatsApp: error de red", extra={"extra_fields": {"error": type(exc).__name__}})
            return False
        if resp.status_code >= 500 or resp.status_code == 429:
            self._circuito.registrar_fallo(RuntimeError(f"HTTP {resp.status_code}"))
            return False
        self._circuito.registrar_exito()
        if resp.status_code >= 400:
            logger.error("WhatsApp rechazó el mensaje", extra={"extra_fields": {"http_status": resp.status_code, "cuerpo": resp.text[:200]}})
            return False
        return True

    async def enviar_texto(self, to: str, texto: str) -> bool:
        return await self._enviar({"to": solo_digitos(to), "type": "text", "text": {"body": texto[:4000], "preview_url": True}})

    async def enviar_botones(self, to: str, texto: str, botones: list[tuple[str, str]]) -> bool:
        """Mensaje interactivo con hasta 3 botones de respuesta: [(id, título<=20 caracteres)]."""
        return await self._enviar({
            "to": solo_digitos(to), "type": "interactive",
            "interactive": {"type": "button", "body": {"text": texto[:1000]},
                            "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": t[:20]}} for i, t in botones[:3]]}},
        })

    async def descargar_media(self, media_id: str) -> tuple[bytes, str] | None:
        """Descarga una foto recibida: (bytes, mime_type). None si no hay credenciales o falla."""
        if not self.real:
            return None
        cab = {"Authorization": f"Bearer {self._s.whatsapp_access_token}"}
        try:
            meta = await self._client.get(f"/{media_id}", headers=cab)
            meta.raise_for_status()
            info = meta.json()
            bin_resp = await self._client.get(info["url"], headers=cab)  # URL absoluta temporal de Meta
            bin_resp.raise_for_status()
            return bin_resp.content, str(info.get("mime_type", "image/jpeg"))
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            logger.error("No se pudo descargar la foto de WhatsApp", extra={"extra_fields": {"error": type(exc).__name__}})
            return None
