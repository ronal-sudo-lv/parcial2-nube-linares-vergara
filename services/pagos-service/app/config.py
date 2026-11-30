"""Configuración centralizada (12-factor): todo viene de variables de entorno."""

from functools import lru_cache  # lru_cache: construye Settings una sola vez por proceso

from pydantic_settings import BaseSettings, SettingsConfigDict  # BaseSettings: lee entorno y valida tipos


class Settings(BaseSettings):  # Contenedor tipado de toda la configuración del servicio
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)  # Ignora variables desconocidas; nombres de variable sin distinguir mayúsculas

    # --- Servicio ---
    service_name: str = "pagos-service"  # Nombre lógico (logs y service.name en Jaeger)
    environment: str = "dev"  # dev | prod (dev_token se deshabilita en prod)
    log_level: str = "INFO"  # Nivel de logging

    # --- PostgreSQL (Database-per-Service: esquema propio) ---
    database_url: str = "postgresql+asyncpg://pagos_user:pagos_dev_pwd@localhost:5432/techcore_db"  # DSN async (password = init-schemas.sql)
    db_schema: str | None = "pagos_schema"  # Esquema propio; "" = sin esquema (SQLite en tests)
    db_pool_size: int = 5  # Conexiones permanentes del pool
    db_max_overflow: int = 5  # Conexiones extra bajo carga
    db_init_max_attempts: int = 15  # Intentos de crear esquema/tablas al arrancar (Postgres puede estar levantando)
    db_init_retry_delay_s: float = 2.0  # Segundos entre intentos de inicialización

    # --- Redis (llaves de idempotencia) ---
    redis_url: str = "redis://localhost:6379/0"  # Redis de idempotencia
    idempotency_ttl_s: int = 86_400  # Vida de la respuesta final: 24 h
    idempotency_lock_ttl_s: int = 60  # Vida de la reserva "en curso" (SET NX EX)

    # --- Pasarela externa (ACL) ---
    pasarela_base_url: str = "http://pagos-service:8002/pasarela-sim/v1"  # DNS del servicio en la red Docker + puerto INTERNO 8002 (el simulador vive en este mismo proceso)
    pasarela_modo_inicial: str = "NORMAL"  # Modo inicial del simulador
    pasarela_timeout_conexion_s: float = 1.0  # Timeout de conexión HTTP
    pasarela_timeout_lectura_s: float = 3.0  # Timeout de lectura HTTP
    pasarela_max_intentos: int = 3  # Intentos totales por operación (tenacity)
    pasarela_backoff_base_s: float = 0.2  # Base del backoff exponencial
    pasarela_backoff_max_s: float = 2.0  # Techo del backoff
    breaker_fail_max: int = 5  # Fallos consecutivos que abren el circuito
    breaker_reset_timeout_s: int = 30  # Segundos en OPEN antes de pasar a HALF-OPEN

    # --- Simulador de la pasarela ---
    sim_latencia_lenta_ms: int = 5_000  # Latencia del modo LENTO
    sim_fallos_transitorios: int = 2  # Cuántos 503 devuelve por referencia el modo FALLO_TRANSITORIO

    # --- JWT / RBAC ---
    jwt_secret: str = "cambia-este-secreto-de-desarrollo-por-uno-largo-y-aleatorio-123456"  # Secreto HS256 de desarrollo
    jwt_algorithm: str = "HS256"  # Algoritmo (en modo JWKS se usa RS256 si no es HS256)
    jwt_jwks_url: str | None = None  # URL JWKS; vacío/None = modo HS256
    jwt_issuer: str | None = "techcore-cloud"  # Emisor exigido
    jwt_audience: str | None = "techcore-api"  # Audiencia exigida
    jwt_leeway_s: int = 10  # Tolerancia de reloj en segundos

    # --- OpenTelemetry ---
    otel_enabled: bool = True  # Interruptor global de trazas
    otel_exporter_otlp_endpoint: str = "http://localhost:4318"  # URL BASE de Jaeger (se le añade /v1/traces)

    @property  # Propiedad calculada, no una variable de entorno
    def esquema(self) -> str | None:  # Devuelve el esquema efectivo
        """Esquema PostgreSQL efectivo (cadena vacía = sin esquema, p. ej. SQLite en tests)."""
        return self.db_schema or None  # "" -> None


@lru_cache  # Una sola instancia compartida
def get_settings() -> Settings:  # Fábrica de configuración
    return Settings()  # Lee el entorno y valida
