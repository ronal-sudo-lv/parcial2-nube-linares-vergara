"""Punto de entrada de catalogo-service (FastAPI).

Lectura pública (el catálogo es la vitrina de la tienda). Escritura solo `admin`.
Reservar/liberar stock: roles `servicio` (pedidos-service) y `admin`.
"""
import asyncio
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from opentelemetry import trace
from redis.asyncio import Redis
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import __version__
from app.config import Settings, get_settings
from app.database import async_session_factory, engine, inicializar_esquema
from app.deps import get_session
from app.inventario import InventarioError, InventarioService
from app.logging_config import configure_logging, trace_id_var
from app.models import MovimientoInventario, Producto, utc_now
from app.schemas import (
    MovimientoIn, MovimientoOut, ProductoActualizar, ProductoCrear, ProductoOut, ProductoPagina,
)
from app.security import Actor, bearer_scheme, decode_token, extract_actor_from_claims, requiere_roles
from app.seed import sembrar_si_vacio
from app.telemetry import configurar_telemetria

logger = logging.getLogger(__name__)


def _extract_trace_id(request: Request) -> str:
    partes = request.headers.get("traceparent", "").split("-")
    if len(partes) == 4 and len(partes[1]) == 32:
        return partes[1].lower()
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        return f"{ctx.trace_id:032x}"
    return uuid.uuid4().hex


async def actor_opcional(request: Request) -> Actor | None:
    """Actor si hay un token válido; None si no hay token o es inválido (lectura pública)."""
    credenciales = await bearer_scheme(request)
    if credenciales is None or not credenciales.credentials:
        return None
    try:
        return extract_actor_from_claims(decode_token(credenciales.credentials, request.app.state.settings))
    except Exception:
        return None


def create_app(
    custom_settings: Settings | None = None,
    custom_session_factory: async_sessionmaker[AsyncSession] | None = None,
    custom_redis=None,
    enable_seed: bool | None = None,
) -> FastAPI:
    settings = custom_settings or get_settings()
    configure_logging(settings.log_level)
    session_factory = custom_session_factory or async_session_factory
    inventario = InventarioService(session_factory, custom_redis, settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.session_factory = session_factory
        redis_client = custom_redis
        owns_redis = False
        try:
            if custom_session_factory is None:  # Ejecución real: crea esquema/tablas con advisory lock
                await inicializar_esquema(engine, settings.db_schema, settings.db_init_max_attempts, settings.db_init_retry_delay_s)
            if redis_client is None and settings.redis_url:
                redis_client = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2.0, socket_connect_timeout=2.0)
                owns_redis = True
            app.state.redis = redis_client
            inventario.usar_redis(redis_client)
            hacer_seed = settings.seed_enabled if enable_seed is None else enable_seed
            if hacer_seed:
                await sembrar_si_vacio(session_factory)
            yield
        finally:
            if owns_redis and redis_client is not None:
                await redis_client.aclose()
            if custom_session_factory is None:
                await engine.dispose()
            provider = getattr(app.state, "tracer_provider", None)
            if provider is not None:
                provider.shutdown()

    app = FastAPI(title="TechCore Cloud - Catálogo Service", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.redis = custom_redis
    app.state.inventario = inventario

    @app.middleware("http")
    async def trace_middleware(request: Request, call_next):
        tid = _extract_trace_id(request)
        token = trace_id_var.set(tid)
        try:
            response: Response = await call_next(request)
            response.headers["X-Trace-Id"] = tid
            return response
        finally:
            trace_id_var.reset(token)

    # CORS al final = capa más externa: también responde los preflight OPTIONS del navegador.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_lista,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        expose_headers=["X-Trace-Id"],
    )
    app.state.tracer_provider = configurar_telemetria(app, settings, engine)

    @app.exception_handler(InventarioError)
    async def _inventario(_: Request, exc: InventarioError) -> JSONResponse:
        return JSONResponse(
            {"detail": {"codigo": exc.codigo, "mensaje": exc.mensaje, **exc.detalle}},
            status_code=exc.http_status,
        )

    @app.get("/health")
    async def health(request: Request):
        redis_ok = False
        cliente = getattr(request.app.state, "redis", None)
        if cliente is not None:
            try:
                redis_ok = bool(await cliente.ping())
            except Exception:
                redis_ok = False
        db_ok = False
        try:
            async with request.app.state.session_factory() as s:
                await s.execute(text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False
        return {"status": "ok", "service": settings.service_name, "redis": redis_ok, "db": db_ok}

    @app.get("/productos", response_model=ProductoPagina)
    async def listar_productos(
        categoria: str | None = Query(default=None, pattern="^(cosmeticos|peluches)$"),
        q: str | None = Query(default=None, min_length=1, max_length=80),
        pagina: int = Query(default=1, ge=1),
        por_pagina: int = Query(default=12, ge=1, le=100),
        incluir_inactivos: bool = False,
        actor: Actor | None = Depends(actor_opcional),
        session: AsyncSession = Depends(get_session),
    ):
        filtros = []
        if not (incluir_inactivos and actor is not None and actor.has_role("admin", "operador", "servicio")):
            filtros.append(Producto.activo.is_(True))
        if categoria:
            filtros.append(Producto.categoria == categoria)
        if q:
            patron = f"%{q.lower()}%"
            filtros.append(or_(func.lower(Producto.nombre).like(patron), func.lower(Producto.descripcion).like(patron), func.lower(Producto.sku).like(patron)))
        total = (await session.execute(select(func.count(Producto.id)).where(*filtros))).scalar_one()
        stmt = select(Producto).where(*filtros).order_by(Producto.nombre).offset((pagina - 1) * por_pagina).limit(por_pagina)
        items = list((await session.execute(stmt)).scalars())
        return ProductoPagina(items=items, total=total, pagina=pagina, por_pagina=por_pagina)

    @app.get("/productos/{producto_id}", response_model=ProductoOut)
    async def obtener_producto(
        producto_id: uuid.UUID,
        actor: Actor | None = Depends(actor_opcional),
        session: AsyncSession = Depends(get_session),
    ):
        producto = (await session.execute(select(Producto).where(Producto.id == producto_id))).scalar_one_or_none()
        if producto is None or (not producto.activo and not (actor and actor.has_role("admin", "operador", "servicio"))):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Producto no encontrado")
        return producto

    @app.post("/productos", response_model=ProductoOut, status_code=status.HTTP_201_CREATED)
    async def crear_producto(
        payload: ProductoCrear,
        _actor: Actor = Depends(requiere_roles("admin")),
        session: AsyncSession = Depends(get_session),
    ):
        producto = Producto(id=uuid.uuid4(), **payload.model_dump())
        session.add(producto)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Ya existe un producto con sku {payload.sku}") from None
        return producto

    @app.patch("/productos/{producto_id}", response_model=ProductoOut)
    async def actualizar_producto(
        producto_id: uuid.UUID,
        payload: ProductoActualizar,
        _actor: Actor = Depends(requiere_roles("admin")),
        session: AsyncSession = Depends(get_session),
    ):
        producto = (await session.execute(select(Producto).where(Producto.id == producto_id).with_for_update())).scalar_one_or_none()
        if producto is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Producto no encontrado")
        for campo, valor in payload.model_dump(exclude_unset=True).items():
            setattr(producto, campo, valor)
        producto.actualizado_en = utc_now()
        await session.commit()
        return producto

    @app.delete("/productos/{producto_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def eliminar_producto(
        producto_id: uuid.UUID,
        _actor: Actor = Depends(requiere_roles("admin")),
        session: AsyncSession = Depends(get_session),
    ):
        producto = (await session.execute(select(Producto).where(Producto.id == producto_id).with_for_update())).scalar_one_or_none()
        if producto is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Producto no encontrado")
        con_historial = (await session.execute(
            select(func.count(MovimientoInventario.id)).where(MovimientoInventario.producto_id == producto_id)
        )).scalar_one()
        if con_historial:  # Hay libro mayor de stock: se conserva y el producto se retira de la vitrina
            producto.activo = False
            producto.actualizado_en = utc_now()
        else:
            await session.delete(producto)
        await session.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post("/productos/{producto_id}/reservar", response_model=MovimientoOut)
    async def reservar(
        producto_id: uuid.UUID,
        payload: MovimientoIn,
        _actor: Actor = Depends(requiere_roles("servicio", "admin")),
    ):
        return await inventario.reservar(producto_id, payload.cantidad, payload.referencia)

    @app.post("/productos/{producto_id}/liberar", response_model=MovimientoOut)
    async def liberar(
        producto_id: uuid.UUID,
        payload: MovimientoIn,
        _actor: Actor = Depends(requiere_roles("servicio", "admin")),
    ):
        return await inventario.liberar(producto_id, payload.cantidad, payload.referencia)

    return app


app = create_app()
