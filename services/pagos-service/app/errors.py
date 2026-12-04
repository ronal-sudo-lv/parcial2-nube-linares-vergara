"""Errores de dominio -> respuestas HTTP uniformes {codigo, mensaje, detalle}."""

from typing import Any  # Any: detalle libre


class DominioError(Exception):  # Base de los errores de negocio
    codigo = "ERROR_DOMINIO"  # Código estable
    http_status = 400  # Estado HTTP asociado
    mensaje = "Error de dominio"  # Mensaje por defecto
    retry_after_s: int | None = None  # Segundos para la cabecera Retry-After (si aplica)

    def __init__(self, mensaje: str | None = None, **detalle: Any) -> None:  # Mensaje opcional + detalle por kwargs
        self.mensaje = mensaje or self.mensaje  # Usa el mensaje dado o el de la clase
        self.detalle = detalle  # Datos adicionales
        super().__init__(self.mensaje)  # Inicializa Exception


class IdempotencyKeyInvalidaError(DominioError):  # Falta o es inválida la cabecera Idempotency-Key
    codigo = "IDEMPOTENCY_KEY_INVALIDA"  # Código
    http_status = 400  # Petición mal formada
    mensaje = "Cabecera Idempotency-Key obligatoria (8-128 caracteres: letras, dígitos, . _ : -)."  # Mensaje


class IdempotencyConflictError(DominioError):  # Misma llave con cuerpo distinto
    codigo = "IDEMPOTENCY_KEY_REUTILIZADA"  # Código
    http_status = 422  # Entidad no procesable
    mensaje = "La Idempotency-Key ya se usó con un cuerpo de petición diferente."  # Mensaje


class OperacionEnProcesoError(DominioError):  # Otra petición idéntica sigue en curso
    codigo = "OPERACION_EN_PROCESO"  # Código
    http_status = 409  # Conflicto
    mensaje = "Hay una petición con la misma Idempotency-Key en curso. Reintenta en unos segundos."  # Mensaje
    retry_after_s = 2  # Reintentar en 2 s


class OrdenYaPagadaError(DominioError):  # La orden ya tiene pago APROBADO
    codigo = "ORDEN_YA_PAGADA"  # Código
    http_status = 409  # Conflicto
    mensaje = "La orden ya tiene un pago aprobado."  # Mensaje


class PagoNoEncontradoError(DominioError):  # El pago no existe (o no es del usuario)
    codigo = "PAGO_NO_ENCONTRADO"  # Código
    http_status = 404  # No encontrado
    mensaje = "Pago no encontrado."  # Mensaje


class PagoNoReembolsableError(DominioError):  # El pago no está APROBADO
    codigo = "PAGO_NO_REEMBOLSABLE"  # Código
    http_status = 409  # Conflicto
    mensaje = "Solo se pueden reembolsar pagos en estado APROBADO."  # Mensaje


class MontoReembolsoExcedidoError(DominioError):  # Monto mayor al saldo reembolsable
    codigo = "MONTO_REEMBOLSO_EXCEDIDO"  # Código
    http_status = 422  # Entidad no procesable
    mensaje = "El monto a reembolsar excede el saldo reembolsable del pago."  # Mensaje


class ProveedorNoConfiguradoError(DominioError):
    codigo = "PROVEEDOR_NO_CONFIGURADO"
    http_status = 503
    mensaje = "La pasarela de pagos no está configurada (faltan llaves en el entorno)."


class PedidosNoDisponibleError(DominioError):
    codigo = "PEDIDOS_NO_DISPONIBLE"
    http_status = 503
    mensaje = "No se pudo consultar el pedido. Reintenta en unos segundos."
    retry_after_s = 3


class OrdenNoEncontradaError(DominioError):
    codigo = "ORDEN_NO_ENCONTRADA"
    http_status = 404
    mensaje = "Pedido no encontrado."


class OrdenNoPagableError(DominioError):
    codigo = "ORDEN_NO_PAGABLE"
    http_status = 409
    mensaje = "El pedido no está pendiente de pago."


class SesionNoEncontradaError(DominioError):
    codigo = "SESION_NO_ENCONTRADA"
    http_status = 404
    mensaje = "Sesión de pago no encontrada."


class FirmaWebhookInvalidaError(DominioError):
    codigo = "FIRMA_WEBHOOK_INVALIDA"
    http_status = 401
    mensaje = "Firma del webhook inválida."


class WebhookInvalidoError(DominioError):
    codigo = "WEBHOOK_INVALIDO"
    http_status = 400
    mensaje = "Cuerpo del webhook inválido."


class SimulacionNoPermitidaError(DominioError):
    codigo = "SIMULACION_NO_PERMITIDA"
    http_status = 409
    mensaje = "El pago de prueba solo existe con PAYMENT_PROVIDER=simulador."
