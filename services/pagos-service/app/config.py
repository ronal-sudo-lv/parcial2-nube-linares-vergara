"""Configuración centralizada (12-factor): todo viene de variables de entorno."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    service_name: str = "pagos-service"
    log_level: str = "INFO"
    environment: str = "development"

    cors_origins: str = "http://localhost:8080,http://127.0.0.1:8080"

    # Base de datos
    database_url: str = "postgresql+asyncpg://techcore:techcore@techcore-postgres:5432/techcore"
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_init_max_attempts: int = 10
    db_init_retry_delay_s: float = 1.5

    # Redis e idempotencia
    redis_url: str = "redis://techcore-redis:6379/0"
    idempotency_ttl_s: int = 86400
    idempotency_lock_ttl_s: int = 30

    # Pedidos / pasarela
    pedidos_url: str = "http://techcore-pedidos:8000"
    pedidos_timeout_s: float = 5.0
    payment_provider: str = "simulador"
    pasarela_base_url: str = "http://techcore-pedidos:8000/pasarela-sim/v1"
    pasarela_timeout_conexion_s: float = 3.0
    pasarela_timeout_lectura_s: float = 5.0
    pasarela_modo_inicial: str = "aprobado"
    pasarela_max_intentos: int = 3
    pasarela_backoff_base_s: float = 0.5
    pasarela_backoff_max_s: float = 5.0
    breaker_fail_max: int = 5
    breaker_reset_timeout_s: float = 30.0
    mercadopago_api_url: str = "https://api.mercadopago.com"
    sim_latencia_lenta_ms: int = 0
    sim_fallos_transitorios: int = 0

    # Seguridad / JWT
    jwt_jwks_url: str = ""
    jwt_leeway_s: int = 10
    jwt_issuer: str = ""
    jwt_audience: str = ""
    jwt_secret: str = "dev-secret-change-me"

    # Telemetría / OTel
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://techcore-jaeger:4317"

    @property
    def cors_lista(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def esquema(self) -> str | None:
        url = str(self.database_url or "")
        return None if url.startswith("sqlite") else "pagos"


@lru_cache
def get_settings() -> Settings:
    return Settings()
