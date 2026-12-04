"""Proveedores de checkout REAL (Wompi / Mercado Pago) detrás del ACL de pagos.

PasarelaACL (simulador, 4 modos, cobro síncrono) NO se modifica: sigue atendiendo POST /payments.
Los pagos de la tienda web son asíncronos (el comprador paga en el checkout alojado de la pasarela y
esta avisa por webhook), así que viven en este módulo con la misma filosofía anti-corrupción:
el dominio solo conoce `CheckoutCreado` y `EventoPago`; nada del vocabulario de Wompi/MP lo cruza.

  PAYMENT_PROVIDER=simulador   -> ProveedorSimulador (botón de pago de prueba, sin red)
  PAYMENT_PROVIDER=wompi       -> firma de integridad SHA-256 + checkout alojado; webhook con checksum
  PAYMENT_PROVIDER=mercadopago -> preferencia vía API (Circuit Breaker) + webhook x-signature HMAC

La liquidación a la cuenta bancaria/Nequi del comercio la hace la pasarela según la cuenta
vinculada al comercio en su panel; este servicio solo necesita las llaves del comercio.
"""
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping
from urllib.parse import urlencode

import httpx
import pybreaker

from ..config import Settings
from ..errors import FirmaWebhookInvalidaError, ProveedorNoConfiguradoError, WebhookInvalidoError
from .circuito import CircuitoAsync
from .puerto import PasarelaNoDisponibleError

logger = logging.getLogger(__name__)

APROBADO, RECHAZADO, PENDIENTE = "APROBADO", "RECHAZADO", "PENDIENTE"


@dataclass(frozen=True)
class CheckoutCreado:
    modo: str  # "simulador" (botón de prueba) | "redireccion" (abrir checkout_url)
    checkout_url: str | None
    parametros: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EventoPago:
    referencia: str
    estado: str  # APROBADO | RECHAZADO | PENDIENTE
    transaccion_id: str | None
    monto_cop: Decimal | None
    motivo: str | None = None


def a_centavos(monto: Decimal) -> int:
    return int((monto * 100).to_integral_value())


def _igual(a: str, b: str) -> bool:
    """Comparación en tiempo constante (evita ataques de temporización sobre la firma)."""
    return hmac.compare_digest(a.strip().lower().encode(), b.strip().lower().encode())


class ProveedorSimulador:
    nombre = "simulador"

    async def crear_checkout(self, referencia: str, monto_cop: Decimal, descripcion: str) -> CheckoutCreado:
        return CheckoutCreado("simulador", None, {"referencia": referencia, "monto_cop": str(monto_cop)})

    async def interpretar_webhook(self, cuerpo: bytes, headers: Mapping[str, str], query: Mapping[str, str]) -> EventoPago | None:
        raise WebhookInvalidoError("El simulador no recibe webhooks: usa POST /pagos/checkout-session/{id}/simular.")

    async def aclose(self) -> None:
        return None


class ProveedorWompi:
    nombre = "wompi"

    def __init__(self, settings: Settings) -> None:
        self._s = settings

    async def crear_checkout(self, referencia: str, monto_cop: Decimal, descripcion: str) -> CheckoutCreado:
        s = self._s
        if not (s.wompi_public_key and s.wompi_integrity_secret):
            raise ProveedorNoConfiguradoError(faltan=["WOMPI_PUBLIC_KEY", "WOMPI_INTEGRITY_SECRET"])
        centavos = a_centavos(monto_cop)
        # Firma de integridad: SHA-256(referencia + monto_en_centavos + moneda + secreto_de_integridad)
        firma = hashlib.sha256(f"{referencia}{centavos}COP{s.wompi_integrity_secret}".encode()).hexdigest()
        params = {
            "public-key": s.wompi_public_key,
            "currency": "COP",
            "amount-in-cents": str(centavos),
            "reference": referencia,
            "signature:integrity": firma,
            "redirect-url": s.checkout_retorno_url,
        }
        url = f"{s.wompi_checkout_url}?{urlencode(params, safe=':/')}"
        return CheckoutCreado("redireccion", url, params)

    async def interpretar_webhook(self, cuerpo: bytes, headers: Mapping[str, str], query: Mapping[str, str]) -> EventoPago | None:
        secreto = self._s.wompi_events_secret
        if not secreto:
            raise ProveedorNoConfiguradoError(faltan=["WOMPI_EVENTS_SECRET"])
        try:
            evento = json.loads(cuerpo)
            firma = evento["signature"]
            propiedades: list[str] = firma["properties"]
            checksum = str(firma["checksum"])
            timestamp = evento["timestamp"]
            datos = evento["data"]
        except (ValueError, KeyError, TypeError) as exc:
            raise WebhookInvalidoError() from exc
        concatenado = ""
        for ruta in propiedades:  # p. ej. "transaction.id", "transaction.status", "transaction.amount_in_cents"
            valor: Any = datos
            for parte in str(ruta).split("."):
                if not isinstance(valor, dict) or parte not in valor:
                    raise WebhookInvalidoError()
                valor = valor[parte]
            concatenado += str(valor)
        esperado = hashlib.sha256(f"{concatenado}{timestamp}{secreto}".encode()).hexdigest()
        if not _igual(esperado, checksum):
            raise FirmaWebhookInvalidaError()
        cabecera = headers.get("x-event-checksum")
        if cabecera and not _igual(cabecera, checksum):
            raise FirmaWebhookInvalidaError()
        if evento.get("event") != "transaction.updated":
            return None  # otros eventos (nequi_token.updated, ...) no nos interesan
        tx = datos.get("transaction") or {}
        referencia = tx.get("reference")
        if not referencia:
            raise WebhookInvalidoError()
        estado = {"APPROVED": APROBADO, "DECLINED": RECHAZADO, "ERROR": RECHAZADO, "VOIDED": RECHAZADO}.get(str(tx.get("status")), PENDIENTE)
        monto = Decimal(int(tx["amount_in_cents"])) / 100 if tx.get("amount_in_cents") is not None else None
        return EventoPago(str(referencia), estado, str(tx.get("id")) if tx.get("id") else None, monto,
                          str(tx.get("status_message") or tx.get("status")) if estado == RECHAZADO else None)

    async def aclose(self) -> None:
        return None


class ProveedorMercadoPago:
    nombre = "mercadopago"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._s = settings
        self._client = httpx.AsyncClient(
            base_url=settings.mercadopago_api_url.rstrip("/"),
            timeout=httpx.Timeout(connect=settings.pasarela_timeout_conexion_s, read=settings.pasarela_timeout_lectura_s + 2, write=2.0, pool=1.0),
            headers={"User-Agent": "techcore-pagos/1.0", "Accept": "application/json"},
            transport=transport,
        )
        self._circuito = CircuitoAsync("mercadopago", settings.breaker_fail_max, settings.breaker_reset_timeout_s)

    def _token(self) -> str:
        if not self._s.mercadopago_access_token:
            raise ProveedorNoConfiguradoError(faltan=["MERCADOPAGO_ACCESS_TOKEN"])
        return self._s.mercadopago_access_token

    async def _llamar(self, metodo: str, ruta: str, **kw: Any) -> httpx.Response:
        """Una llamada con Circuit Breaker; los fallos de infraestructura se traducen a respuesta degradada 503."""
        try:
            self._circuito.permitir()
        except pybreaker.CircuitBreakerError as exc:
            raise PasarelaNoDisponibleError("CIRCUITO_ABIERTO", retry_after_s=self._circuito.retry_after_s(), circuito=self._circuito.estado) from exc
        try:
            resp = await self._client.request(metodo, ruta, headers={"Authorization": f"Bearer {self._token()}", **kw.pop("headers", {})}, **kw)
        except httpx.HTTPError as exc:
            self._circuito.registrar_fallo(exc)
            raise PasarelaNoDisponibleError(f"error de red: {type(exc).__name__}", retry_after_s=self._circuito.retry_after_s(), circuito=self._circuito.estado) from exc
        if resp.status_code >= 500 or resp.status_code in (408, 429):
            self._circuito.registrar_fallo(RuntimeError(f"HTTP {resp.status_code}"))
            raise PasarelaNoDisponibleError(f"HTTP {resp.status_code}", retry_after_s=self._circuito.retry_after_s(), circuito=self._circuito.estado)
        self._circuito.registrar_exito()
        return resp

    async def crear_checkout(self, referencia: str, monto_cop: Decimal, descripcion: str) -> CheckoutCreado:
        s = self._s
        retorno = s.checkout_retorno_url
        cuerpo: dict[str, Any] = {
            "items": [{"title": descripcion[:250], "quantity": 1, "unit_price": float(monto_cop), "currency_id": "COP"}],
            "external_reference": referencia,
            "back_urls": {"success": retorno, "failure": retorno, "pending": retorno},
        }
        if s.webhook_public_url:  # Mercado Pago necesita una URL pública para avisar
            cuerpo["notification_url"] = s.webhook_public_url
        resp = await self._llamar("POST", "/checkout/preferences", json=cuerpo, headers={"X-Idempotency-Key": referencia})
        if resp.status_code not in (200, 201):
            logger.error("mercadopago_preferencia_rechazada", extra={"http_status": resp.status_code})
            raise WebhookInvalidoError("Mercado Pago rechazó la preferencia de pago.", http_status=resp.status_code)
        datos = resp.json()
        url = datos.get("init_point") or datos.get("sandbox_init_point")
        return CheckoutCreado("redireccion", url, {"preference_id": datos.get("id"), "referencia": referencia})

    async def interpretar_webhook(self, cuerpo: bytes, headers: Mapping[str, str], query: Mapping[str, str]) -> EventoPago | None:
        secreto = self._s.mercadopago_webhook_secret
        if not secreto:
            raise ProveedorNoConfiguradoError(faltan=["MERCADOPAGO_WEBHOOK_SECRET"])
        try:
            json_cuerpo = json.loads(cuerpo) if cuerpo else {}
        except ValueError as exc:
            raise WebhookInvalidoError() from exc
        data_id = str(query.get("data.id") or (json_cuerpo.get("data") or {}).get("id") or "")
        if not data_id:
            raise WebhookInvalidoError()
        partes = dict(p.split("=", 1) for p in headers.get("x-signature", "").split(",") if "=" in p)
        ts, v1 = partes.get("ts", "").strip(), partes.get("v1", "").strip()
        if not ts or not v1:
            raise FirmaWebhookInvalidaError()
        manifiesto = f"id:{data_id.lower() if data_id.isalnum() else data_id};"
        if headers.get("x-request-id"):
            manifiesto += f"request-id:{headers['x-request-id']};"
        manifiesto += f"ts:{ts};"
        esperado = hmac.new(secreto.encode(), manifiesto.encode(), hashlib.sha256).hexdigest()
        if not _igual(esperado, v1):
            raise FirmaWebhookInvalidaError()
        tipo = str(query.get("type") or json_cuerpo.get("type") or "")
        if tipo != "payment":
            return None
        # El webhook solo trae el id: el estado real se consulta a la API (nunca se confía en el cuerpo).
        resp = await self._llamar("GET", f"/v1/payments/{data_id}")
        if resp.status_code == 404:
            raise WebhookInvalidoError("Pago desconocido para Mercado Pago.")
        if resp.status_code != 200:
            raise PasarelaNoDisponibleError(f"HTTP {resp.status_code}", retry_after_s=5, circuito=self._circuito.estado)
        pago = resp.json()
        referencia = pago.get("external_reference")
        if not referencia:
            raise WebhookInvalidoError()
        estado = {"approved": APROBADO, "rejected": RECHAZADO, "cancelled": RECHAZADO}.get(str(pago.get("status")), PENDIENTE)
        monto = Decimal(str(pago["transaction_amount"])) if pago.get("transaction_amount") is not None else None
        return EventoPago(str(referencia), estado, str(pago.get("id")), monto, str(pago.get("status_detail")) if estado == RECHAZADO else None)

    async def aclose(self) -> None:
        await self._client.aclose()


def crear_proveedor(settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
    """Fábrica por PAYMENT_PROVIDER. Un valor desconocido falla al arrancar (mejor que cobrar mal)."""
    nombre = (settings.payment_provider or "simulador").strip().lower()
    if nombre == "simulador":
        return ProveedorSimulador()
    if nombre == "wompi":
        return ProveedorWompi(settings)
    if nombre == "mercadopago":
        return ProveedorMercadoPago(settings, transport)
    raise ValueError(f"PAYMENT_PROVIDER inválido: {settings.payment_provider!r} (simulador|wompi|mercadopago)")
