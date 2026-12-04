from functools import lru_cache  # lru_cache: memoiza get_settings() para construir Settings una sola vez por proceso
from pydantic_settings import BaseSettings, SettingsConfigDict  # BaseSettings lee variables de entorno/.env y las valida con tipos


class Settings(BaseSettings):  # Contenedor tipado de TODA la configuración (12-factor: los valores vienen del entorno)
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")  # Lee .env si existe; ignora variables desconocidas (compose pasa muchas)

    service_name: str = "pedidos-service"  # Nombre lógico; aparece en logs y como service.name en Jaeger (env SERVICE_NAME)
    service_port: int = 8000  # Puerto INTERNO del contenedor (uvicorn escucha en 8000; el host publica 8002). Solo informativo
    log_level: str = "INFO"  # Nivel de logging del root logger (env LOG_LEVEL)

    database_url: str = "postgresql+asyncpg://pedidos_user:pedidos_dev_pwd@localhost:5432/techcore_db"  # DSN async; el password por defecto coincide con init-schemas.sql (env DATABASE_URL)
    db_schema: str = "pedidos_schema"  # Esquema PostgreSQL propio del servicio (Database-per-Service) (env DB_SCHEMA)
    db_init_max_attempts: int = 10  # Intentos de crear esquema/tablas al arrancar (Postgres puede estar aún levantando)
    db_init_retry_delay_s: float = 2.0  # Segundos de espera entre intentos de inicialización

    redis_url: str = "redis://localhost:6379/0"  # Redis donde vive el Stream de eventos (env REDIS_URL)
    outbox_stream: str = "stream:ordenes"  # Nombre del Redis Stream destino (env OUTBOX_STREAM; compose lo rellena desde STREAM_ORDENES)
    outbox_poll_interval_seconds: float = 1.0  # Cada cuántos segundos el worker revisa eventos pendientes
    outbox_batch_size: int = 50  # Máximo de eventos que se publican por ciclo
    outbox_worker_enabled: bool = True  # Si es False no se lanza el worker en segundo plano (útil en tests)
    shutdown_timeout_s: float = 10.0  # Tiempo máximo que se espera al worker del Outbox al apagar el servicio

    catalogo_url: str = ""  # URL de catalogo-service (http://catalogo-service:8000). Vacío = integración APAGADA (los precios del cliente se aceptan como antes)
    catalogo_timeout_s: float = 3.0  # Timeout de lectura hacia catalogo-service
    catalogo_max_intentos: int = 2  # Reintentos ante error de red/5xx (reservar/liberar son idempotentes por referencia)

    pagos_stream: str = "stream:pagos"  # Stream donde pagos-service publica pago.aprobado / pago.rechazado (env PAGOS_STREAM)
    pagos_dlq_stream: str = "stream:pagos:dlq"  # Mensajes de pagos que no se pudieron procesar tras varios intentos
    pagos_consumer_group: str = "cg-pedidos-pagos"  # Grupo de consumidores de pedidos sobre stream:pagos
    pagos_consumer_name: str = "pedidos-worker-1"  # Nombre de este consumidor dentro del grupo
    pagos_consumer_enabled: bool = True  # Si es False no se lanza el consumidor de pagos (solo aplica con worker en segundo plano)
    pagos_max_entregas: int = 5  # Intentos antes de mandar un mensaje a la DLQ

    guest_tokens_enabled: bool = False  # SOLO desarrollo: habilita POST /auth/guest (emite JWT "cliente" anónimos para la tienda web). En producción usa un IdP real
    guest_token_ttl_minutos: int = 480  # Vigencia del token de invitado

    cors_origins: str = "http://localhost:8080,http://127.0.0.1:8080"  # Orígenes del navegador permitidos (CSV)

    jwt_secret: str = "cambia-este-secreto-de-desarrollo-por-uno-largo-y-aleatorio-123456"  # Secreto HS256 compartido (mismo valor por defecto que infra/.env)
    jwt_algorithm: str = "HS256"  # Algoritmo de firma esperado del token
    jwt_issuer: str = "techcore-cloud"  # Claim "iss" exigido (alineado con infra/.env y pagos-service)
    jwt_audience: str = "techcore-api"  # Claim "aud" exigido (alineado con infra/.env y pagos-service)
    jwt_jwks_url: str | None = None  # Si se define (no vacío) se validan tokens RS256 contra este JWKS
    jwt_leeway_s: int = 10  # Tolerancia en segundos al validar exp/iat por desfase de relojes

    otel_enabled: bool = True  # Interruptor global de OpenTelemetry (env OTEL_ENABLED)
    otel_exporter_otlp_endpoint: str | None = None  # URL BASE de Jaeger, p. ej. http://jaeger:4318 (se le añade /v1/traces)


    @property  # Lista ya separada de orígenes CORS
    def cors_lista(self) -> list[str]:  # "a,b" -> ["a", "b"]
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]  # Ignora vacíos y espacios


@lru_cache  # Cachea el resultado: todos los llamadores comparten la misma instancia de Settings
def get_settings() -> Settings:  # Fábrica de configuración; no recibe datos, devuelve Settings ya validado
    return Settings()  # Lee entorno/.env en este momento y valida tipos (lanza ValidationError si algo es inválido)
