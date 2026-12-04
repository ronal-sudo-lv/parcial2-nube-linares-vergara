"""Administración de la pasarela simulada y del Circuit Breaker (rol admin).

Sirve para la sustentación: cambiar el modo en caliente, provocar la apertura del circuito
y verificar su estado/contadores.
"""

from fastapi import APIRouter, Depends, Request  # Router, dependencias y petición

from ..acl.puerto import PasarelaPort  # Interfaz de pasarela
from ..schemas import ConfigPasarelaIn  # Cuerpo de PUT
from ..security import ROL_ADMIN, requiere_roles  # RBAC

router = APIRouter(prefix="/admin/pasarela", tags=["admin"], dependencies=[Depends(requiere_roles(ROL_ADMIN))])  # Todas las rutas exigen rol admin


def _vista(request: Request) -> dict:  # Estado combinado simulador + circuito
    cfg = request.app.state.simulador.config  # Configuración viva del simulador
    pasarela: PasarelaPort = request.app.state.pasarela  # Pasarela
    return {  # Respuesta
        "simulador": {  # Parte del simulador
            "modo": cfg.modo.value,  # Modo
            "latencia_lenta_ms": cfg.latencia_lenta_ms,  # Latencia
            "fallos_transitorios": cfg.fallos_transitorios,  # Fallos
        },  # Fin del simulador
        "circuito": pasarela.estado_circuito(),  # Estado del Circuit Breaker
    }  # Fin de la respuesta


@router.get("", summary="Modo del simulador y estado del Circuit Breaker")  # GET /admin/pasarela
async def estado(request: Request) -> dict:  # Handler
    return _vista(request)  # Devuelve la vista


@router.put("", summary="Cambiar modo/parámetros de la pasarela simulada")  # PUT /admin/pasarela
async def configurar(cambios: ConfigPasarelaIn, request: Request) -> dict:  # Handler
    cfg = request.app.state.simulador.config  # Configuración viva
    if cambios.modo is not None:  # Si se envió modo
        cfg.modo = cambios.modo  # Se aplica
    if cambios.latencia_lenta_ms is not None:  # Si se envió latencia
        cfg.latencia_lenta_ms = cambios.latencia_lenta_ms  # Se aplica
    if cambios.fallos_transitorios is not None:  # Si se enviaron fallos
        cfg.fallos_transitorios = cambios.fallos_transitorios  # Se aplica
    return _vista(request)  # Devuelve el nuevo estado


@router.post("/circuito/reiniciar", summary="Forzar el cierre del Circuit Breaker")  # POST /admin/pasarela/circuito/reiniciar
async def reiniciar_circuito(request: Request) -> dict:  # Handler
    request.app.state.pasarela.reiniciar_circuito()  # Cierra el circuito
    return _vista(request)  # Devuelve el estado
