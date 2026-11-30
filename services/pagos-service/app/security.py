"""Autenticación stateless (JWT) y autorización por roles (RBAC).

Dos modos de verificación de firma, según configuración:
  * JWKS  (JWT_JWKS_URL definido): clave pública del emisor (RS256/ES256), con caché de claves.
  * HS256 (desarrollo): secreto compartido JWT_SECRET.

Roles del sistema: cliente, admin, operador. Se leen de los claims `roles` (lista), `role` o `rol`.
"""

import asyncio  # asyncio.to_thread: ejecuta la descarga bloqueante del JWKS fuera del event loop
import logging  # logging: auditoría de rechazos
from dataclasses import dataclass  # Clase de datos inmutable
from typing import Any  # Tipo de los claims

import jwt  # PyJWT
from fastapi import Depends, HTTPException, Request, status  # Piezas de FastAPI
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer  # Extrae el Bearer token
from jwt import PyJWKClient  # Cliente JWKS con caché

from .config import Settings  # Configuración JWT

logger = logging.getLogger(__name__)  # Logger del módulo

ROL_CLIENTE = "cliente"  # Rol: comprador
ROL_ADMIN = "admin"  # Rol: administrador
ROL_OPERADOR = "operador"  # Rol: personal de operación
ROLES_VALIDOS = frozenset({ROL_CLIENTE, ROL_ADMIN, ROL_OPERADOR})  # Únicos roles reconocidos
CLAVES_ROL = ("roles", "role", "rol")  # Nombres de claim aceptados para los roles


@dataclass(frozen=True)  # Inmutable
class Principal:  # Identidad autenticada
    sub: str  # Sujeto (usuario)
    roles: frozenset[str]  # Roles válidos

    @property  # Se usa como atributo
    def es_personal(self) -> bool:  # ¿Es personal interno?
        """admin u operador (ven datos de cualquier cliente)."""
        return bool(self.roles & {ROL_ADMIN, ROL_OPERADOR})  # Intersección no vacía


def extraer_roles(claims: dict[str, Any]) -> frozenset[str]:  # Claims -> roles válidos, sin fallar con datos raros
    brutos: list[Any] = []  # Acumulador de valores sin filtrar
    for clave in CLAVES_ROL:  # Revisa roles, role y rol
        valor = claims.get(clave)  # Valor del claim
        if isinstance(valor, str):  # Un solo rol como texto
            brutos.append(valor)  # Se agrega
        elif isinstance(valor, (list, tuple, set)):  # Varios roles
            brutos.extend(valor)  # Se agregan todos
    normalizados = (str(r).strip().lower() for r in brutos)  # str() evita TypeError con elementos no hashables o no texto
    return frozenset(r for r in normalizados if r in ROLES_VALIDOS)  # Solo roles conocidos


class VerificadorJWT:  # Valida firma y claims de los tokens
    def __init__(self, settings: Settings) -> None:  # Prepara el cliente JWKS si corresponde
        self._s = settings  # Guarda la configuración
        self._jwks = (  # Cliente JWKS o None
            PyJWKClient(settings.jwt_jwks_url, cache_keys=True, lifespan=3600, timeout=3)  # Caché de llaves 1 h, timeout 3 s
            if settings.jwt_jwks_url  # Solo si hay URL
            else None  # Modo HS256
        )  # Fin de la asignación

    async def verificar(self, token: str) -> dict[str, Any]:  # Devuelve los claims o lanza PyJWTError
        s = self._s  # Atajo a la configuración
        if self._jwks is not None:  # Modo JWKS
            # PyJWKClient usa urllib (bloqueante): se ejecuta fuera del event loop.
            clave = (await asyncio.to_thread(self._jwks.get_signing_key_from_jwt, token)).key  # Llave pública según el kid del token
            algoritmos = [s.jwt_algorithm if s.jwt_algorithm != "HS256" else "RS256"]  # Algoritmo asimétrico
        else:  # Modo desarrollo
            clave = s.jwt_secret  # Secreto compartido
            algoritmos = ["HS256"]  # Solo HS256
        return jwt.decode(  # Valida firma, exp, iss y aud
            token,  # Token recibido
            clave,  # Llave de verificación
            algorithms=algoritmos,  # Lista blanca de algoritmos
            audience=s.jwt_audience or None,  # Audiencia esperada
            issuer=s.jwt_issuer or None,  # Emisor esperado
            leeway=s.jwt_leeway_s,  # Tolerancia de reloj
            options={"require": ["exp", "sub"], "verify_aud": bool(s.jwt_audience)},  # exp y sub obligatorios
        )  # Fin de jwt.decode


_bearer = HTTPBearer(auto_error=False)  # Extractor Bearer; sin auto_error para responder nuestro 401 uniforme


def _no_autenticado(detalle: str) -> HTTPException:  # Construye un 401 en el formato uniforme
    return HTTPException(  # Excepción HTTP
        status_code=status.HTTP_401_UNAUTHORIZED,  # 401
        detail={"codigo": "NO_AUTENTICADO", "mensaje": detalle, "detalle": {}},  # Cuerpo {codigo, mensaje, detalle}
        headers={"WWW-Authenticate": "Bearer"},  # Cabecera estándar
    )  # Fin de HTTPException


async def obtener_principal(  # Dependencia: autentica la petición
    request: Request,  # Petición (acceso a app.state)
    credenciales: HTTPAuthorizationCredentials | None = Depends(_bearer),  # Bearer o None
) -> Principal:  # Devuelve el Principal o lanza 401
    if credenciales is None:  # No vino Authorization
        raise _no_autenticado("Falta el token Bearer.")  # 401
    verificador: VerificadorJWT = request.app.state.verificador  # Verificador de la app
    try:  # Valida el token
        claims = await verificador.verificar(credenciales.credentials)  # Claims válidos
    except (jwt.PyJWTError, jwt.exceptions.PyJWKClientError) as exc:  # Token inválido, expirado, JWKS inaccesible...
        logger.info("jwt_rechazado", extra={"motivo": type(exc).__name__})  # Auditoría sin datos sensibles
        raise _no_autenticado("Token inválido o expirado.") from exc  # 401 genérico

    return Principal(sub=str(claims["sub"]), roles=extraer_roles(claims))  # Principal con roles normalizados


def requiere_roles(*permitidos: str):  # Fábrica de dependencias RBAC
    """Dependencia FastAPI: exige al menos uno de los roles indicados (403 si no)."""
    permitidos_set = frozenset(permitidos)  # Roles aceptados

    async def _dependencia(principal: Principal = Depends(obtener_principal)) -> Principal:  # Dependencia concreta
        if not (principal.roles & permitidos_set):  # Sin ningún rol permitido
            logger.info(  # Auditoría del rechazo
                "rbac_denegado",  # Evento
                extra={"sub": principal.sub, "roles": sorted(principal.roles), "requeridos": sorted(permitidos_set)},  # Contexto
            )  # Fin del log
            raise HTTPException(  # 403
                status_code=status.HTTP_403_FORBIDDEN,  # Código
                detail={  # Cuerpo uniforme
                    "codigo": "ROL_INSUFICIENTE",  # Código estable
                    "mensaje": "No tienes permisos para esta operación.",  # Mensaje
                    "detalle": {"requeridos": sorted(permitidos_set)},  # Roles necesarios
                },  # Fin del detalle
            )  # Fin de HTTPException
        return principal  # Autorizado

    return _dependencia  # Devuelve la dependencia
