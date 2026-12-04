from dataclasses import dataclass  # dataclass: clase de datos inmutable para el Actor
from functools import lru_cache  # lru_cache: reutiliza un único cliente JWKS por URL (y su caché de llaves)
from typing import Any  # Any: tipo para los claims del JWT, que son heterogéneos
import jwt  # PyJWT: decodifica y valida tokens
from jwt import PyJWKClient  # Cliente que descarga y cachea llaves públicas desde una URL JWKS
from fastapi import Depends, HTTPException, Request, status  # Piezas de FastAPI para dependencias y errores HTTP
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer  # Extrae el header "Authorization: Bearer <token>"
from sqlalchemy.ext.asyncio import AsyncSession  # Tipo de la sesión (para get_db)

from app.config import Settings, get_settings  # Configuración JWT
from app.database import get_db_session  # Dependencia que entrega la sesión de BD

bearer_scheme = HTTPBearer(auto_error=False)  # auto_error=False: si falta el header no responde 403 solo; nosotros devolvemos 401
VALID_ROLES = {"cliente", "admin", "operador"}  # Únicos roles reconocidos; cualquier otro se descarta
ROLE_CLAIM_KEYS = ("roles", "role", "rol")  # Nombres de claim aceptados para el/los rol(es) del usuario


@dataclass(frozen=True)  # Inmutable: un Actor no puede alterarse tras validarse
class Actor:  # Identidad autenticada de la petición
    subject: str  # Identificador del usuario (claim "sub")
    roles: frozenset[str]  # Conjunto de roles válidos que tiene

    def has_role(self, *roles: str) -> bool:  # ¿Tiene al menos uno de estos roles?
        return bool(self.roles.intersection(roles))  # Intersección no vacía = True


@lru_cache  # Un solo PyJWKClient por URL: conserva su caché de llaves y evita una descarga por petición
def _get_jwks_client(url: str) -> PyJWKClient:  # Entrada: URL del JWKS; salida: cliente reutilizable
    return PyJWKClient(url)  # Crea el cliente (la descarga ocurre en la primera validación)


def decode_token(token: str, settings: Settings) -> dict[str, Any]:  # Valida firma y claims; devuelve el payload del JWT
    decode_options = {"verify_aud": bool(settings.jwt_audience), "require": ["exp"]}  # Verifica audiencia si está configurada y EXIGE exp (un token sin caducidad se rechaza)
    kwargs: dict[str, Any] = {  # Parámetros comunes de jwt.decode
        "algorithms": [settings.jwt_algorithm],  # Solo se acepta el algoritmo configurado (evita ataques de confusión de algoritmo)
        "options": decode_options,  # Opciones definidas arriba
        "leeway": settings.jwt_leeway_s,  # Tolerancia de reloj en segundos
    }  # Fin de kwargs
    if settings.jwt_audience:  # Si hay audiencia esperada
        kwargs["audience"] = settings.jwt_audience  # El claim "aud" debe coincidir
    if settings.jwt_issuer:  # Si hay emisor esperado
        kwargs["issuer"] = settings.jwt_issuer  # El claim "iss" debe coincidir

    if settings.jwt_jwks_url:  # Modo JWKS: emisor externo con llaves públicas RS256
        jwks_client = _get_jwks_client(settings.jwt_jwks_url)  # Cliente cacheado
        signing_key = jwks_client.get_signing_key_from_jwt(token)  # Busca la llave por el "kid" del header del token
        return jwt.decode(token, signing_key.key, algorithms=["RS256"], **{k: v for k, v in kwargs.items() if k != "algorithms"})  # Valida con RS256 (se quita "algorithms" duplicado de kwargs)

    return jwt.decode(token, settings.jwt_secret, **kwargs)  # Modo desarrollo: HS256 con secreto compartido


def extract_actor_from_claims(claims: dict[str, Any]) -> Actor:  # Convierte los claims en un Actor; lanza 401 si no hay sujeto
    subject = str(claims.get("sub") or "").strip()  # Sujeto como texto sin espacios
    if not subject:  # Token sin "sub" utilizable
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token sin sujeto válido")  # 401: no se sabe quién es

    raw_roles: list[Any] = []  # Acumulador de roles sin filtrar
    claves_presentes = [k for k in ROLE_CLAIM_KEYS if claims.get(k) is not None]  # Cuáles de roles/role/rol vienen en el token
    for clave in claves_presentes:  # Recorre cada claim de rol presente
        valor = claims[clave]  # Valor del claim
        if isinstance(valor, str):  # Un solo rol como texto
            raw_roles.append(valor)  # Se agrega tal cual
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
    return Actor(subject=subject, roles=filtered)  # Actor listo para las dependencias


async def get_current_actor(  # Dependencia FastAPI: autentica la petición
    request: Request,  # Petición actual (para leer app.state.settings)
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),  # Token Bearer o None si no vino
) -> Actor:  # Devuelve el Actor o lanza 401
    if credentials is None or not credentials.credentials:  # Sin header o token vacío
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Autenticación requerida")  # 401 explícito

    settings: Settings = getattr(request.app.state, "settings", get_settings())  # Settings de la app (tests las inyectan) o las globales
    try:  # Intenta validar el token
        claims = decode_token(credentials.credentials, settings)  # Firma, exp, iss, aud
    except jwt.PyJWTError as exc:  # Token mal formado, firma inválida, expirado, claim faltante, JWKS inaccesible...
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token inválido o expirado") from exc  # 401 genérico (no revela el motivo)

    return extract_actor_from_claims(claims)  # Construye el Actor desde los claims


async def get_redis_client(request: Request):  # Dependencia opcional: entrega el cliente Redis de la app
    return getattr(request.app.state, "redis", None)  # None si no hay Redis configurado


async def get_db(session: AsyncSession = Depends(get_db_session)) -> AsyncSession:  # Alias de dependencia de sesión
    return session  # Devuelve la misma sesión recibida
