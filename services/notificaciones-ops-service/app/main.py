import asyncio  # asyncio: Event, Lock, tarea de fondo y wait_for en el apagado
import uuid  # uuid: trace id de respaldo
from collections import deque  # deque con maxlen: historial acotado en memoria
from contextlib import asynccontextmanager  # Convierte el lifespan en un gestor de contexto asíncrono
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status  # Núcleo de FastAPI
from fastapi.middleware.cors import CORSMiddleware  # CORS para la tienda web
from opentelemetry import trace  # API de trazas: lee el span activo para el trace id
from redis.asyncio import Redis  # Cliente Redis asíncrono

from app.config import Settings, get_settings  # Configuración
from app.consumer import asegurar_grupo_consumidor, ejecutar_consumidor_stream, procesar_lote_stream  # Consumo del Stream
from app.catalogo_client import CatalogoOps, PedidosLectura  # Clientes de servicio para ChatOps
from app.chatops import ChatOps  # ChatOps de WhatsApp
from app.pagos_consumer import ejecutar_consumidor_pagos  # Eventos pago.aprobado / pago.rechazado
from app.logging_config import configure_logging, trace_id_var  # Logging JSON y contextvar del trace id
from app.security import Actor, get_current_actor  # Autenticación
from app.telemetry import configurar_telemetria  # OpenTelemetry (endpoint OTLP corregido)
from app.trello_client import TrelloAdapter  # Adaptador de Trello
from app.webhook_whatsapp import router as router_whatsapp  # GET/POST /webhooks/whatsapp
from app.whatsapp_cloud import WhatsAppCloudClient  # Envío por la Cloud API (o simulado)
import logging  # logging: avisos de arranque/apagado

logger = logging.getLogger(__name__)  # Logger del módulo


def _extract_trace_id(request: Request) -> str:  # Obtiene el trace id de la petición (32 hex)
    traceparent = request.headers.get("traceparent", "")  # Header W3C: version-traceid-spanid-flags
    parts = traceparent.split("-")  # Separa los 4 campos
    if len(parts) == 4 and len(parts[1]) == 32:  # Formato válido
        return parts[1].lower()  # Reutiliza el trace id del llamador
    ctx = trace.get_current_span().get_span_context()  # Contexto del span activo de OpenTelemetry
    if ctx.is_valid:  # Hay un span real
        return f"{ctx.trace_id:032x}"  # Lo formatea como 32 dígitos hex
    return uuid.uuid4().hex  # Último recurso: id aleatorio


def create_app(  # Fábrica de la aplicación (permite inyectar dependencias en tests)
    custom_settings: Settings | None = None,  # Settings alternativos (tests)
    custom_redis=None,  # Cliente Redis alternativo (tests: fakeredis)
    enable_background_worker: bool | None = None,  # Fuerza activar/desactivar el consumidor; None = según Settings
    custom_catalogo=None,  # CatalogoOps alternativo (tests)
    custom_pedidos=None,  # PedidosLectura alternativo (tests)
    custom_whatsapp=None,  # Cliente de WhatsApp alternativo (tests)
) -> FastAPI:  # Devuelve la app lista
    settings = custom_settings or get_settings()  # Configuración efectiva
    configure_logging(settings.log_level)  # Activa logs JSON con el nivel configurado

    historial: deque[dict] = deque(maxlen=settings.historial_max)  # Historial acotado: descarta las más antiguas al llenarse
    trello = TrelloAdapter(settings=settings)  # Adaptador de Trello
    lock = asyncio.Lock()  # Evita que el worker y /stream/poll procesen a la vez
    wa = custom_whatsapp or WhatsAppCloudClient(settings)  # Envío por WhatsApp Cloud API (simulado si faltan credenciales)
    catalogo_ops = custom_catalogo or (CatalogoOps(settings) if settings.catalogo_url else None)  # None = ChatOps de catálogo deshabilitado
    pedidos_lectura = custom_pedidos or (PedidosLectura(settings) if settings.pedidos_url else None)  # None = sin consulta de estado
    chatops = ChatOps(settings, custom_redis, wa, catalogo_ops, pedidos_lectura)  # Lógica de ChatOps

    @asynccontextmanager  # Ciclo de vida: antes del yield = arranque, después = apagado
    async def lifespan(app: FastAPI):  # Recibe la app
        app.state.settings = settings  # Publica Settings
        app.state.historial = historial  # Publica el historial
        app.state.trello = trello  # Publica el adaptador de Trello

        redis_client = custom_redis  # Parte del cliente inyectado (si lo hay)
        owns_redis = False  # ¿Lo creamos nosotros? Entonces nos toca cerrarlo
        stop_event = asyncio.Event()  # Señal para detener el consumidor
        worker_task = None  # Tarea del consumidor (si se lanza)
        pagos_task = None  # Tarea del consumidor de pagos

        try:  # Todo se limpia en finally aunque falle el arranque
            if redis_client is None and settings.redis_url:  # No hay cliente inyectado pero sí URL
                redis_client = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5.0, socket_connect_timeout=2.0)  # Cliente con timeouts (no se cuelga si Redis no responde)
                owns_redis = True  # Somos dueños: lo cerraremos al apagar
            app.state.redis = redis_client  # Publica el cliente (o None)
            chatops.usar_redis(redis_client)  # ChatOps usa el mismo Redis (propuestas con TTL y deduplicación)

            if redis_client is not None:  # Si hay Redis
                try:  # Crear el grupo al arrancar evita perder el primer lote
                    await asegurar_grupo_consumidor(redis_client, settings.ordenes_stream, settings.consumer_group)  # Crea stream y grupo si faltan
                    logger.info("Grupo de consumidores verificado", extra={"extra_fields": {"stream": settings.ordenes_stream, "group": settings.consumer_group}})  # Éxito
                except Exception as exc:  # Redis puede no estar listo todavía
                    logger.warning("No se pudo verificar el grupo al arrancar; el consumidor reintentará", extra={"extra_fields": {"error": str(exc)}})  # No impide arrancar

            should_run = settings.consumer_enabled if enable_background_worker is None else enable_background_worker  # Decide si corre el consumidor

            if should_run and redis_client is not None:  # Solo con Redis disponible
                worker_task = asyncio.create_task(  # Lanza el consumidor en segundo plano
                    ejecutar_consumidor_stream(  # Corutina del bucle de consumo
                        redis_client=redis_client,  # Cliente Redis
                        settings=settings,  # Configuración
                        trello=trello,  # Trello
                        historial_notificaciones=historial,  # Historial
                        stop_event=stop_event,  # Señal de parada
                        lock=lock,  # Candado compartido
                    )  # Fin de la corutina
                )  # Fin de create_task

            if should_run and redis_client is not None and settings.pagos_consumer_enabled:  # Eventos de pago
                pagos_task = asyncio.create_task(  # Segundo consumidor, grupo propio
                    ejecutar_consumidor_pagos(redis_client, settings, historial, wa, stop_event)  # Bucle de consumo
                )  # Fin de create_task

            yield  # La aplicación atiende peticiones mientras estamos aquí
        finally:  # Apagado ordenado (también si el arranque falló)
            stop_event.set()  # Pide al consumidor que termine su ciclo
            if worker_task is not None:  # Si hay consumidor
                try:  # Espera su cierre con límite
                    await asyncio.wait_for(worker_task, timeout=settings.shutdown_timeout_s)  # Si excede el tiempo, wait_for cancela la tarea
                except asyncio.TimeoutError:  # El consumidor no terminó a tiempo
                    logger.warning("El consumidor no terminó a tiempo y fue cancelado")  # Constancia
            if pagos_task is not None:  # Consumidor de pagos
                try:  # Espera su cierre con límite
                    await asyncio.wait_for(pagos_task, timeout=settings.shutdown_timeout_s)  # Cancela si excede
                except asyncio.TimeoutError:  # No terminó
                    logger.warning("El consumidor de pagos no terminó a tiempo y fue cancelado")  # Constancia
            for cliente in (wa, catalogo_ops, pedidos_lectura):  # Clientes HTTP propios
                if cliente is not None:  # Solo los configurados
                    await cliente.aclose()  # Cierra el pool
            if owns_redis and redis_client is not None:  # Solo cerramos lo que creamos
                await redis_client.aclose()  # Cierra el pool de conexiones Redis
            provider = getattr(app.state, "tracer_provider", None)  # Provider de OpenTelemetry (puede no existir)
            if provider is not None:  # Si la telemetría estaba activa
                provider.shutdown()  # Vacía el lote de spans pendientes hacia Jaeger

    app = FastAPI(title="TechCore Cloud - Notificaciones Ops Service", version="0.1.0", lifespan=lifespan)  # Crea la app con su ciclo de vida
    app.state.settings = settings  # Settings disponibles desde antes del lifespan (tests sin lifespan)
    app.state.historial = historial  # Historial disponible desde ya
    app.state.trello = trello  # Trello disponible desde ya
    app.state.redis = custom_redis  # Redis inyectado (o None hasta que arranque el lifespan)
    app.state.lock = lock  # Candado compartido con el endpoint /stream/poll
    app.state.chatops = chatops  # ChatOps disponible para el webhook
    app.state.whatsapp = wa  # Cliente de envío (expone .salida en modo simulado)

    @app.middleware("http")  # Middleware que se ejecuta en cada petición HTTP
    async def trace_middleware(request: Request, call_next):  # Recibe la petición y el siguiente manejador
        tid = _extract_trace_id(request)  # Calcula el trace id
        token = trace_id_var.set(tid)  # Lo fija en el contexto para los logs
        try:  # Procesa la petición
            response: Response = await call_next(request)  # Ejecuta el endpoint
            response.headers["X-Trace-Id"] = tid  # Devuelve el trace id al cliente para depurar en Jaeger
            return response  # Entrega la respuesta
        finally:  # Siempre se restaura el contexto
            trace_id_var.reset(token)  # Evita filtrar el trace id entre peticiones

    app.add_middleware(  # CORS: la tienda web (http://localhost:8080) puede consultar /notifications desde el navegador
        CORSMiddleware,  # Capa más externa: responde los preflight OPTIONS
        allow_origins=settings.cors_lista,  # CORS_ORIGINS
        allow_methods=["GET", "POST", "OPTIONS"],  # Métodos usados
        allow_headers=["Authorization", "Content-Type"],  # Cabeceras del navegador
        expose_headers=["X-Trace-Id"],  # Legible desde JS
    )  # Fin de CORS
    app.state.tracer_provider = configurar_telemetria(app, settings)  # Instrumenta DESPUÉS del middleware para que OTel quede más externo; guarda el provider

    @app.get("/health")  # Endpoint de salud (HEALTHCHECK de Docker)
    async def health(request: Request):  # Devuelve estado y conectividad
        redis_ok = False  # Por defecto, Redis no verificado
        redis_client = getattr(request.app.state, "redis", None)  # Cliente actual
        if redis_client is not None:  # Si hay Redis
            try:  # Prueba con PING
                redis_ok = bool(await redis_client.ping())  # True si responde
            except Exception:  # Cualquier fallo
                redis_ok = False  # Redis no disponible
        return {"status": "ok", "service": settings.service_name, "redis": redis_ok}  # 200 siempre (liveness); redis informa la dependencia

    @app.post("/stream/poll")  # Fuerza un ciclo de consumo ahora
    async def poll_stream(  # Handler de POST /stream/poll
        request: Request,  # Petición (acceso a app.state)
        actor: Actor = Depends(get_current_actor),  # Usuario autenticado
    ):  # Devuelve contadores
        if not actor.has_role("admin", "operador"):  # Solo personal interno
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Rol admin u operador requerido")  # 403
        redis_client = getattr(request.app.state, "redis", None)  # Cliente Redis actual
        if redis_client is None:  # Sin Redis no se puede consumir
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Redis no disponible")  # 503

        procesados = await procesar_lote_stream(  # Procesa un lote ahora
            redis_client=redis_client,  # Cliente Redis
            settings=request.app.state.settings,  # Configuración
            trello=request.app.state.trello,  # Trello
            historial_notificaciones=request.app.state.historial,  # Historial
            lock=request.app.state.lock,  # Mismo candado que el worker
        )  # Fin del procesamiento
        return {"procesados": procesados, "total_notificaciones": len(request.app.state.historial)}  # Respuesta con contadores

    @app.get("/notifications")  # Lista las notificaciones generadas
    async def listar_notificaciones(  # Handler de GET /notifications
        request: Request,  # Petición (acceso a app.state)
        actor: Actor = Depends(get_current_actor),  # Usuario autenticado
    ):  # Devuelve {"items": [...]}
        items = list(request.app.state.historial)  # Copia a lista (el historial es un deque y cambia en segundo plano)
        if not actor.has_role("admin", "operador"):  # Un cliente solo ve lo suyo
            items = [n for n in items if n.get("usuario_id") == actor.subject]  # Filtra por usuario
        return {"items": items}  # Respuesta

    app.include_router(router_whatsapp)  # /webhooks/whatsapp (verificación y mensajes entrantes)

    return app  # Entrega la aplicación configurada


app = create_app()  # Instancia global que uvicorn importa como app.main:app
