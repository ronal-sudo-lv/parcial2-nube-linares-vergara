"""PasarelaACL: adaptador HTTP hacia la pasarela externa con resiliencia.

Capas (de afuera hacia adentro) en cada llamada:
    tenacity (reintentos + backoff exponencial)
        -> pybreaker (Circuit Breaker, por intento)
            -> httpx.AsyncClient (timeouts explícitos de conexión/lectura/escritura/pool)

Traducción (anti-corrupción):
    dominio                         pasarela
    ------------------------------  ----------------------------------------
    monto_cop: Decimal              amount_in_cents: int  (x100)
    referencia (Idempotency-Key)    merchant_reference + cabecera Idempotency-Key
    aprobado=True                   200 {"status": "APPROVED", transaction_id}
    aprobado=False                  402 {"status": "DECLINED", decline_code}
    PasarelaTransitoriaError        timeout / error de red / 5xx / 408 / 429
    PasarelaErrorPermanente         otro 4xx o cuerpo ilegible
    PasarelaNoDisponibleError       circuito abierto o reintentos agotados (degradado)

Un rechazo de negocio (402) NO es un fallo de infraestructura: no se reintenta y no
cuenta para abrir el circuito.
"""

import logging  # Logs de reintentos
from decimal import Decimal  # Dinero exacto
from typing import Any  # Tipos

import httpx  # Cliente HTTP async
import pybreaker  # Para capturar CircuitBreakerError
from tenacity import (  # Reintentos
    AsyncRetrying,  # Reintentos para corrutinas
    before_sleep_log,  # Log antes de cada espera
    retry_if_exception_type,  # Reintenta según el tipo de excepción
    stop_after_attempt,  # Límite de intentos
    wait_exponential,  # Backoff exponencial
)  # Fin de imports de tenacity

from ..config import Settings  # Configuración
from .circuito import CircuitoAsync  # Circuit Breaker asyncio
from .puerto import (  # Tipos del dominio
    PasarelaErrorPermanente,  # Error definitivo
    PasarelaNoDisponibleError,  # Respuesta degradada
    PasarelaTransitoriaError,  # Error reintentable
    ResultadoCobro,  # Resultado de cobro
    ResultadoReembolso,  # Resultado de reembolso
    SolicitudCobro,  # Petición de cobro
    SolicitudReembolso,  # Petición de reembolso
)  # Fin de imports del puerto

logger = logging.getLogger(__name__)  # Logger del módulo


def _a_centavos(monto: Decimal) -> int:  # Pesos -> centavos enteros
    return int((monto * 100).to_integral_value())  # Multiplica por 100 y redondea a entero


class PasarelaACL:  # Adaptador HTTP que implementa PasarelaPort
    def __init__(  # Construye el cliente HTTP y el circuito
        self,  # Instancia
        settings: Settings,  # Configuración
        *,  # Lo siguiente solo por nombre
        transport: httpx.AsyncBaseTransport | None = None,  # Transporte alternativo (tests)
    ) -> None:  # Sin retorno
        self._s = settings  # Guarda la configuración
        self._client = httpx.AsyncClient(  # Cliente HTTP reutilizable
            base_url=settings.pasarela_base_url,  # URL base de la pasarela (http://pagos-service:8002/pasarela-sim/v1)
            timeout=httpx.Timeout(  # Timeouts explícitos
                connect=settings.pasarela_timeout_conexion_s,  # Conexión
                read=settings.pasarela_timeout_lectura_s,  # Lectura
                write=2.0,  # Escritura
                pool=1.0,  # Espera por conexión del pool
            ),  # Fin de Timeout
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=10),  # Límites del pool
            headers={"User-Agent": "techcore-pagos/1.0", "Accept": "application/json"},  # Cabeceras por defecto
            transport=transport,  # Transporte (None = real)
        )  # Fin de AsyncClient
        self._circuito = CircuitoAsync(  # Circuit Breaker
            "pasarela", settings.breaker_fail_max, settings.breaker_reset_timeout_s  # Nombre y umbrales
        )  # Fin de CircuitoAsync

    # ------------------------------------------------------------------ API
    async def cobrar(self, solicitud: SolicitudCobro) -> ResultadoCobro:  # Ejecuta un cobro
        payload = {  # Cuerpo en el idioma de la pasarela
            "merchant_reference": solicitud.referencia,  # Referencia = Idempotency-Key
            "amount_in_cents": _a_centavos(solicitud.monto_cop),  # Monto en centavos
            "currency": solicitud.moneda,  # Moneda
            "description": solicitud.descripcion,  # Descripción
        }  # Fin del payload
        resp = await self._ejecutar("/charges", payload, solicitud.referencia)  # POST con reintentos y breaker
        data = self._json(resp)  # Cuerpo JSON (o {})
        if resp.status_code in (200, 201) and data.get("status") == "APPROVED":  # Aprobado
            return ResultadoCobro(True, data.get("transaction_id"), None, data.get("sandbox_mode"))  # Traduce al dominio
        if resp.status_code == 402 or data.get("status") == "DECLINED":  # Rechazo de negocio
            return ResultadoCobro(  # Resultado rechazado
                False,  # No aprobado
                data.get("transaction_id"),  # Id externo
                data.get("decline_code") or "RECHAZADO",  # Código de rechazo
                data.get("sandbox_mode"),  # Modo
            )  # Fin de ResultadoCobro
        raise PasarelaErrorPermanente(f"Respuesta no soportada de la pasarela: HTTP {resp.status_code}")  # Respuesta inesperada

    async def reembolsar(self, solicitud: SolicitudReembolso) -> ResultadoReembolso:  # Ejecuta un reembolso
        payload = {  # Cuerpo en el idioma de la pasarela
            "merchant_reference": solicitud.referencia,  # Referencia
            "transaction_id": solicitud.referencia_pago_externa,  # Cobro original
            "amount_in_cents": _a_centavos(solicitud.monto_cop),  # Monto en centavos
            "reason": solicitud.motivo,  # Motivo
        }  # Fin del payload
        resp = await self._ejecutar("/refunds", payload, solicitud.referencia)  # POST con reintentos y breaker
        data = self._json(resp)  # Cuerpo JSON
        if resp.status_code in (200, 201) and data.get("status") == "REFUNDED":  # Reembolsado
            return ResultadoReembolso(True, data.get("refund_id"))  # Éxito
        if resp.status_code == 402 or data.get("status") == "REFUND_DECLINED":  # Rechazado
            return ResultadoReembolso(False, data.get("refund_id"), data.get("decline_code") or "REEMBOLSO_RECHAZADO")  # Fallo de negocio
        raise PasarelaErrorPermanente(f"Respuesta no soportada de la pasarela: HTTP {resp.status_code}")  # Respuesta inesperada

    def estado_circuito(self) -> dict[str, Any]:  # Foto del circuito
        return self._circuito.instantanea()  # Delegado

    def reiniciar_circuito(self) -> None:  # Cierra el circuito a la fuerza
        self._circuito.reiniciar()  # Delegado

    async def aclose(self) -> None:  # Cierra el cliente HTTP
        await self._client.aclose()  # Libera conexiones

    # ------------------------------------------------------------ internos
    @staticmethod  # No usa self
    def _json(resp: httpx.Response) -> dict[str, Any]:  # Respuesta -> dict seguro
        try:  # El cuerpo puede no ser JSON
            data = resp.json()  # Decodifica
            return data if isinstance(data, dict) else {}  # Solo objetos JSON
        except ValueError:  # Cuerpo ilegible
            return {}  # Diccionario vacío

    async def _ejecutar(self, ruta: str, payload: dict[str, Any], clave: str) -> httpx.Response:  # Reintentos + breaker
        """Reintentos (tenacity) + Circuit Breaker; traduce todo a errores del dominio."""
        reintentos = AsyncRetrying(  # Política de reintentos
            stop=stop_after_attempt(self._s.pasarela_max_intentos),  # Máximo de intentos
            wait=wait_exponential(multiplier=self._s.pasarela_backoff_base_s, max=self._s.pasarela_backoff_max_s),  # Backoff exponencial acotado
            retry=retry_if_exception_type(PasarelaTransitoriaError),  # el circuito abierto NO se reintenta
            before_sleep=before_sleep_log(logger, logging.WARNING),  # Log antes de esperar
            reraise=True,  # Relanza el último error original
        )  # Fin de AsyncRetrying
        try:  # Ejecuta con traducción de errores
            return await reintentos(self._intento, ruta, payload, clave)  # Llama a _intento con reintentos
        except pybreaker.CircuitBreakerError as exc:  # Circuito abierto
            raise PasarelaNoDisponibleError(  # Respuesta degradada
                "CIRCUITO_ABIERTO",  # Motivo
                retry_after_s=self._circuito.retry_after_s(),  # Espera sugerida
                circuito=self._circuito.estado,  # Estado actual
            ) from exc  # Conserva la causa
        except PasarelaTransitoriaError as exc:  # Reintentos agotados
            raise PasarelaNoDisponibleError(  # Respuesta degradada
                f"REINTENTOS_AGOTADOS: {exc}",  # Motivo con el último error
                retry_after_s=self._circuito.retry_after_s(),  # Espera sugerida
                circuito=self._circuito.estado,  # Estado actual
            ) from exc  # Conserva la causa

    async def _intento(self, ruta: str, payload: dict[str, Any], clave: str) -> httpx.Response:  # Un intento individual
        self._circuito.permitir()  # CircuitBreakerError si está abierto (fail-fast)
        try:  # Envía la petición
            resp = await self._enviar(ruta, payload, clave)  # POST real
        except PasarelaTransitoriaError as exc:  # Fallo de infraestructura
            self._circuito.registrar_fallo(exc)  # Cuenta para abrir el circuito
            raise  # Deja que tenacity decida reintentar
        self._circuito.registrar_exito()  # la pasarela respondió (aunque sea 402/4xx)
        return resp  # Respuesta

    async def _enviar(self, ruta: str, payload: dict[str, Any], clave: str) -> httpx.Response:  # POST HTTP puro
        try:  # Captura errores de red
            resp = await self._client.post(ruta, json=payload, headers={"Idempotency-Key": clave})  # Envía con la llave de idempotencia
        except httpx.TimeoutException as exc:  # Timeout
            raise PasarelaTransitoriaError(f"timeout: {type(exc).__name__}") from exc  # Reintentable
        except httpx.TransportError as exc:  # ConnectError, reset, DNS...
            raise PasarelaTransitoriaError(f"error de red: {type(exc).__name__}") from exc  # Reintentable
        if resp.status_code >= 500 or resp.status_code in (408, 429):  # Errores temporales del servidor
            raise PasarelaTransitoriaError(f"HTTP {resp.status_code}")  # Reintentable
        return resp  # Respuesta válida (2xx/402/otros 4xx)
