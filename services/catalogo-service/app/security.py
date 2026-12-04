"""JWT + RBAC de catalogo-service (mismo contrato que pedidos/pagos/notificaciones).

Roles: cliente, admin, operador y `servicio` (token interno de corta vida que emiten
pedidos-service y notificaciones-ops-service para hablar entre sí). Los claims de rol se leen de
`roles` (lista), `role` o `rol`.
"""
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from app.config import Settings, get_settings

bearer_scheme = HTTPBearer(auto_error=False)
VALID_ROLES = {"cliente", "admin", "operador", "servicio"}
ROLE_CLAIM_KEYS = ("roles", "role", "rol")


@dataclass(frozen=True)
class Actor:
    subject: str
    roles: frozenset[str]

    def has_role(self, *roles: str) -> bool:
        return bool(self.roles.intersection(roles))


@lru_cache
def _get_jwks_client(url: str) -> PyJWKClient:
    return PyJWKClient(url)


def decode_token(token: str, settings: Settings) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "options": {"verify_aud": bool(settings.jwt_audience), "require": ["exp"]},
        "leeway": settings.jwt_leeway_s,
    }
    if settings.jwt_audience:
        kwargs["audience"] = settings.jwt_audience
    if settings.jwt_issuer:
        kwargs["issuer"] = settings.jwt_issuer
    if settings.jwt_jwks_url:
        signing_key = _get_jwks_client(settings.jwt_jwks_url).get_signing_key_from_jwt(token)
        return jwt.decode(token, signing_key.key, algorithms=["RS256"], **kwargs)
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm], **kwargs)


def extract_actor_from_claims(claims: dict[str, Any]) -> Actor:
    subject = str(claims.get("sub") or "").strip()
    if not subject:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token sin sujeto válido")
    raw_roles: list[Any] = []
    for clave in ROLE_CLAIM_KEYS:
        valor = claims.get(clave)
        if isinstance(valor, str):
            raw_roles.append(valor)
        elif isinstance(valor, (list, tuple, set)):
            raw_roles.extend(valor)
    roles = frozenset(str(r).strip().lower() for r in raw_roles if str(r).strip().lower() in VALID_ROLES)
    return Actor(subject=subject, roles=roles)


async def get_current_actor(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> Actor:
    if credentials is None or not credentials.credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Autenticación requerida")
    settings: Settings = getattr(request.app.state, "settings", get_settings())
    try:
        claims = decode_token(credentials.credentials, settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido o expirado") from exc
    return extract_actor_from_claims(claims)


def requiere_roles(*permitidos: str):
    """Dependencia FastAPI: exige al menos uno de los roles indicados (403 si no)."""

    async def _dep(actor: Actor = Depends(get_current_actor)) -> Actor:
        if not actor.has_role(*permitidos):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Rol requerido: {', '.join(sorted(permitidos))}",
            )
        return actor

    return _dep
