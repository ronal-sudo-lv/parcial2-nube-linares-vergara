"""Checkout de la tienda web y webhook público de la pasarela.

RBAC:
  POST /pagos/checkout-session                 cliente (solo su pedido), admin
  GET  /pagos/checkout-session/{id}            cliente (solo la suya), admin, operador
  POST /pagos/checkout-session/{id}/simular    cliente, admin (solo PAYMENT_PROVIDER=simulador)
  POST /webhooks/pagos                         PÚBLICO: la autenticidad la da la firma de la pasarela
"""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ..security import ROL_ADMIN, ROL_CLIENTE, ROL_OPERADOR, Principal, requiere_roles

router = APIRouter(tags=["checkout"])


class CheckoutSessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pedido_id: uuid.UUID


class SimularIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resultado: Literal["aprobar", "rechazar"] = "aprobar"


@router.post("/pagos/checkout-session", summary="Crear sesión de pago para un pedido")
async def crear_sesion(cmd: CheckoutSessionIn, request: Request,
                       principal: Principal = Depends(requiere_roles(ROL_CLIENTE, ROL_ADMIN))) -> JSONResponse:
    vista, creada = await request.app.state.checkout.crear_sesion(cmd.pedido_id, principal)
    return JSONResponse(vista, status_code=201 if creada else 200)


@router.get("/pagos/checkout-session/{sesion_id}", summary="Estado de una sesión de pago")
async def obtener_sesion(sesion_id: uuid.UUID, request: Request,
                         principal: Principal = Depends(requiere_roles(ROL_CLIENTE, ROL_ADMIN, ROL_OPERADOR))) -> dict:
    return await request.app.state.checkout.obtener_sesion(sesion_id, principal)


@router.post("/pagos/checkout-session/{sesion_id}/simular", summary="Pago de prueba (solo simulador)")
async def simular(sesion_id: uuid.UUID, cmd: SimularIn, request: Request,
                  principal: Principal = Depends(requiere_roles(ROL_CLIENTE, ROL_ADMIN))) -> dict:
    return await request.app.state.checkout.simular(sesion_id, cmd.resultado, principal)


@router.post("/webhooks/pagos", summary="Webhook de la pasarela (público, firmado)")
async def webhook_pagos(request: Request) -> dict:
    cuerpo = await request.body()
    cabeceras = {k.lower(): v for k, v in request.headers.items()}
    evento = await request.app.state.proveedor.interpretar_webhook(cuerpo, cabeceras, dict(request.query_params))
    if evento is None:
        return {"resultado": "ignorado"}
    return await request.app.state.checkout.procesar_evento(evento)
