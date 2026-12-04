"""Motor async, fábrica de sesiones e inicialización del esquema."""

import asyncio  # asyncio.sleep: pausa no bloqueante entre reintentos
import logging  # logging: trazas de inicialización

from sqlalchemy import text  # text: SQL literal (advisory lock, catálogo)
from sqlalchemy.exc import DBAPIError  # Error base de driver/BD (conexión, permisos...)
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine  # Piezas async de SQLAlchemy

from .config import Settings  # Configuración
from .models import Base  # Base declarativa con todas las tablas registradas

logger = logging.getLogger(__name__)  # Logger del módulo

LOCK_INICIALIZACION_ID = 727_002  # Clave arbitraria del advisory lock (distinta a la de pedidos: 727_001)


def create_engine(settings: Settings) -> AsyncEngine:  # Crea el engine según el tipo de BD
    if settings.database_url.startswith("sqlite"):  # Tests: SQLite no admite parámetros de pool
        return create_async_engine(settings.database_url)  # Engine simple
    return create_async_engine(  # PostgreSQL con pool configurado
        settings.database_url,  # DSN
        pool_size=settings.db_pool_size,  # Conexiones permanentes
        max_overflow=settings.db_max_overflow,  # Conexiones extra
        pool_pre_ping=True,  # Verifica la conexión antes de usarla
        pool_recycle=1800,  # Recicla conexiones cada 30 min
    )  # Fin de create_async_engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker:  # Fábrica de sesiones
    # expire_on_commit=False: los objetos siguen legibles tras el commit (se serializan a JSON).
    return async_sessionmaker(engine, expire_on_commit=False)  # Sesiones que no expiran atributos al hacer commit


async def init_db(engine: AsyncEngine, settings: Settings, intentos: int | None = None) -> None:  # Crea esquema y tablas de forma idempotente
    """Crea tablas si no existen, esperando a que PostgreSQL acepte conexiones."""
    max_intentos = intentos or settings.db_init_max_attempts  # Intentos explícitos o los de Settings
    for n in range(1, max_intentos + 1):  # Reintentos numerados desde 1
        try:  # Intento completo en una sola transacción
            async with engine.begin() as conn:  # begin(): commit automático al salir sin error
                if engine.dialect.name == "postgresql":  # Solo PostgreSQL tiene advisory locks y esquemas
                    await conn.execute(text("SELECT pg_advisory_xact_lock(:clave)"), {"clave": LOCK_INICIALIZACION_ID})  # Serializa arranques concurrentes hasta el commit
                    if settings.esquema:  # Si el servicio usa esquema propio
                        existe = (  # ¿Existe ya el esquema?
                            await conn.execute(text("SELECT 1 FROM pg_namespace WHERE nspname = :s"), {"s": settings.esquema})  # Catálogo de PostgreSQL
                        ).scalar_one_or_none()  # 1 o None
                        if existe is None:  # CREATE SCHEMA exige permiso CREATE en la BD aunque el esquema exista, por eso solo se ejecuta si falta
                            nombre = engine.dialect.identifier_preparer.quote_schema(settings.esquema)  # Identificador citado de forma segura
                            await conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {nombre}"))  # Crea el esquema
                await conn.run_sync(Base.metadata.create_all)  # CREATE TABLE IF NOT EXISTS de pagos y reembolsos (+ índices y checks)
            logger.info("db_inicializada", extra={"esquema": settings.esquema})  # Éxito
            return  # Fin
        except (DBAPIError, OSError) as exc:  # BD aún no disponible, permisos, red...
            logger.warning("db_no_disponible", extra={"intento": n, "error": str(exc)[:200]})  # Aviso con el intento
            if n == max_intentos:  # Último intento
                raise  # Propaga: el arranque falla y Docker reinicia el contenedor
            await asyncio.sleep(settings.db_init_retry_delay_s)  # Espera antes de reintentar
