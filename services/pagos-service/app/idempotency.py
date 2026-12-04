"""Llaves de idempotencia en Redis (primera línea de defensa).

Protocolo por operación (scope + Idempotency-Key):
  1. SET idemp:{scope}:{key} IN_PROGRESS NX EX lock_ttl   (equivale al SETNX del diagrama)
       - ganó el SET  -> NEW: ejecuta la operación.
       - perdió       -> lee el valor:
            DONE + mismo hash  -> REPLAY (devuelve la respuesta guardada, sin cobrar).
            DONE/IN_PROGRESS con otro hash -> CONFLICT (misma llave, otro cuerpo).
            IN_PROGRESS        -> IN_PROGRESS (otra petición idéntica en curso).
  2. Al terminar: SET ... DONE {status, body} EX 24 h.
  3. Si falla de forma reintentable (pasarela caída): DEL, para que el cliente reintente.

Si Redis no responde, el servicio degrada con elegancia: sigue funcionando solo con la
restricción UNIQUE de PostgreSQL (y la llave Idempotency-Key reenviada a la pasarela).
Un registro corrupto en Redis se trata igual (se ignora y manda PostgreSQL), nunca da 500.
"""

import json  # Serializa/deserializa los registros
import logging  # Avisos de degradación
from dataclasses import dataclass  # Clases de datos
from enum import Enum  # Enumeración de resultados
from typing import Any  # Tipos

from redis.asyncio import Redis  # Cliente Redis async
from redis.exceptions import RedisError  # Error base de Redis

logger = logging.getLogger(__name__)  # Logger del módulo

_EN_CURSO = "IN_PROGRESS"  # Marcador de operación en curso
_HECHO = "DONE"  # Marcador de operación terminada


class Inicio(Enum):  # Resultado de intentar comenzar una operación
    NUEVA = "NUEVA"  # Se puede ejecutar
    REPLAY = "REPLAY"  # Ya hecha: devolver lo guardado
    EN_CURSO = "EN_CURSO"  # Otra idéntica en ejecución
    CONFLICTO = "CONFLICTO"  # Misma llave, cuerpo distinto


@dataclass(frozen=True)  # Inmutable
class RegistroIdempotente:  # Respuesta guardada
    request_hash: str  # Hash del cuerpo original
    http_status: int  # Código HTTP original
    body: dict[str, Any]  # Cuerpo original


@dataclass(frozen=True)  # Inmutable
class ResultadoInicio:  # Resultado de comenzar()
    resultado: Inicio  # Qué hacer
    registro: RegistroIdempotente | None = None  # Respuesta guardada (solo en REPLAY)


class IdempotencyStore:  # Almacén de llaves sobre Redis
    def __init__(self, redis: Redis, ttl_s: int, lock_ttl_s: int) -> None:  # Dependencias y tiempos
        self._r = redis  # Cliente Redis
        self._ttl = ttl_s  # Vida del resultado final
        self._lock_ttl = lock_ttl_s  # Vida de la reserva

    @staticmethod  # No usa self
    def _clave(scope: str, key: str) -> str:  # Construye la clave Redis
        return f"idemp:{scope}:{key}"  # p. ej. idemp:pago:abc12345

    async def comenzar(self, scope: str, key: str, request_hash: str) -> ResultadoInicio:  # Reserva la llave o informa su estado
        clave = self._clave(scope, key)  # Clave Redis
        marcador = json.dumps({"status": _EN_CURSO, "hash": request_hash})  # Valor "en curso"
        try:  # Protegido contra fallos de Redis y registros corruptos
            for _ in range(3):  # reintento por si la llave expira entre SET y GET
                if await self._r.set(clave, marcador, nx=True, ex=self._lock_ttl):  # SET NX: solo si no existe
                    return ResultadoInicio(Inicio.NUEVA)  # Ganamos la reserva
                crudo = await self._r.get(clave)  # Lee el valor existente
                if crudo is None:  # Expiró entre el SET y el GET
                    continue  # Reintenta
                dato = json.loads(crudo)  # Decodifica el registro
                if dato.get("hash") != request_hash:  # Cuerpo distinto con la misma llave
                    return ResultadoInicio(Inicio.CONFLICTO)  # Conflicto
                if dato.get("status") == _HECHO:  # Ya terminó
                    return ResultadoInicio(  # Repetición idempotente
                        Inicio.REPLAY,  # Resultado
                        RegistroIdempotente(dato["hash"], int(dato["http_status"]), dato["body"]),  # Respuesta guardada
                    )  # Fin de ResultadoInicio
                return ResultadoInicio(Inicio.EN_CURSO)  # Aún en ejecución
            return ResultadoInicio(Inicio.EN_CURSO)  # Tras 3 intentos sin éxito, se asume en curso
        except RedisError as exc:  # Redis caído o lento
            logger.warning("redis_idempotencia_no_disponible", extra={"op": "comenzar", "error": str(exc)[:200]})  # Aviso
            return ResultadoInicio(Inicio.NUEVA)  # fail-open: PostgreSQL sigue protegiendo
        except (ValueError, KeyError, TypeError, AttributeError) as exc:  # Registro corrupto o con otro formato
            logger.warning("redis_idempotencia_registro_invalido", extra={"op": "comenzar", "error": str(exc)[:200]})  # Aviso
            return ResultadoInicio(Inicio.NUEVA)  # Se ignora el registro; PostgreSQL protege contra duplicados

    async def completar(  # Guarda el resultado final
        self, scope: str, key: str, request_hash: str, http_status: int, body: dict[str, Any]  # Datos a guardar
    ) -> None:  # No devuelve nada
        valor = json.dumps(  # Serializa el registro
            {"status": _HECHO, "hash": request_hash, "http_status": http_status, "body": body},  # Estructura
            default=str,  # Convierte tipos no JSON (UUID, Decimal) a texto
        )  # Fin de json.dumps
        try:  # Redis puede fallar
            await self._r.set(self._clave(scope, key), valor, ex=self._ttl)  # Guarda con TTL de 24 h
        except RedisError as exc:  # Fallo de Redis
            logger.warning("redis_idempotencia_no_disponible", extra={"op": "completar", "error": str(exc)[:200]})  # Solo aviso

    async def liberar(self, scope: str, key: str) -> None:  # Libera la reserva en curso
        """Libera la reserva IN_PROGRESS (nunca borra un resultado DONE)."""
        clave = self._clave(scope, key)  # Clave Redis
        try:  # Protegido
            crudo = await self._r.get(clave)  # Lee el valor
            if crudo is not None and json.loads(crudo).get("status") == _EN_CURSO:  # Solo si sigue "en curso"
                await self._r.delete(clave)  # Borra la reserva
        except RedisError as exc:  # Fallo de Redis
            logger.warning("redis_idempotencia_no_disponible", extra={"op": "liberar", "error": str(exc)[:200]})  # Aviso
        except (ValueError, AttributeError) as exc:  # Registro corrupto
            logger.warning("redis_idempotencia_registro_invalido", extra={"op": "liberar", "error": str(exc)[:200]})  # Aviso
