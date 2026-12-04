"""JWT interno de servicio (HS256 de desarrollo) para llamar a catalogo-service y pedidos-service."""
import time

import jwt

from app.config import Settings


def emitir_token_servicio(settings: Settings, roles: tuple[str, ...], sub: str = "notificaciones-ops-service", ttl_s: int = 60) -> str:
    ahora = int(time.time())
    claims = {"sub": sub, "roles": list(roles), "iat": ahora, "exp": ahora + ttl_s,
              "iss": settings.jwt_issuer, "aud": settings.jwt_audience}
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
