from dataclasses import dataclass  # dataclass: clase de datos inmutable para el Actor
from functools import lru_cache  # lru_cache: un único cliente JWKS por URL (conserva su caché de llaves)
from typing import Any  # Any: los claims del JWT son heterogéneos
import jwt  # PyJWT: decodifica y valida tokens
from jwt import PyJWKClient  # Cliente que descarga y cachea llaves públicas desde una URL JWKS
from fastapi import Depends, HTTPException, Request, status  # Piezas de FastAPI para dependencias y errores HTTP
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer  # Extrae "Authorization: Bearer <token>"

from app.config import Settings, get_settings  # Configuración JWT

bearer_scheme = HTTPBearer(auto_error=False)  # auto_error=False: si falta el header respondemos nosotros 401
VALID_ROLES = {"cliente", "admin", "operador"}  # Únicos roles reconocidos
ROLE_CLAIM_KEYS = ("roles", "role", "rol")  # Nombres de claim aceptados para el/los rol(es)


@dataclass(frozen=True)  # Inmutable
class Actor:  # Identidad autenticada de la petición
    subject: str  # Identificador del usuario (claim "sub")
    roles: frozenset[str]  # Roles válidos que tiene

    def has_role(self, *roles: str) -> bool:  # ¿Tiene al menos uno de estos roles?
        return bool(self.roles.intersection(roles))  # Intersección no vacía = True


@lru_cache  # Evita descargar el JWKS en cada petición
def _get_jwks_client(url: str) -> PyJWKClient:  # Entrada: URL del JWKS; salida: cliente reutilizable
    return PyJWKClient(url)  # La descarga ocurre en la primera validación


def decode_token(token: str, settings: Settings) -> dict[str, Any]:  # Valida firma y claims; devuelve el payload
    decode_options = {"verify_aud": bool(settings.jwt_audience), "require": ["exp"]}  # Verifica audiencia y EXIGE exp (un token sin caducidad se rechaza)
    kwargs: dict[str, Any] = {  # Parámetros comunes de jwt.decode
        "algorithms": [settings.jwt_algorithm],  # Solo el algoritmo configurado
        "options": decode_options,  # Opciones definidas arriba
        "leeway": settings.jwt_leeway_s,  # Tolerancia de reloj en segundos
    }  # Fin de kwargs
    if settings.jwt_audience:  # Si hay audiencia esperada
        kwargs["audience"] = settings.jwt_audience  # El claim "aud" debe coincidir
    if settings.jwt_issuer:  # Si hay emisor esperado
        kwargs["issuer"] = settings.jwt_issuer  # El claim "iss" debe coincidir

    if settings.jwt_jwks_url:  # Modo JWKS: llaves públicas RS256
        jwks_client = _get_jwks_client(settings.jwt_jwks_url)  # Cliente cacheado
        signing_key = jwks_client.get_signing_key_from_jwt(token)  # Busca la llave por el "kid" del token
        return jwt.decode(token, signing_key.key, algorithms=["RS256"], **{k: v for k, v in kwargs.items() if k != "algorithms"})  # Valida con RS256

    return jwt.decode(token, settings.jwt_secret, **kwargs)  # Modo desarrollo: HS256 con secreto compartido


def extract_actor_from_claims(claims: dict[str, Any]) -> Actor:  # Claims -> Actor; 401 si no hay sujeto
    subject = str(claims.get("sub") or "").strip()  # Sujeto como texto sin espacios
    if not subject:  # Token sin "sub" utilizable
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token sin sujeto válido")  # 401

    raw_roles: list[Any] = []  # Acumulador de roles sin filtrar
    claves_presentes = [k for k in ROLE_CLAIM_KEYS if claims.get(k) is not None]  # Cuáles de roles/role/rol vienen
    for clave in claves_presentes:  # Recorre cada claim de rol presente
        valor = claims[clave]  # Valor del claim
        if isinstance(valor, str):  # Un solo rol como texto
            raw_roles.append(valor)  # Se agrega
        elif isinstance(valor, (list, tuple, set)):  # Varios roles
            raw_roles.extend(valor)  # Se agregan todos

    if not claves_presentes and isinstance(claims.get("realm_access"), dict):  # Compatibilidad estilo Keycloak
        realm_roles = claims["realm_access"].get("roles", [])  # Roles dentro de realm_access
        if isinstance(realm_roles, str):  # Un solo rol
            raw_roles.append(realm_roles)  # Se agrega
        elif isinstance(realm_roles, (list, tuple, set)):  # Lista de roles
            raw_roles.extend(realm_roles)  # Se agregan

    filtered = frozenset(  # Normaliza y filtra a los roles reconocidos
        str(r).strip().lower() for r in raw_roles if str(r).strip().lower() in VALID_ROLES  # minúsculas, sin espacios, solo VALID_ROLES
    )  # Fin del filtrado
    return Actor(subject=subject, roles=filtered)  # Actor listo para los endpoints


async def get_current_actor(  # Dependencia FastAPI: autentica la petición
    request: Request,  # Petición (para leer app.state.settings)
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),  # Token Bearer o None
) -> Actor:  # Devuelve el Actor o lanza 401
    if credentials is None or not credentials.credentials:  # Sin header o token vacío
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Autenticación requerida")  # 401 explícito

    settings: Settings = getattr(request.app.state, "settings", get_settings())  # Settings de la app (tests las inyectan) o las globales
    try:  # Intenta validar el token
        claims = decode_token(credentials.credentials, settings)  # Firma, exp, iss, aud
    except jwt.PyJWTError as exc:  # Mal formado, firma inválida, expirado, claim faltante, JWKS inaccesible...
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido o expirado") from exc  # 401 genérico

    return extract_actor_from_claims(claims)  # Construye el Actor desde los claims
