"""JWT interno de servicio (HS256 de desarrollo) para que pagos-service consulte a pedidos-service."""
import time

import jwt

from .config import Settings


def emitir_token_servicio(settings: Settings, roles: tuple[str, ...] = ("operador",), sub: str = "pagos-service", ttl_s: int = 60) -> str:
    ahora = int(time.time())
    claims = {"sub": sub, "roles": list(roles), "iat": ahora, "exp": ahora + ttl_s,
              "iss": settings.jwt_issuer, "aud": settings.jwt_audience}
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")
