from functools import lru_cache  # lru_cache: construye Settings una sola vez por proceso
from pydantic_settings import BaseSettings, SettingsConfigDict  # BaseSettings lee variables de entorno/.env y valida tipos


class Settings(BaseSettings):  # Contenedor tipado de TODA la configuración (12-factor)
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")  # Lee .env si existe; ignora variables desconocidas (compose pasa muchas)

    service_name: str = "notificaciones-ops-service"  # Nombre lógico (logs y service.name en Jaeger)
    service_port: int = 8000  # Puerto INTERNO del contenedor (el host publica 8004). Solo informativo
    log_level: str = "INFO"  # Nivel de logging

    redis_url: str = "redis://localhost:6379/0"  # Redis donde vive el Stream de órdenes
    ordenes_stream: str = "stream:ordenes"  # Stream que publica pedidos-service (env ORDENES_STREAM; compose lo rellena desde STREAM_ORDENES)
    ordenes_dlq_stream: str = "stream:ordenes:dlq"  # Stream de "cartas muertas" para mensajes imposibles de procesar (env ORDENES_DLQ_STREAM)
    consumer_group: str = "cg-notificaciones-ops"  # Grupo de consumidores (no cambiarlo en vivo: un grupo nuevo relee todo el stream)
    consumer_name: str = "ops-worker-1"  # Nombre de este consumidor dentro del grupo
    consumer_max_entregas: int = 5  # Intentos fallidos antes de mover un mensaje a la DLQ
    poll_interval_seconds: float = 1.0  # Segundos entre ciclos del consumidor
    consumer_enabled: bool = True  # Si es False no se lanza el consumidor en segundo plano
    historial_max: int = 1000  # Máximo de notificaciones en memoria (las más antiguas se descartan)
    shutdown_timeout_s: float = 10.0  # Tiempo máximo de espera al consumidor al apagar

    trello_enabled: bool = False  # Si es False las tarjetas de Trello se simulan
    trello_api_key: str = ""  # API key de Trello
    trello_token: str = ""  # Token de Trello
    trello_list_alistamiento_id: str = ""  # Lista de Trello para órdenes pagadas / en alistamiento
    trello_list_enviada_id: str = ""  # Lista de Trello para órdenes enviadas

    whatsapp_default_phone: str = "573000000000"  # Teléfono por defecto si el evento no trae uno

    # --- WhatsApp Business Cloud API (Meta) + ChatOps ---
    whatsapp_verify_token: str = ""  # Token que TÚ eliges y pegas en la consola de Meta (verificación GET del webhook)
    whatsapp_admin_phone: str = ""  # Número del administrador (solo dígitos, con indicativo: 573001234567). Vacío = ChatOps admin APAGADO
    whatsapp_access_token: str = ""  # Token permanente de la app de Meta (envío de mensajes y descarga de fotos). Vacío = envío SIMULADO
    whatsapp_phone_number_id: str = ""  # ID del número de WhatsApp Business (no es el teléfono)
    whatsapp_app_secret: str = ""  # App Secret de Meta: si se define, se exige X-Hub-Signature-256 en el webhook
    whatsapp_graph_url: str = "https://graph.facebook.com/v21.0"  # Base de la Graph API
    chatops_ttl_s: int = 600  # Vigencia de una acción propuesta (10 minutos)
    catalogo_url: str = ""  # http://catalogo-service:8000 (vacío = ChatOps de catálogo deshabilitado)
    pedidos_url: str = ""  # http://pedidos-service:8000 (consulta de estado para clientes)
    tienda_url: str = "http://localhost:8080"  # Enlace público de la tienda que se envía por WhatsApp
    media_dir: str = ""  # Carpeta donde se guardan las fotos recibidas (volumen compartido con el frontend). Vacío = no se guardan
    media_public_path: str = "/img/uploads"  # Ruta con la que el frontend sirve esas fotos
    pagos_stream: str = "stream:pagos"  # Stream de pago.aprobado / pago.rechazado (env PAGOS_STREAM)
    pagos_consumer_group: str = "cg-notificaciones-pagos"  # Grupo propio de este servicio sobre stream:pagos
    pagos_consumer_enabled: bool = True  # Consumir eventos de pago junto con las órdenes
    cors_origins: str = "http://localhost:8080,http://127.0.0.1:8080"  # Orígenes del navegador (CSV)

    jwt_secret: str = "cambia-este-secreto-de-desarrollo-por-uno-largo-y-aleatorio-123456"  # Secreto HS256 de desarrollo (igual que infra/.env)
    jwt_algorithm: str = "HS256"  # Algoritmo de firma esperado
    jwt_issuer: str = "techcore-cloud"  # Claim "iss" exigido (alineado con infra/.env y los demás servicios)
    jwt_audience: str = "techcore-api"  # Claim "aud" exigido (alineado con infra/.env y los demás servicios)
    jwt_jwks_url: str | None = None  # Si se define (no vacío) se validan tokens RS256 contra este JWKS
    jwt_leeway_s: int = 10  # Tolerancia en segundos al validar exp/iat

    otel_enabled: bool = True  # Interruptor global de OpenTelemetry (env OTEL_ENABLED)
    otel_exporter_otlp_endpoint: str | None = None  # URL BASE de Jaeger, p. ej. http://jaeger:4318 (se le añade /v1/traces)


    @property  # Lista de orígenes CORS ya separada
    def cors_lista(self) -> list[str]:  # "a,b" -> ["a", "b"]
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]  # Ignora vacíos


@lru_cache  # Cachea el resultado: todos comparten la misma instancia
def get_settings() -> Settings:  # Fábrica de configuración
    return Settings()  # Lee entorno/.env y valida (ValidationError si algo es inválido)
