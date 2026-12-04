import asyncio  # asyncio.sleep: pausa no bloqueante entre reintentos de inicialización
import logging  # logging: registra avisos de reintento y resultado de la inicialización
import os  # os.getenv: permite que DATABASE_URL del entorno tenga prioridad sobre Settings
from collections.abc import AsyncIterator  # Tipo de retorno del generador asíncrono get_db_session
from fastapi import Request  # Request: da acceso a app.state dentro de la dependencia
from sqlalchemy import MetaData, event, text  # MetaData: catálogo de tablas; event: hooks de conexión; text: SQL literal
from sqlalchemy.exc import DBAPIError  # Error base de driver/BD (conexión caída, permisos, etc.)
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine  # Piezas async de SQLAlchemy 2.x
from sqlalchemy.orm import DeclarativeBase  # Clase base para declarar los modelos ORM

from app.config import get_settings  # Acceso a la configuración centralizada

logger = logging.getLogger(__name__)  # Logger del módulo (hereda el formato JSON del root)
settings = get_settings()  # Settings ya cargado al importar (se necesita el esquema para el MetaData)
naming_convention = {  # Convención de nombres para constraints: hace los nombres deterministas y evita choques
    "ix": "ix_%(column_0_label)s",  # Índices: ix_<tabla>_<columna>
    "uq": "uq_%(table_name)s_%(column_0_name)s",  # Unique: uq_<tabla>_<columna>
    "ck": "ck_%(table_name)s_%(constraint_name)s",  # Check: ck_<tabla>_<nombre>
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",  # Foreign key: fk_<tabla>_<col>_<tabla_ref>
    "pk": "pk_%(table_name)s",  # Primary key: pk_<tabla>
}  # Fin de la convención

LOCK_INICIALIZACION_ID = 727_003  # Clave arbitraria (bigint) del advisory lock que serializa la creación de tablas entre procesos


class Base(DeclarativeBase):  # Base declarativa común: todos los modelos heredan de aquí
    metadata = MetaData(naming_convention=naming_convention, schema=settings.db_schema or None)  # Todas las tablas viven en catalogo_schema por defecto


def create_engine_and_session(  # Construye el engine async y la fábrica de sesiones
    database_url: str | None = None,  # DSN explícito (tests); None = usar entorno/Settings
    schema: str | None = None,  # Esquema para el search_path; None = el de Settings
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:  # Devuelve (engine, fábrica de sesiones)
    url = database_url or os.getenv("DATABASE_URL") or settings.database_url  # Prioridad: argumento > variable de entorno > Settings
    target_schema = schema or settings.db_schema  # Esquema objetivo del search_path
    is_sqlite = url.startswith("sqlite")  # En tests se usa SQLite, que no soporta pool ni search_path

    engine_kwargs: dict = {"echo": False, "future": True}  # Opciones base: sin eco SQL, API 2.0
    if not is_sqlite:  # Solo para PostgreSQL
        engine_kwargs["pool_pre_ping"] = True  # Verifica la conexión antes de usarla (evita conexiones muertas tras reinicios de Postgres)
        engine_kwargs["pool_size"] = 5  # Conexiones permanentes del pool
        engine_kwargs["max_overflow"] = 5  # Conexiones extra temporales bajo carga (máx 10 por servicio)

    engine = create_async_engine(url, **engine_kwargs)  # Crea el engine (no abre conexión todavía)

    if not is_sqlite:  # El search_path solo aplica a PostgreSQL
        @event.listens_for(engine.sync_engine, "connect")  # Hook: se ejecuta cada vez que el pool abre una conexión física nueva
        def set_search_path(dbapi_connection, _connection_record) -> None:  # Recibe la conexión cruda del driver
            cursor = dbapi_connection.cursor()  # Cursor temporal para ejecutar SQL directo
            cursor.execute(f"SET search_path TO {target_schema}, public")  # Fija el esquema por defecto de la sesión
            cursor.close()  # Libera el cursor

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)  # Fábrica de sesiones; expire_on_commit=False evita recargas tras commit
    return engine, session_factory  # Entrega ambos objetos al llamador


engine, async_session_factory = create_engine_and_session()  # Engine y fábrica globales usadas por la app en producción


async def inicializar_esquema(  # Crea esquema y tablas de forma idempotente y segura ante arranques concurrentes
    db_engine: AsyncEngine,  # Engine contra el que se crean los objetos
    schema: str | None,  # Nombre del esquema a garantizar
    max_attempts: int = 10,  # Reintentos totales si la BD aún no responde
    retry_delay_s: float = 2.0,  # Pausa entre reintentos
) -> None:  # No devuelve nada; lanza la última excepción si agota los intentos
    from app import models  # noqa: F401  # Import tardío: registra Producto/MovimientoInventario en Base.metadata (evita import circular)

    if db_engine.dialect.name != "postgresql":  # SQLite (tests) crea sus tablas por su cuenta
        return  # No hay nada que hacer fuera de PostgreSQL

    for attempt in range(1, max_attempts + 1):  # Bucle de reintentos numerados desde 1
        try:  # Intenta la inicialización completa en UNA transacción
            async with db_engine.begin() as conn:  # begin(): abre transacción y hace commit al salir sin error
                await conn.execute(text("SELECT pg_advisory_xact_lock(:clave)"), {"clave": LOCK_INICIALIZACION_ID})  # Lock transaccional: otros procesos esperan aquí hasta nuestro commit
                if schema:  # Solo si el servicio usa esquema propio
                    existe = (  # Consulta si el esquema ya existe
                        await conn.execute(text("SELECT 1 FROM pg_namespace WHERE nspname = :s"), {"s": schema})  # Catálogo de PostgreSQL: un esquema por fila
                    ).scalar_one_or_none()  # 1 si existe, None si no
                    if existe is None:  # Solo se crea si falta (CREATE SCHEMA exige permiso CREATE en la BD aunque exista)
                        nombre = conn.dialect.identifier_preparer.quote_schema(schema)  # Cita el identificador de forma segura
                        await conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {nombre}"))  # Crea el esquema (idempotente)
                await conn.run_sync(Base.metadata.create_all)  # CREATE TABLE IF NOT EXISTS de productos y movimientos_inventario (checkfirst=True)
            logger.info("Esquema y tablas verificados", extra={"extra_fields": {"schema": schema, "attempt": attempt}})  # Traza de éxito
            return  # Inicialización terminada
        except (OSError, DBAPIError) as exc:  # Conexión rechazada, BD arrancando, permisos, etc.
            if attempt >= max_attempts:  # Último intento fallido
                logger.error("No se pudo inicializar el esquema", extra={"extra_fields": {"error": str(exc)}})  # Deja evidencia en logs
                raise  # Propaga: el arranque falla y Docker reinicia el contenedor
            logger.warning(  # Aviso de reintento
                "Inicialización de esquema fallida; se reintenta",  # Mensaje legible
                extra={"extra_fields": {"attempt": attempt, "max_attempts": max_attempts, "error": str(exc)}},  # Contexto estructurado
            )  # Fin del aviso
            await asyncio.sleep(retry_delay_s)  # Espera antes del siguiente intento sin bloquear el event loop


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:  # Dependencia FastAPI: una sesión por petición
    factory = getattr(request.app.state, "session_factory", async_session_factory)  # Usa la fábrica de la app (tests la sustituyen) o la global
    async with factory() as session:  # Abre la sesión y garantiza su cierre/rollback al terminar la petición
        yield session  # Entrega la sesión al endpoint
