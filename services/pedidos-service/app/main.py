import asyncio  # asyncio: Event de parada, tarea de fondo y wait_for en el apagado
import logging  # logging: avisos de compensación de stock
import uuid  # uuid: ids de orden, líneas y eventos; trace id de respaldo
from contextlib import asynccontextmanager  # Convierte el lifespan en un gestor de contexto asíncrono
from decimal import Decimal  # Decimal: cálculo exacto del total
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status  # Núcleo de FastAPI
from fastapi.middleware.cors import CORSMiddleware  # CORS: permite que la tienda web (otro origen) llame a la API desde el navegador
from opentelemetry import trace  # API de trazas: lee el span activo para obtener el trace id
from redis.asyncio import Redis  # Cliente Redis asíncrono
from sqlalchemy import func, select, text  # func.count/select para consultas; text para el ping a la BD
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker  # Tipos de sesión/fábrica

from app.catalogo_client import CatalogoClient, CatalogoError, CatalogoNoDisponible  # Cliente HTTP de catalogo-service
from app.config import Settings, get_settings  # Configuración
from app.database import async_session_factory, engine, inicializar_esquema  # Fábrica/engine globales y creación de tablas
from app.deps import get_outbox_stream_name, get_session, require_actor, require_staff_or_admin  # Dependencias de sesión, auth y RBAC
from app.logging_config import configure_logging, trace_id_var  # Logging JSON y contextvar del trace id
from app.models import EstadoOrden, Orden, OrdenItem, OutboxEvent, TRANSICIONES_PERMITIDAS, utc_now  # Modelos y máquina de estados
from app.outbox_worker import ejecutar_worker_outbox, publicar_eventos_pendientes  # Worker y publicación manual del Outbox
from app.pagos_consumer import asegurar_grupo, ejecutar_consumidor_pagos  # Consumidor de pago.aprobado / pago.rechazado
from app.schemas import ActualizarEstadoRequest, CrearOrdenRequest, ItemEntrada, OrdenResponse, OutboxStatsResponse  # Esquemas de entrada/salida
from app.service_auth import emitir_token_servicio  # JWT firmado con el secreto compartido
from app.security import Actor  # Tipo del usuario autenticado
from app.telemetry import configurar_telemetria  # Configuración de OpenTelemetry (endpoint OTLP corregido)

logger = logging.getLogger(__name__)  # Logger del módulo
TOTAL_MAXIMO_COP = Decimal("999999999999.99")  # Tope de Numeric(14,2); por encima la BD lanzaría un error 500


def _extract_trace_id(request: Request) -> str:  # Obtiene el trace id de la petición (32 hex)
    traceparent = request.headers.get("traceparent", "")  # Header W3C: version-traceid-spanid-flags
    parts = traceparent.split("-")  # Separa los 4 campos
    if len(parts) == 4 and len(parts[1]) == 32:  # Formato válido
        return parts[1].lower()  # Reutiliza el trace id del llamador (propagación entre servicios)
    span = trace.get_current_span()  # Span activo de OpenTelemetry, si existe
    ctx = span.get_span_context() if span else None  # Contexto del span
    if ctx and ctx.is_valid:  # Hay un span real
        return f"{ctx.trace_id:032x}"  # Lo formatea como 32 dígitos hex
    return uuid.uuid4().hex  # Último recurso: id aleatorio


async def _validar_con_catalogo(catalogo: CatalogoClient, items: list[ItemEntrada]) -> list[ItemEntrada]:  # Precio y nombre AUTORITATIVOS del catálogo
    vistos: dict[uuid.UUID, dict] = {}  # Un GET por producto distinto
    for item in items:  # Recorre las líneas
        if item.producto_id in vistos:  # Ya consultado
            continue  # Siguiente
        try:  # Consulta el producto
            vistos[item.producto_id] = await catalogo.obtener_producto(item.producto_id)  # GET /productos/{id}
        except CatalogoError as exc:  # El catálogo respondió 4xx
            if exc.http_status == 404:  # No existe
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Producto inexistente: {item.producto_id}") from exc  # 422
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Respuesta inesperada del catálogo") from exc  # 502
        except CatalogoNoDisponible as exc:  # Caído o lento
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Catálogo no disponible; reintenta en unos segundos") from exc  # 503
    validados: list[ItemEntrada] = []  # Líneas con datos confirmados
    for item in items:  # Revisa cada línea
        prod = vistos[item.producto_id]  # Producto del catálogo
        if not prod.get("activo", True):  # Pausado desde WhatsApp u otro canal
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"codigo": "PRODUCTO_NO_DISPONIBLE", "producto_id": str(item.producto_id), "mensaje": f"«{prod.get('nombre')}» no está disponible"})  # 409
        precio_actual = Decimal(str(prod["precio_cop"]))  # Precio vigente
        if precio_actual != item.precio_unitario_cop:  # El cliente tiene un precio viejo (o manipulado)
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"codigo": "PRECIO_DESACTUALIZADO", "producto_id": str(item.producto_id), "precio_actual": str(precio_actual), "mensaje": f"El precio de «{prod.get('nombre')}» cambió; actualiza tu carrito"})  # 409
        validados.append(item.model_copy(update={"nombre_snapshot": str(prod["nombre"])[:200]}))  # Snapshot con el nombre oficial
    return validados  # Listo para totalizar


def _cantidades_por_producto(items) -> dict[uuid.UUID, int]:  # Agrupa líneas repetidas del mismo producto
    total: dict[uuid.UUID, int] = {}  # producto -> unidades
    for it in items:  # Cada línea (ItemEntrada u OrdenItem)
        total[it.producto_id] = total.get(it.producto_id, 0) + it.cantidad  # Suma
    return total  # La referencia de reserva es la orden: una reserva por producto


async def _liberar_reservas(catalogo: CatalogoClient, cantidades: dict[uuid.UUID, int], referencia: str, estricto: bool) -> None:  # Devuelve stock (idempotente)
    for producto_id, cantidad in cantidades.items():  # Un producto a la vez
        try:  # POST /liberar
            await catalogo.liberar(producto_id, cantidad, referencia)  # Idempotente por (producto, referencia)
        except CatalogoError as exc:  # 404 RESERVA_NO_ENCONTRADA = orden anterior al catálogo: nada que devolver
            if exc.codigo != "RESERVA_NO_ENCONTRADA":  # Otro error de negocio
                logger.error("No se pudo liberar stock", extra={"extra_fields": {"producto_id": str(producto_id), "error": exc.codigo}})  # Evidencia
        except CatalogoNoDisponible as exc:  # Catálogo caído
            logger.error("Catálogo caído al liberar stock", extra={"extra_fields": {"producto_id": str(producto_id), "referencia": referencia}})  # Evidencia
            if estricto:  # En cancelación: se falla para que el reintento libere después
                raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Catálogo no disponible; no se pudo liberar el stock") from exc  # 503


async def _reservar_stock(catalogo: CatalogoClient, cantidades: dict[uuid.UUID, int], referencia: str) -> None:  # Todo-o-nada con compensación
    hechas: dict[uuid.UUID, int] = {}  # Reservas ya aplicadas
    try:  # Reserva producto a producto
        for producto_id, cantidad in cantidades.items():  # Recorre
            await catalogo.reservar(producto_id, cantidad, referencia)  # POST /reservar (atómico en el catálogo)
            hechas[producto_id] = cantidad  # Recuerda para compensar
    except CatalogoError as exc:  # Stock insuficiente u otro 4xx
        await _liberar_reservas(catalogo, hechas, referencia, estricto=False)  # Compensa lo ya reservado
        codigo = 409 if exc.http_status == 409 else 502  # Conflicto de stock vs error inesperado
        raise HTTPException(status_code=codigo, detail={"codigo": exc.codigo, "mensaje": exc.mensaje, **{k: v for k, v in exc.detalle.items() if k not in ("codigo", "mensaje")}}) from exc  # Propaga el código
    except CatalogoNoDisponible as exc:  # Catálogo caído
        await _liberar_reservas(catalogo, hechas, referencia, estricto=False)  # Compensa (mejor esfuerzo)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Catálogo no disponible; reintenta en unos segundos") from exc  # 503


def create_app(  # Fábrica de la aplicación (permite inyectar dependencias en tests)
    custom_settings: Settings | None = None,  # Settings alternativos (tests)
    custom_session_factory: async_sessionmaker[AsyncSession] | None = None,  # Fábrica de sesiones alternativa (tests)
    custom_redis=None,  # Cliente Redis alternativo (tests: fakeredis)
    enable_background_worker: bool | None = None,  # Fuerza activar/desactivar el worker; None = según Settings
    custom_catalogo: CatalogoClient | None = None,  # Cliente de catálogo alternativo (tests)
) -> FastAPI:  # Devuelve la app lista
    settings = custom_settings or get_settings()  # Configuración efectiva
    configure_logging(settings.log_level)  # Activa logs JSON con el nivel configurado

    session_factory = custom_session_factory or async_session_factory  # Fábrica efectiva
    active_engine = engine  # Engine global (el que se instrumenta, inicializa y cierra)
    catalogo = custom_catalogo or (CatalogoClient(settings) if settings.catalogo_url else None)  # None = integración apagada (CATALOGO_URL vacío)

    @asynccontextmanager  # Declara el ciclo de vida: código antes del yield = arranque, después = apagado
    async def lifespan(app: FastAPI):  # Recibe la app; no devuelve valor
        app.state.settings = settings  # Publica Settings para dependencias y endpoints
        app.state.session_factory = session_factory  # Publica la fábrica de sesiones

        redis_client = custom_redis  # Parte del cliente inyectado (si lo hay)
        owns_redis = False  # ¿Lo creamos nosotros? Entonces nos toca cerrarlo
        stop_event = asyncio.Event()  # Señal para detener el worker
        worker_task = None  # Tarea del worker (si se lanza)
        pagos_task = None  # Tarea del consumidor de pagos (si se lanza)

        try:  # Todo lo que sigue se limpia en finally aunque falle el arranque
            if custom_session_factory is None:  # Solo en ejecución real (en tests las tablas las crea el test)
                await inicializar_esquema(  # Crea esquema y tablas si faltan (evita UndefinedTableError de outbox_events)
                    active_engine,  # Engine global
                    settings.db_schema,  # Esquema pedidos_schema
                    settings.db_init_max_attempts,  # Reintentos si Postgres aún no responde
                    settings.db_init_retry_delay_s,  # Pausa entre reintentos
                )  # Fin de la inicialización

            if redis_client is None and settings.redis_url:  # No hay cliente inyectado pero sí URL
                redis_client = Redis.from_url(settings.redis_url, decode_responses=True)  # Crea el cliente (strings en vez de bytes)
                owns_redis = True  # Somos dueños: lo cerraremos al apagar
            app.state.redis = redis_client  # Publica el cliente (o None)

            should_run_worker = settings.outbox_worker_enabled if enable_background_worker is None else enable_background_worker  # Decide si corre el worker

            if should_run_worker and redis_client is not None:  # Solo con Redis disponible
                worker_task = asyncio.create_task(  # Lanza el worker en segundo plano
                    ejecutar_worker_outbox(  # Corutina del bucle de publicación
                        session_factory=session_factory,  # Fábrica de sesiones
                        redis_client=redis_client,  # Cliente Redis
                        settings=settings,  # Intervalo, lote, stream
                        stop_event=stop_event,  # Señal de parada
                    )  # Fin de la corutina
                )  # Fin de create_task
                app.state.outbox_worker_task = worker_task  # Guarda la tarea para inspección
                if settings.pagos_consumer_enabled:  # Consumidor de pago.aprobado/pago.rechazado
                    try:  # El grupo se crea desde el inicio para no perder eventos publicados antes de arrancar
                        await asegurar_grupo(redis_client, settings.pagos_stream, settings.pagos_consumer_group)  # XGROUP CREATE ... MKSTREAM
                    except Exception as exc:  # Redis aún no listo: el bucle del consumidor lo reintenta
                        logger.warning("No se pudo crear el grupo de pagos al arrancar", extra={"extra_fields": {"error": str(exc)}})  # Aviso
                    pagos_task = asyncio.create_task(  # Lanza el consumidor
                        ejecutar_consumidor_pagos(session_factory, redis_client, settings, stop_event)  # Bucle de lectura
                    )  # Fin de create_task
                    app.state.pagos_consumer_task = pagos_task  # Guarda la tarea

            yield  # La aplicación atiende peticiones mientras estamos aquí
        finally:  # Apagado ordenado (también si el arranque falló)
            stop_event.set()  # Pide al worker que termine su ciclo
            if worker_task is not None:  # Si hay worker
                try:  # Espera su cierre con límite
                    await asyncio.wait_for(worker_task, timeout=settings.shutdown_timeout_s)  # Si excede el tiempo, wait_for cancela la tarea
                except asyncio.TimeoutError:  # El worker no terminó a tiempo
                    pass  # Ya fue cancelado por wait_for; se continúa cerrando recursos
            if pagos_task is not None:  # Consumidor de pagos
                try:  # Espera su cierre con límite
                    await asyncio.wait_for(pagos_task, timeout=settings.shutdown_timeout_s + 2)  # Termina tras su XREADGROUP (1 s)
                except asyncio.TimeoutError:  # No terminó
                    pass  # wait_for ya lo canceló
            if catalogo is not None and custom_catalogo is None:  # Cliente HTTP propio
                await catalogo.aclose()  # Cierra el pool
            if owns_redis and redis_client is not None:  # Solo cerramos lo que creamos
                await redis_client.aclose()  # Cierra el pool de conexiones Redis
            if custom_session_factory is None:  # Solo el engine global
                await active_engine.dispose()  # Cierra el pool de PostgreSQL
            provider = getattr(app.state, "tracer_provider", None)  # Provider de OpenTelemetry (puede no existir)
            if provider is not None:  # Si la telemetría estaba activa
                provider.shutdown()  # Vacía el lote de spans pendientes hacia Jaeger

    app = FastAPI(title="TechCore Cloud - Pedidos Service", version="0.1.0", lifespan=lifespan)  # Crea la app con su ciclo de vida
    app.state.settings = settings  # Settings disponibles desde antes del lifespan (tests sin lifespan)
    app.state.session_factory = session_factory  # Fábrica disponible desde ya
    app.state.redis = custom_redis  # Redis inyectado (o None hasta que arranque el lifespan)
    app.state.catalogo = catalogo  # Cliente del catálogo (None si la integración está apagada)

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

    app.add_middleware(  # CORS como capa más externa: responde los preflight OPTIONS del navegador
        CORSMiddleware,  # Middleware de Starlette
        allow_origins=settings.cors_lista,  # CORS_ORIGINS (incluye http://localhost:8080)
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],  # Métodos usados por la tienda
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],  # Cabeceras que envía el navegador
        expose_headers=["X-Trace-Id"],  # Permite leer el trace id desde JS
    )  # Fin de CORS
    app.state.tracer_provider = configurar_telemetria(app, settings, active_engine)  # Instrumenta DESPUÉS del middleware para que OTel quede más externo y su span esté activo; guarda el provider

    @app.get("/health")  # Endpoint de salud (lo usa el HEALTHCHECK de Docker)
    async def health(request: Request):  # Devuelve estado y conectividad
        redis_ok = False  # Por defecto, Redis no verificado
        redis_client = getattr(request.app.state, "redis", None)  # Cliente actual
        if redis_client is not None:  # Si hay Redis
            try:  # Prueba con PING
                redis_ok = bool(await redis_client.ping())  # True si responde
            except Exception:  # Cualquier fallo
                redis_ok = False  # Redis no disponible
        db_ok = False  # Por defecto, BD no verificada
        try:  # Prueba con SELECT 1
            async with request.app.state.session_factory() as db_session:  # Sesión corta
                await db_session.execute(text("SELECT 1"))  # Consulta trivial
            db_ok = True  # La BD responde
        except Exception:  # Cualquier fallo
            db_ok = False  # BD no disponible
        return {"status": "ok", "service": settings.service_name, "redis": redis_ok, "db": db_ok}  # 200 siempre (liveness); los booleanos informan dependencias

    @app.post("/orders", response_model=OrdenResponse, status_code=status.HTTP_201_CREATED)  # Crea una orden
    async def crear_orden(  # Handler de POST /orders
        payload: CrearOrdenRequest,  # Cuerpo validado
        request: Request,  # Petición (para el trace id)
        actor: Actor = Depends(require_actor),  # Usuario autenticado
        session: AsyncSession = Depends(get_session),  # Sesión de BD
    ):  # Devuelve la orden creada
        usuario_id = payload.usuario_id or actor.subject  # Si no se indica, la orden es del propio usuario
        if not actor.has_role("admin", "operador") and usuario_id != actor.subject:  # Un cliente no puede crear a nombre de otro
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No puede crear órdenes para otro usuario")  # 403

        items_entrada = payload.items  # Líneas tal como las envió el cliente
        if catalogo is not None:  # Integración activa: el catálogo manda en precio y nombre
            items_entrada = await _validar_con_catalogo(catalogo, items_entrada)  # 409 si el precio cambió, 422 si no existe, 503 si está caído

        total = sum((item.precio_unitario_cop * item.cantidad for item in items_entrada), Decimal("0.00"))  # Suma precio x cantidad de cada línea
        if total > TOTAL_MAXIMO_COP:  # Excede lo que cabe en Numeric(14,2)
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="El total de la orden excede el máximo permitido")  # 422 en vez de 500
        orden_id = uuid.uuid4()  # Id de la nueva orden
        now = utc_now()  # Marca de tiempo común
        tid = trace_id_var.get() or _extract_trace_id(request)  # Trace id para guardarlo en el evento

        orden = Orden(  # Cabecera de la orden
            id=orden_id,  # Id
            usuario_id=usuario_id,  # Dueño
            estado=EstadoOrden.PENDIENTE_PAGO.value,  # Estado inicial
            total_cop=total,  # Total calculado en el servidor (no se confía en el cliente)
            trello_card_id=None,  # Aún sin tarjeta
            creada_en=now,  # Creación
            actualizada_en=now,  # Última actualización
        )  # Fin de Orden
        items_models = [  # Líneas de la orden
            OrdenItem(  # Una línea
                id=uuid.uuid4(),  # Id de la línea
                orden_id=orden_id,  # FK a la orden
                producto_id=item.producto_id,  # Producto
                nombre_snapshot=item.nombre_snapshot,  # Nombre congelado
                cantidad=item.cantidad,  # Unidades
                precio_unitario_cop=item.precio_unitario_cop,  # Precio unitario
            )  # Fin de OrdenItem
            for item in items_entrada  # Una por cada ítem validado
        ]  # Fin de la lista
        evento_outbox = OutboxEvent(  # Evento a publicar (misma transacción que la orden)
            id=uuid.uuid4(),  # Id del evento
            aggregate_id=orden_id,  # Orden a la que pertenece
            event_type="OrdenCreada",  # Tipo
            payload={  # Cuerpo del evento
                "order_id": str(orden_id),  # Id de la orden
                "usuario_id": usuario_id,  # Dueño
                "estado": EstadoOrden.PENDIENTE_PAGO.value,  # Estado
                "total_cop": str(total),  # Total como texto (JSON no tiene Decimal)
                "trace_id": tid,  # Para correlación entre servicios
            },  # Fin del payload
            published=False,  # Pendiente de publicar
            created_at=now,  # Fecha de creación
        )  # Fin de OutboxEvent

        cantidades = _cantidades_por_producto(items_entrada)  # Unidades por producto (para reservar)
        if catalogo is not None:  # Reserva ANTES de persistir: sin stock no se crea la orden
            await _reservar_stock(catalogo, cantidades, str(orden_id))  # Referencia = id de la orden (idempotente)

        session.add(orden)  # Encola la orden
        session.add_all(items_models)  # Encola las líneas
        session.add(evento_outbox)  # Encola el evento
        try:  # Commit protegido para compensar la reserva si la BD falla
            await session.commit()  # Un único commit: orden + líneas + evento son atómicos (esencia del Outbox)
        except Exception:  # La orden no quedó guardada
            if catalogo is not None:  # Había reserva
                await _liberar_reservas(catalogo, cantidades, str(orden_id), estricto=False)  # Devuelve el stock
            raise  # Propaga el error original

        stmt = select(Orden).where(Orden.id == orden_id)  # Relee la orden con sus líneas
        created = (await session.execute(stmt)).scalar_one()  # Exactamente una fila
        return created  # FastAPI la serializa con OrdenResponse

    @app.post("/auth/guest")  # Token de invitado para la tienda web (solo si GUEST_TOKENS_ENABLED=true)
    async def token_invitado():  # Sin autenticación: es el punto de entrada del comprador anónimo
        if not settings.guest_tokens_enabled:  # Apagado por defecto
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No disponible")  # Finge que no existe
        sub = f"guest-{uuid.uuid4().hex[:12]}"  # Identidad anónima: dueña de las órdenes que cree
        token = emitir_token_servicio(settings, roles=("cliente",), sub=sub, ttl_s=settings.guest_token_ttl_minutos * 60)  # Rol cliente: mínimo privilegio
        return {"access_token": token, "token_type": "bearer", "sub": sub, "expires_in": settings.guest_token_ttl_minutos * 60}  # Respuesta estilo OAuth

    @app.get("/orders/{order_id}", response_model=OrdenResponse)  # Consulta una orden
    async def obtener_orden(  # Handler de GET /orders/{id}
        order_id: uuid.UUID,  # Id de la ruta (UUID inválido = 422)
        actor: Actor = Depends(require_actor),  # Usuario autenticado
        session: AsyncSession = Depends(get_session),  # Sesión de BD
    ):  # Devuelve la orden
        orden = (await session.execute(select(Orden).where(Orden.id == order_id))).scalar_one_or_none()  # Busca por id
        if orden is None:  # No existe
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Orden no encontrada")  # 404

        if not actor.has_role("admin", "operador") and orden.usuario_id != actor.subject:  # Un cliente solo ve sus órdenes
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Acceso denegado a esta orden")  # 403

        return orden  # Serializa con OrdenResponse

    @app.patch("/orders/{order_id}/status", response_model=OrdenResponse)  # Cambia el estado de una orden
    async def actualizar_estado_orden(  # Handler de PATCH /orders/{id}/status
        order_id: uuid.UUID,  # Id de la ruta
        payload: ActualizarEstadoRequest,  # Nuevo estado (+ tarjeta Trello opcional)
        request: Request,  # Petición (trace id)
        _actor: Actor = Depends(require_staff_or_admin),  # Solo admin/operador
        session: AsyncSession = Depends(get_session),  # Sesión de BD
    ):  # Devuelve la orden actualizada
        orden = (await session.execute(select(Orden).where(Orden.id == order_id).with_for_update())).scalar_one_or_none()  # Busca y bloquea la fila: dos PATCH simultáneos no pisan estados
        if orden is None:  # No existe
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Orden no encontrada")  # 404

        estado_actual = EstadoOrden(orden.estado)  # Estado guardado, como enum
        estado_nuevo = payload.estado  # Estado solicitado
        cambia_estado = estado_actual != estado_nuevo  # ¿Es una transición real?

        if cambia_estado and estado_nuevo not in TRANSICIONES_PERMITIDAS.get(estado_actual, set()):  # Transición no permitida por la máquina de estados
            raise HTTPException(  # 409: conflicto con el estado actual
                status_code=status.HTTP_409_CONFLICT,  # Código 409
                detail=f"Transición de estado no permitida: {estado_actual.value} -> {estado_nuevo.value}",  # Explica el salto inválido
            )  # Fin del error

        if catalogo is not None and cambia_estado and estado_nuevo == EstadoOrden.CANCELADA:  # Cancelar devuelve el stock reservado
            await _liberar_reservas(catalogo, _cantidades_por_producto(orden.items), str(orden.id), estricto=True)  # Idempotente; 503 si el catálogo está caído

        now = utc_now()  # Marca de tiempo del cambio
        tid = trace_id_var.get() or _extract_trace_id(request)  # Trace id para el evento
        orden.estado = estado_nuevo.value  # Aplica el estado
        if payload.trello_card_id:  # Si se envió tarjeta Trello
            orden.trello_card_id = payload.trello_card_id  # Se guarda
        orden.actualizada_en = now  # Actualiza la fecha

        event_type_map = {  # Qué evento de dominio corresponde a cada estado destino
            EstadoOrden.PAGADA: "OrdenPagada",  # -> OrdenPagada
            EstadoOrden.EN_ALISTAMIENTO: "OrdenEnAlistamiento",  # -> OrdenEnAlistamiento
            EstadoOrden.ENVIADA: "OrdenEnviada",  # -> OrdenEnviada
            EstadoOrden.CANCELADA: "OrdenCancelada",  # -> OrdenCancelada
        }  # Fin del mapa
        event_type = event_type_map.get(estado_nuevo) if cambia_estado else None  # Sin transición real no se emite evento (evita duplicados al repetir el PATCH)
        if event_type:  # Hay evento que registrar
            session.add(  # Encola el evento en la misma transacción
                OutboxEvent(  # Evento de Outbox
                    id=uuid.uuid4(),  # Id del evento
                    aggregate_id=orden.id,  # Orden afectada
                    event_type=event_type,  # Tipo
                    payload={  # Cuerpo
                        "order_id": str(orden.id),  # Id de la orden
                        "usuario_id": orden.usuario_id,  # Dueño
                        "estado": estado_nuevo.value,  # Nuevo estado
                        "total_cop": str(orden.total_cop),  # Total como texto
                        "trello_card_id": orden.trello_card_id,  # Tarjeta (si hay)
                        "trace_id": tid,  # Trace id
                    },  # Fin del payload
                    published=False,  # Pendiente de publicar
                    created_at=now,  # Fecha
                )  # Fin de OutboxEvent
            )  # Fin de add

        await session.commit()  # Orden y evento se confirman juntos; libera el bloqueo
        updated = (await session.execute(select(Orden).where(Orden.id == order_id))).scalar_one()  # Relee la orden
        return updated  # Serializa con OrdenResponse

    @app.post("/outbox/flush", response_model=OutboxStatsResponse)  # Fuerza la publicación del Outbox
    async def flush_outbox(  # Handler de POST /outbox/flush
        request: Request,  # Petición (acceso a app.state)
        _actor: Actor = Depends(require_staff_or_admin),  # Solo admin/operador
        session: AsyncSession = Depends(get_session),  # Sesión para contar
        stream_name: str = Depends(get_outbox_stream_name),  # Stream destino
    ):  # Devuelve contadores
        redis_client = getattr(request.app.state, "redis", None)  # Cliente Redis actual
        if redis_client is None:  # Sin Redis no se puede publicar
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Redis no disponible")  # 503

        await publicar_eventos_pendientes(  # Publica un lote ahora mismo
            session_factory=request.app.state.session_factory,  # Fábrica de sesiones
            redis_client=redis_client,  # Cliente Redis
            stream_name=stream_name,  # Stream destino
            batch_size=settings.outbox_batch_size,  # Tamaño de lote
        )  # Fin de la publicación
        pendientes = (  # Cuenta eventos sin publicar
            await session.execute(select(func.count(OutboxEvent.id)).where(OutboxEvent.published.is_(False)))  # SELECT count(...) WHERE published = false
        ).scalar_one()  # Un solo valor
        publicados = (  # Cuenta eventos ya publicados
            await session.execute(select(func.count(OutboxEvent.id)).where(OutboxEvent.published.is_(True)))  # SELECT count(...) WHERE published = true
        ).scalar_one()  # Un solo valor
        return OutboxStatsResponse(stream=stream_name, pendientes=pendientes, publicados=publicados)  # Respuesta con el estado del Outbox

    return app  # Entrega la aplicación configurada


app = create_app()  # Instancia global que uvicorn importa como app.main:app
