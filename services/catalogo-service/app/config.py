"""Configuración de catalogo-service (12-factor: todo llega por variables de entorno)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    service_name: str = "catalogo-service"
    service_port: int = 8000  # Puerto INTERNO; el host publica 8001
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://catalogo_user:catalogo_dev_pwd@localhost:5432/techcore_db"
    db_schema: str = "catalogo_schema"
    db_init_max_attempts: int = 10
    db_init_retry_delay_s: float = 2.0

    redis_url: str = "redis://localhost:6379/0"
    lock_ttl_ms: int = 5_000  # Vigencia del lock distribuido por producto (se libera solo si el proceso muere)
    lock_espera_s: float = 3.0  # Cuánto espera una petición para obtener el lock antes de responder 503
    shutdown_timeout_s: float = 10.0

    seed_enabled: bool = True  # Inserta 6 productos de ejemplo SOLO si la tabla está vacía
    cors_origins: str = "http://localhost:8080,http://127.0.0.1:8080"  # Orígenes permitidos (CSV)

    jwt_secret: str = "cambia-este-secreto-de-desarrollo-por-uno-largo-y-aleatorio-123456"
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "techcore-cloud"
    jwt_audience: str = "techcore-api"
    jwt_jwks_url: str | None = None
    jwt_leeway_s: int = 10

    otel_enabled: bool = True
    otel_exporter_otlp_endpoint: str | None = None

    @property
    def cors_lista(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
