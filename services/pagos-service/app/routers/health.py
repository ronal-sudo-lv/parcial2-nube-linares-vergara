"""Sondas de vida y disponibilidad (sin autenticación, excluidas de la traza)."""

import logging  # Logging

from fastapi import APIRouter, Request  # Router y petición
from fastapi.responses import JSONResponse  # Respuesta con código variable
from sqlalchemy import text  # SQL literal para SELECT 1

router = APIRouter(tags=["salud"])  # Router de salud
logger = logging.getLogger(__name__)  # Logger del módulo


@router.get("/health", summary="Liveness")  # Sonda de vida (Docker HEALTHCHECK)
async def vivo() -> dict:  # Handler
    return {"status": "ok"}  # El proceso responde


@router.get("/health/ready", summary="Readiness (PostgreSQL y Redis)")  # Sonda de disponibilidad
async def listo(request: Request) -> JSONResponse:  # Handler
    comprobaciones: dict[str, str] = {}  # Resultado por dependencia
    try:  # Prueba PostgreSQL
        async with request.app.state.session_factory() as session:  # Sesión corta
            await session.execute(text("SELECT 1"))  # Consulta trivial
        comprobaciones["postgres"] = "ok"  # Responde
    except Exception as exc:  # noqa: BLE001  # Cualquier fallo
        logger.warning("readiness_postgres_fallo", extra={"error": str(exc)[:200]})  # Aviso
        comprobaciones["postgres"] = "error"  # No responde
    try:  # Prueba Redis
        await request.app.state.redis.ping()  # PING
        comprobaciones["redis"] = "ok"  # Responde
    except Exception as exc:  # noqa: BLE001  # Cualquier fallo
        logger.warning("readiness_redis_fallo", extra={"error": str(exc)[:200]})  # Aviso
        comprobaciones["redis"] = "error"  # No responde
    ok = all(v == "ok" for v in comprobaciones.values())  # ¿Todo bien?
    return JSONResponse(  # Respuesta
        {"status": "ok" if ok else "degradado", "dependencias": comprobaciones},  # Cuerpo
        status_code=200 if ok else 503,  # 503 si algo falla
    )  # Fin de JSONResponse
