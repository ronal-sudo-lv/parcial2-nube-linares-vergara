"""Punto de entrada de pagos-service (FastAPI)."""

import logging  # Logging
import time  # Cronómetro del access log
from contextlib import asynccontextmanager  # Gestor de contexto async para el lifespan

from fastapi import FastAPI, Request  # Núcleo de FastAPI
from fastapi.encoders import jsonable_encoder  # Serializa los errores de validación
from fastapi.exceptions import RequestValidationError  # Error de validación del cuerpo/parámetros
from fastapi.middleware.cors import CORSMiddleware  # CORS para la tienda web
from fastapi.responses import JSONResponse  # Respuesta JSON explícita
from starlette.exceptions import HTTPException as StarletteHTTPException  # HTTPException base (401/403/404/405)
from opentelemetry import trace  # Para leer el trace id activo
from redis.asyncio import Redis  # Cliente Redis async

from . import __version__  # Versión del servicio
from .acl.pasarela_http import PasarelaACL  # Adaptador HTTP de la pasarela
from .acl.proveedores import crear_proveedor  # Proveedor de checkout (simulador|wompi|mercadopago)
from .acl.puerto import PasarelaNoDisponibleError, PasarelaErrorPermanente, PasarelaPort  # Errores y puerto
from .acl.simulador import EstadoSimulador  # Estado del simulador
from .acl.simulador import router as router_simulador  # Rutas del simulador
from .config import Settings, get_settings  # Configuración
from .checkout_service import CheckoutService  # Sesiones de checkout y webhooks
from .database import create_engine, create_session_factory, init_db  # Persistencia
from .errors import DominioError  # Errores de negocio
from .idempotency import IdempotencyStore  # Idempotencia en Redis
from .logging_config import configure_logging  # Logs JSON
from .pedidos_client import PedidosClient  # Consulta del pedido a cobrar
from .routers import admin, checkout, health, pagos  # Routers de la API
from .security import VerificadorJWT  # Verificador de JWT
from .service import PagoService  # Servicio de negocio
from .telemetry import setup_telemetry  # OpenTelemetry

logger = logging.getLogger(__name__)  # Logger del módulo


def create_app(  # Fábrica de la aplicación
    settings: Settings | None = None,  # Settings alternativos (tests)
    *,  # Lo siguiente solo por nombre
    redis_client: Redis | None = None,  # Redis inyectado (tests)
    pasarela: PasarelaPort | None = None,  # Pasarela inyectada (tests)
    proveedor=None,  # Proveedor de checkout inyectado (tests)
    pedidos_client=None,  # Cliente de pedidos inyectado (tests)
) -> FastAPI:  # Devuelve la app
    """Fábrica de la aplicación. Los parámetros opcionales permiten inyectar dobles en pruebas."""
    settings = settings or get_settings()  # Configuración efectiva
    configure_logging(settings.service_name, settings.log_level)  # Logs JSON

    engine = create_engine(settings)  # Engine de BD
    session_factory = create_session_factory(engine)  # Fábrica de sesiones
    redis = redis_client or Redis.from_url(  # Cliente Redis propio si no se inyectó
        settings.redis_url, decode_responses=True, socket_timeout=1.0, socket_connect_timeout=1.0  # Strings y timeouts cortos (fail-open rápido)
    )  # Fin de from_url
    pasarela_acl: PasarelaPort = pasarela or PasarelaACL(settings)  # Pasarela real o inyectada
    proveedor_checkout = proveedor or crear_proveedor(settings)  # PAYMENT_PROVIDER: simulador | wompi | mercadopago
    pedidos = pedidos_client or (PedidosClient(settings) if settings.pedidos_url else None)  # None = checkout-session responde 503

    @asynccontextmanager  # Ciclo de vida: antes del yield = arranque, después = apagado
    async def lifespan(app: FastAPI):  # Recibe la app
        try:  # Los recursos se cierran aunque falle el arranque
            await init_db(engine, settings)  # Crea esquema y tablas (idempotente, con lock y reintentos)
            logger.info("servicio_iniciado", extra={"version": __version__, "modo_pasarela": settings.pasarela_modo_inicial})  # Arranque OK
            yield  # La app atiende peticiones
        finally:  # Apagado ordenado
            await pasarela_acl.aclose()  # Cierra el cliente HTTP de la pasarela
            await proveedor_checkout.aclose()  # Cierra el cliente del proveedor real
            if pedidos is not None and pedidos_client is None:  # Solo el cliente propio
                await pedidos.aclose()  # Cierra el pool HTTP hacia pedidos
            await redis.aclose()  # Cierra Redis
            await engine.dispose()  # Cierra el pool de PostgreSQL
            provider = getattr(app.state, "tracer_provider", None)  # Provider de OpenTelemetry (o None)
            if provider is not None:  # Si hay telemetría
                provider.shutdown()  # Vacía el lote de spans hacia Jaeger
            logger.info("servicio_detenido")  # Apagado OK

    app = FastAPI(  # Crea la aplicación
        title="TechCore Cloud - pagos-service",  # Título OpenAPI
        version=__version__,  # Versión
        description="Cobros y reembolsos idempotentes con ACL resiliente hacia la pasarela de pagos.",  # Descripción
        lifespan=lifespan,  # Ciclo de vida
    )  # Fin de FastAPI

    app.state.settings = settings  # Publica Settings
    app.state.session_factory = session_factory  # Publica la fábrica de sesiones
    app.state.redis = redis  # Publica Redis
    app.state.pasarela = pasarela_acl  # Publica la pasarela
    app.state.proveedor = proveedor_checkout  # Proveedor de checkout real o simulador
    app.state.checkout = CheckoutService(session_factory, proveedor_checkout, pedidos, redis, settings)  # Lógica de checkout/webhook
    app.state.simulador = EstadoSimulador(settings)  # Estado del simulador
    app.state.verificador = VerificadorJWT(settings)  # Verificador JWT
    app.state.servicio = PagoService(  # Servicio de negocio
        session_factory,  # Sesiones
        IdempotencyStore(redis, settings.idempotency_ttl_s, settings.idempotency_lock_ttl_s),  # Idempotencia
        pasarela_acl,  # Pasarela
    )  # Fin de PagoService

    @app.middleware("http")  # Middleware de access log y X-Trace-Id
    async def registro_acceso(request: Request, call_next):  # Recibe la petición y el siguiente manejador
        inicio = time.perf_counter()  # Marca de inicio
        try:  # Ejecuta la petición
            response = await call_next(request)  # Endpoint
        except Exception:  # Error no controlado
            logger.exception("http_error_no_controlado", extra={"http_method": request.method, "http_path": request.url.path})  # Log con traceback
            raise  # Lo maneja el handler genérico
        ctx = trace.get_current_span().get_span_context()  # Span activo
        if ctx.is_valid:  # Si hay span real
            response.headers["X-Trace-Id"] = format(ctx.trace_id, "032x")  # Devuelve el trace id al cliente
        if not request.url.path.startswith("/health"):  # Las sondas no se registran
            logger.info(  # Access log
                "http_request",  # Evento
                extra={  # Contexto
                    "http_method": request.method,  # Método
                    "http_path": request.url.path,  # Ruta
                    "http_status": response.status_code,  # Estado
                    "duracion_ms": round((time.perf_counter() - inicio) * 1000, 1),  # Duración en ms
                },  # Fin del contexto
            )  # Fin del log
        return response  # Respuesta

    # ----- Observabilidad -----
    app.add_middleware(  # CORS: la tienda web (http://localhost:8080) llama desde el navegador
        CORSMiddleware,  # Capa más externa: responde los preflight OPTIONS
        allow_origins=settings.cors_lista,  # CORS_ORIGINS
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],  # Métodos usados
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],  # Cabeceras del navegador
        expose_headers=["X-Trace-Id", "Idempotent-Replay", "Retry-After"],  # Legibles desde JS
    )  # Fin de CORS
    app.state.tracer_provider = setup_telemetry(app, settings, engine)  # Se instrumenta DESPUÉS del middleware para que OTel quede más externo y su span esté activo en él

    # ----- Manejo de errores -----
    @app.exception_handler(DominioError)  # Errores de negocio
    async def _dominio(_: Request, exc: DominioError) -> JSONResponse:  # Handler
        cabeceras = {"Retry-After": str(exc.retry_after_s)} if exc.retry_after_s else None  # Retry-After si aplica
        return JSONResponse(  # Respuesta uniforme
            {"codigo": exc.codigo, "mensaje": exc.mensaje, "detalle": exc.detalle},  # Cuerpo
            status_code=exc.http_status,  # Estado del error
            headers=cabeceras,  # Cabeceras
        )  # Fin de JSONResponse

    @app.exception_handler(StarletteHTTPException)  # 401/403/404/405 y demás
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:  # Handler
        # Mismo formato {codigo, mensaje, detalle} también para 401/403 (security.py) y 404/405.
        if isinstance(exc.detail, dict) and "codigo" in exc.detail:  # Ya viene en formato uniforme
            cuerpo = exc.detail  # Se usa tal cual
        else:  # Mensaje simple
            cuerpo = {"codigo": f"HTTP_{exc.status_code}", "mensaje": str(exc.detail), "detalle": {}}  # Se convierte al formato uniforme
        return JSONResponse(cuerpo, status_code=exc.status_code, headers=getattr(exc, "headers", None))  # Respuesta

    @app.exception_handler(RequestValidationError)  # Cuerpo o parámetros inválidos
    async def _validacion(_: Request, exc: RequestValidationError) -> JSONResponse:  # Handler
        return JSONResponse(  # 422 con el mismo formato uniforme
            {"codigo": "VALIDACION", "mensaje": "La petición no es válida.", "detalle": {"errores": jsonable_encoder(exc.errors())}},  # Cuerpo
            status_code=422,  # Entidad no procesable
        )  # Fin de JSONResponse

    @app.exception_handler(PasarelaNoDisponibleError)  # Pasarela caída o circuito abierto
    async def _degradado(_: Request, exc: PasarelaNoDisponibleError) -> JSONResponse:  # Handler
        logger.warning("respuesta_degradada", extra={"motivo": exc.motivo, "circuito": exc.circuito})  # Aviso
        return JSONResponse(  # 503 degradado y reintentable
            {  # Cuerpo
                "codigo": "PASARELA_NO_DISPONIBLE",  # Código
                "mensaje": "La pasarela de pagos no está disponible. No se realizó ningún cobro; "  # Mensaje (parte 1)
                        "reintenta con la misma Idempotency-Key.",  # Mensaje (parte 2)
                "detalle": {"degradado": True, "reintentable": True, "motivo": exc.motivo, "circuito": exc.circuito},  # Detalle
            },  # Fin del cuerpo
            status_code=503,  # Servicio no disponible
            headers={"Retry-After": str(exc.retry_after_s)},  # Cuándo reintentar
        )  # Fin de JSONResponse

    @app.exception_handler(PasarelaErrorPermanente)  # Respuesta inesperada de la pasarela
    async def _pasarela_permanente(_: Request, exc: PasarelaErrorPermanente) -> JSONResponse:  # Handler
        logger.error("pasarela_error_permanente", extra={"error": str(exc)})  # Error
        return JSONResponse(  # 502
            {"codigo": "PASARELA_ERROR", "mensaje": "La pasarela devolvió una respuesta inesperada.", "detalle": {}},  # Cuerpo
            status_code=502,  # Bad gateway
        )  # Fin de JSONResponse

    @app.exception_handler(Exception)  # Cualquier error no previsto
    async def _inesperado(_: Request, exc: Exception) -> JSONResponse:  # Handler (el middleware ya registró el traceback)
        return JSONResponse(  # 500 con formato uniforme y sin filtrar detalles internos
            {"codigo": "ERROR_INTERNO", "mensaje": "Error interno del servidor.", "detalle": {}},  # Cuerpo
            status_code=500,  # Error interno
        )  # Fin de JSONResponse

    # ----- Rutas -----
    app.include_router(health.router)  # /health y /health/ready
    app.include_router(pagos.router)  # /payments
    app.include_router(admin.router)  # /admin/pasarela
    app.include_router(checkout.router)  # /pagos/checkout-session y /webhooks/pagos
    app.include_router(router_simulador)  # /pasarela-sim/v1
    return app  # Entrega la app


app = create_app()  # Instancia global que uvicorn importa como app.main:app
