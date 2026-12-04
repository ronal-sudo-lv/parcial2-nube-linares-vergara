"""Puerto del dominio hacia la pasarela de pagos (lado "limpio" del ACL).

El dominio de pagos solo conoce estos tipos. Nada del vocabulario de la pasarela
(centavos, APPROVED/DECLINED, transaction_id, códigos HTTP) cruza esta frontera.
"""

from dataclasses import dataclass  # Clases de datos
from decimal import Decimal  # Dinero exacto
from enum import Enum  # Enumeraciones
from typing import Any, Protocol  # Protocol: interfaz estructural


class ModoPasarela(str, Enum):  # Modos del simulador de pasarela
    NORMAL = "NORMAL"  # Aprueba de inmediato
    LENTO = "LENTO"  # Responde con latencia alta
    FALLO_TRANSITORIO = "FALLO_TRANSITORIO"  # Devuelve 503 las primeras N veces
    RECHAZO = "RECHAZO"  # Declina cobros y reembolsos


# ---- Peticiones / resultados del dominio ----
@dataclass(frozen=True)  # Inmutable
class SolicitudCobro:  # Petición de cobro del dominio
    referencia: str            # Idempotency-Key: también se envía a la pasarela
    monto_cop: Decimal  # Monto en pesos
    moneda: str = "COP"  # Moneda
    descripcion: str | None = None  # Texto opcional


@dataclass(frozen=True)  # Inmutable
class ResultadoCobro:  # Resultado de un cobro
    aprobado: bool  # True si se aprobó
    referencia_externa: str | None  # Id de transacción en la pasarela
    motivo_rechazo: str | None = None  # Código de rechazo (si aplica)
    modo: str | None = None    # solo informativo (la pasarela simulada lo reporta)


@dataclass(frozen=True)  # Inmutable
class SolicitudReembolso:  # Petición de reembolso del dominio
    referencia: str            # Idempotency-Key del reembolso
    referencia_pago_externa: str | None  # Id de transacción del cobro original
    monto_cop: Decimal  # Monto a devolver
    motivo: str  # Razón


@dataclass(frozen=True)  # Inmutable
class ResultadoReembolso:  # Resultado de un reembolso
    completado: bool  # True si se completó
    referencia_externa: str | None  # Id del reembolso en la pasarela
    motivo_fallo: str | None = None  # Código de fallo (si aplica)


# ---- Errores ----
class PasarelaError(Exception):  # Raíz de los errores de la pasarela
    """Base de errores de la pasarela."""


class PasarelaTransitoriaError(PasarelaError):  # Error temporal
    """Timeout, error de red o 5xx/429: reintentable y cuenta para el Circuit Breaker."""


class PasarelaErrorPermanente(PasarelaError):  # Error definitivo
    """Respuesta inválida o 4xx inesperado: no se reintenta."""


class PasarelaNoDisponibleError(PasarelaError):  # Respuesta degradada controlada
    """Respuesta DEGRADADA controlada: circuito abierto o reintentos agotados."""

    def __init__(self, motivo: str, *, retry_after_s: int = 5, circuito: str = "desconocido") -> None:  # Datos para la respuesta 503
        super().__init__(motivo)  # Inicializa Exception
        self.motivo = motivo  # Motivo legible
        self.retry_after_s = retry_after_s  # Segundos sugeridos para reintentar
        self.circuito = circuito  # Estado del circuito


class PasarelaPort(Protocol):  # Interfaz que debe cumplir cualquier pasarela
    async def cobrar(self, solicitud: SolicitudCobro) -> ResultadoCobro: ...  # Firma del Protocol; "..." es su cuerpo vacío (no es relleno)

    async def reembolsar(self, solicitud: SolicitudReembolso) -> ResultadoReembolso: ...  # Firma del Protocol; cuerpo vacío por diseño

    def estado_circuito(self) -> dict[str, Any]: ...  # Firma del Protocol; cuerpo vacío por diseño

    def reiniciar_circuito(self) -> None: ...  # Firma del Protocol; cuerpo vacío por diseño

    async def aclose(self) -> None: ...  # Firma del Protocol; cuerpo vacío por diseño
