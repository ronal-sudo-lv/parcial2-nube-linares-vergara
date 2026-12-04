"""API de pagos y reembolsos.

RBAC (mínimo privilegio):
  POST /payments                      cliente, admin
  GET  /payments/{id}, GET /payments  cliente (solo sus pagos), admin, operador
  POST /payments/{id}/refunds         admin
"""

import uuid  # Tipo UUID

from fastapi import APIRouter, Depends, Header, Query  # Router, dependencias, cabeceras y query
from fastapi.responses import JSONResponse  # Respuesta con código/cabeceras propios

from ..deps import obtener_servicio, validar_idempotency_key  # Dependencias compartidas
from ..schemas import ErrorOut, PagoCrear, PagoOut, ReembolsoCrear, ReembolsoOut  # Contratos
from ..security import ROL_ADMIN, ROL_CLIENTE, ROL_OPERADOR, Principal, requiere_roles  # RBAC
from ..service import PagoService, Resultado  # Servicio y resultado

router = APIRouter(tags=["pagos"])  # Router de pagos


def _responder(r: Resultado) -> JSONResponse:  # Resultado -> respuesta HTTP
    cabeceras = {"Idempotent-Replay": "true"} if r.replay else None  # Marca las repeticiones
    return JSONResponse(content=r.body, status_code=r.status_visible, headers=cabeceras)  # Cuerpo y código visibles


_ERRORES = {  # Respuestas de error documentadas en OpenAPI
    400: {"model": ErrorOut, "description": "Idempotency-Key ausente o inválida"},  # 400
    401: {"model": ErrorOut, "description": "Token ausente/ inválido"},  # 401
    403: {"model": ErrorOut, "description": "Rol insuficiente"},  # 403
    409: {"model": ErrorOut, "description": "Operación en curso / orden ya pagada"},  # 409
    422: {"model": ErrorOut, "description": "Llave reutilizada con otro cuerpo / validación"},  # 422
    503: {"model": ErrorOut, "description": "Pasarela no disponible (respuesta degradada, reintentable)"},  # 503
}  # Fin de _ERRORES


@router.post(  # POST /payments
    "/payments",  # Ruta
    status_code=201,  # Código por defecto
    summary="Procesar pago idempotente",  # Resumen
    responses={201: {"model": PagoOut}, 200: {"model": PagoOut, "description": "Repetición idempotente"},  # Respuestas OK
               402: {"model": PagoOut, "description": "Pago rechazado por la pasarela"}, **_ERRORES},  # Rechazo + errores
)  # Fin del decorador
async def crear_pago(  # Handler
    cmd: PagoCrear,  # Cuerpo validado
    principal: Principal = Depends(requiere_roles(ROL_CLIENTE, ROL_ADMIN)),  # Solo cliente o admin
    servicio: PagoService = Depends(obtener_servicio),  # Servicio
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),  # Cabecera Idempotency-Key
) -> JSONResponse:  # Respuesta
    key = validar_idempotency_key(idempotency_key)  # 400 si falta o es inválida
    return _responder(await servicio.crear_pago(cmd, key, principal))  # Ejecuta y responde


@router.get(  # GET /payments/{pago_id}
    "/payments/{pago_id}",  # Ruta
    response_model=PagoOut,  # Modelo de respuesta
    summary="Consultar un pago",  # Resumen
    responses={404: {"model": ErrorOut}, **{k: v for k, v in _ERRORES.items() if k in (401, 403)}},  # 404 + 401/403
)  # Fin del decorador
async def obtener_pago(  # Handler
    pago_id: uuid.UUID,  # Id del pago
    principal: Principal = Depends(requiere_roles(ROL_CLIENTE, ROL_ADMIN, ROL_OPERADOR)),  # Cualquier rol válido
    servicio: PagoService = Depends(obtener_servicio),  # Servicio
) -> dict:  # Pago serializado
    return await servicio.obtener_pago(pago_id, principal)  # Un cliente solo ve los suyos


@router.get(  # GET /payments?orden_id=
    "/payments",  # Ruta
    response_model=list[PagoOut],  # Lista de pagos
    summary="Listar pagos de una orden",  # Resumen
)  # Fin del decorador
async def listar_pagos(  # Handler
    orden_id: uuid.UUID = Query(description="Identificador de la orden"),  # Parámetro obligatorio
    principal: Principal = Depends(requiere_roles(ROL_CLIENTE, ROL_ADMIN, ROL_OPERADOR)),  # Cualquier rol válido
    servicio: PagoService = Depends(obtener_servicio),  # Servicio
) -> list[dict]:  # Lista serializada
    return await servicio.listar_por_orden(orden_id, principal)  # Un cliente solo ve los suyos


@router.post(  # POST /payments/{pago_id}/refunds
    "/payments/{pago_id}/refunds",  # Ruta
    status_code=201,  # Código por defecto
    summary="Reembolsar (total o parcial) un pago aprobado",  # Resumen
    responses={201: {"model": ReembolsoOut}, 402: {"model": ReembolsoOut, "description": "Reembolso rechazado"},  # Respuestas OK/402
               404: {"model": ErrorOut}, **_ERRORES},  # 404 + errores
)  # Fin del decorador
async def reembolsar(  # Handler
    pago_id: uuid.UUID,  # Id del pago
    cmd: ReembolsoCrear,  # Cuerpo validado
    principal: Principal = Depends(requiere_roles(ROL_ADMIN)),  # Solo admin
    servicio: PagoService = Depends(obtener_servicio),  # Servicio
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),  # Cabecera Idempotency-Key
) -> JSONResponse:  # Respuesta
    key = validar_idempotency_key(idempotency_key)  # 400 si falta o es inválida
    return _responder(await servicio.reembolsar(pago_id, cmd, key, principal))  # Ejecuta y responde
