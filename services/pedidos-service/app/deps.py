from fastapi import Depends, HTTPException, Request, status  # Depends: inyección; HTTPException: errores HTTP; Request: petición; status: códigos
from sqlalchemy.ext.asyncio import AsyncSession  # Tipo de la sesión de BD

from app.database import get_db_session  # Genera la sesión por petición
from app.security import Actor, get_current_actor  # Actor autenticado y su dependencia


async def get_session(session: AsyncSession = Depends(get_db_session)) -> AsyncSession:  # Dependencia que expone la sesión a los endpoints
    return session  # Devuelve la sesión inyectada


async def require_actor(actor: Actor = Depends(get_current_actor)) -> Actor:  # Exige estar autenticado (cualquier rol)
    return actor  # Si get_current_actor no lanzó 401, el actor es válido


async def require_staff_or_admin(actor: Actor = Depends(get_current_actor)) -> Actor:  # Exige rol admin u operador
    if not actor.has_role("admin", "operador"):  # Un "cliente" (o sin rol) no pasa
        raise HTTPException(  # Responde 403: autenticado pero sin permiso
            status_code=status.HTTP_403_FORBIDDEN,  # Código 403
            detail="Se requiere rol admin u operador para esta operación",  # Mensaje para el cliente de la API
        )  # Fin del error
    return actor  # Autorizado


def get_outbox_stream_name(request: Request) -> str:  # Dependencia: nombre del Redis Stream configurado
    return request.app.state.settings.outbox_stream  # Lee Settings guardado en app.state durante create_app/lifespan
