"""Lógica de negocio de pagos: idempotencia (Redis + PostgreSQL) + cobro vía ACL.

Flujo de crear_pago:
  Redis SET NX  ->  PG por llave  ->  PG ¿orden ya pagada?  ->  pasarela (ACL)  ->  INSERT pago
  (UNIQUE llave / UNIQUE orden aprobada)  ->  Redis DONE.

La conexión a PostgreSQL NO se mantiene abierta durante la llamada a la pasarela
(puede tardar varios segundos con reintentos): se usan dos sesiones cortas.
"""

import hashlib  # SHA-256 del cuerpo de la petición
import json  # JSON canónico para el hash
import logging  # Logs de negocio
import uuid  # Ids nuevos
from collections.abc import Awaitable, Callable  # Tipos de la operación idempotente
from dataclasses import dataclass  # Clase de datos Resultado
from decimal import Decimal  # Dinero exacto
from typing import Any  # Tipos

from opentelemetry import trace  # Spans manuales de negocio
from sqlalchemy.exc import IntegrityError  # Violaciones UNIQUE/CHECK
from sqlalchemy.ext.asyncio import async_sessionmaker  # Fábrica de sesiones

from .acl.puerto import (  # Contrato con la pasarela
    PasarelaPort,  # Interfaz de pasarela
    SolicitudCobro,  # Petición de cobro
    SolicitudReembolso,  # Petición de reembolso
)  # Fin de imports del puerto
from .errors import (  # Errores de dominio
    IdempotencyConflictError,  # Llave reutilizada con otro cuerpo
    MontoReembolsoExcedidoError,  # Reembolso excede el saldo
    OperacionEnProcesoError,  # Operación idéntica en curso
    OrdenYaPagadaError,  # Orden ya pagada
    PagoNoEncontradoError,  # Pago inexistente
    PagoNoReembolsableError,  # Pago no reembolsable
)  # Fin de imports de errores
from .idempotency import IdempotencyStore, Inicio  # Idempotencia en Redis
from .models import Pago, Reembolso  # Modelos
from .repository import PagoRepository  # Acceso a datos
from .schemas import PagoCrear, PagoOut, ReembolsoCrear, ReembolsoOut  # Contratos
from .security import Principal  # Identidad del usuario

logger = logging.getLogger(__name__)  # Logger del módulo
tracer = trace.get_tracer("pagos-service")  # Tracer para spans manuales

_CENT = Decimal("0.01")  # Precisión de centavos


@dataclass(frozen=True)  # Inmutable
class Resultado:  # Resultado de una operación para el router
    status_code: int          # código de la ejecución ORIGINAL (201 / 402)
    body: dict[str, Any]  # Cuerpo JSON
    replay: bool = False  # ¿Es una repetición idempotente?

    @property  # Se lee como atributo
    def status_visible(self) -> int:  # Código que se muestra al cliente
        """Una repetición de un 201 se responde 200 (misma respuesta, sin crear nada)."""
        return 200 if (self.replay and self.status_code == 201) else self.status_code  # 201 repetido -> 200


def _hash(**campos: Any) -> str:  # Hash canónico de los campos de la petición
    canonico = json.dumps(campos, sort_keys=True, separators=(",", ":"), default=str)  # JSON estable (claves ordenadas, sin espacios)
    return hashlib.sha256(canonico.encode()).hexdigest()  # SHA-256 en hexadecimal


def _monto(valor: Decimal) -> str:  # Monto normalizado a texto con 2 decimales
    return format(valor.quantize(_CENT), "f")  # "2500000.00"


def _trace_id() -> str | None:  # Trace id del span activo
    ctx = trace.get_current_span().get_span_context()  # Contexto del span
    return format(ctx.trace_id, "032x") if ctx.is_valid else None  # 32 hex o None


class PagoService:  # Casos de uso de pagos
    def __init__(  # Inyección de dependencias
        self,  # Instancia
        session_factory: async_sessionmaker,  # Fábrica de sesiones
        idempotencia: IdempotencyStore,  # Almacén de idempotencia
        pasarela: PasarelaPort,  # Pasarela (ACL o doble de pruebas)
    ) -> None:  # Sin retorno
        self._sf = session_factory  # Guarda la fábrica
        self._idem = idempotencia  # Guarda el almacén
        self._pasarela = pasarela  # Guarda la pasarela

    # ------------------------------------------------------------------ pagos
    async def crear_pago(self, cmd: PagoCrear, key: str, principal: Principal) -> Resultado:  # Caso de uso: pagar una orden
        req_hash = _hash(orden_id=str(cmd.orden_id), monto=_monto(cmd.monto_cop), moneda=cmd.moneda)  # Huella del cuerpo
        with tracer.start_as_current_span("pagos.crear_pago") as span:  # Span de negocio
            span.set_attribute("pagos.orden_id", str(cmd.orden_id))  # Atributo: orden
            span.set_attribute("pagos.monto_cop", float(cmd.monto_cop))  # Atributo: monto
            resultado = await self._idempotente(  # Ejecuta con protección de idempotencia
                "pago", key, req_hash, lambda: self._cobrar(cmd, key, req_hash, principal)  # Scope, llave, hash y operación
            )  # Fin de _idempotente
            span.set_attribute("pagos.idempotent_replay", resultado.replay)  # Atributo: ¿repetición?
            span.set_attribute("http.response.status_code", resultado.status_visible)  # Atributo: código visible
            return resultado  # Resultado

    async def _cobrar(self, cmd: PagoCrear, key: str, req_hash: str, principal: Principal) -> Resultado:  # Cobro real (3 fases)
        # --- Fase 1: comprobaciones en PostgreSQL (sesión corta) ---
        async with self._sf() as session:  # Sesión corta
            repo = PagoRepository(session)  # Repositorio
            existente = await repo.obtener_por_key(key)  # respaldo si Redis perdió la llave
            if existente is not None:  # La llave ya se usó
                return self._replay_pago(existente, req_hash)  # Repite la respuesta (o conflicto si el cuerpo difiere)
            activo = await repo.obtener_aprobado_por_orden(cmd.orden_id)  # ¿Ya hay pago aprobado?
            if activo is not None:  # Orden ya pagada
                raise OrdenYaPagadaError(pago_id=str(activo.id))  # 409

        # --- Fase 2: cobro en la pasarela (ACL con timeout + retry + breaker) ---
        with tracer.start_as_current_span("pagos.cobrar_pasarela") as span:  # Span de la llamada externa
            resultado = await self._pasarela.cobrar(  # Cobra
                SolicitudCobro(  # Petición del dominio
                    referencia=key,  # La Idempotency-Key viaja a la pasarela
                    monto_cop=cmd.monto_cop,  # Monto
                    moneda=cmd.moneda,  # Moneda
                    descripcion=cmd.descripcion or f"Orden {cmd.orden_id}",  # Descripción
                )  # Fin de SolicitudCobro
            )  # Fin de cobrar
            span.set_attribute("pasarela.aprobado", resultado.aprobado)  # Atributo: ¿aprobado?

        pago = Pago(  # Entidad a persistir
            id=uuid.uuid4(),  # Id nuevo
            orden_id=cmd.orden_id,  # Orden
            usuario_id=principal.sub,  # Pagador
            idempotency_key=key,  # Llave
            request_hash=req_hash,  # Huella
            monto_cop=cmd.monto_cop,  # Monto
            moneda=cmd.moneda,  # Moneda
            modo_pasarela=resultado.modo or "NORMAL",  # Modo reportado
            estado="APROBADO" if resultado.aprobado else "RECHAZADO",  # Estado
            referencia_externa=resultado.referencia_externa,  # Id externo
            motivo_rechazo=resultado.motivo_rechazo,  # Motivo de rechazo
            trace_id=_trace_id(),  # Trace id
        )  # Fin de Pago

        # --- Fase 3: persistir (UNIQUE de PostgreSQL como última barrera) ---
        async with self._sf() as session:  # Sesión corta nueva
            repo = PagoRepository(session)  # Repositorio
            try:  # INSERT protegido
                await repo.agregar_pago(pago)  # INSERT inmediato
                await session.commit()  # Confirma
            except IntegrityError:  # Violó UNIQUE
                await session.rollback()  # Deshace
                existente = await repo.obtener_por_key(key)  # ¿Ganó otra petición con la misma llave?
                if existente is not None:  # carrera: otra petición con la misma llave ganó
                    return self._replay_pago(existente, req_hash)  # Repite su resultado
                if await repo.obtener_aprobado_por_orden(cmd.orden_id) is not None:  # ¿Otra llave ya cobró la orden?
                    logger.error(  # Evento grave: se cobró en la pasarela pero la orden ya estaba pagada
                        "doble_cobro_detectado",  # Evento
                        extra={"orden_id": str(cmd.orden_id), "idempotency_key": key,  # Contexto
                                "referencia_externa": resultado.referencia_externa},  # Id externo para conciliar
                    )  # Fin del log
                    raise OrdenYaPagadaError(orden_id=str(cmd.orden_id)) from None  # 409
                raise  # Otro error de integridad: se propaga

        logger.info(  # Log de negocio
            "pago_registrado",  # Evento
            extra={"pago_id": str(pago.id), "orden_id": str(pago.orden_id), "estado": pago.estado},  # Contexto
        )  # Fin del log
        return Resultado(  # Resultado original (no repetición)
            status_code=201 if pago.estado == "APROBADO" else 402,  # 201 aprobado / 402 rechazado
            body=PagoOut.model_validate(pago).model_dump(mode="json"),  # Cuerpo serializado
        )  # Fin de Resultado

    @staticmethod  # No usa self
    def _replay_pago(pago: Pago, req_hash: str) -> Resultado:  # Repite la respuesta de un pago existente
        if pago.request_hash != req_hash:  # Misma llave con otro cuerpo
            raise IdempotencyConflictError()  # 422
        return Resultado(  # Repetición
            status_code=402 if pago.estado == "RECHAZADO" else 201,  # Código original
            body=PagoOut.model_validate(pago).model_dump(mode="json"),  # Cuerpo
            replay=True,  # Marca de repetición
        )  # Fin de Resultado

    # ------------------------------------------------------------- reembolsos
    async def reembolsar(  # Caso de uso: reembolsar
        self, pago_id: uuid.UUID, cmd: ReembolsoCrear, key: str, principal: Principal  # Pago, cuerpo, llave y usuario
    ) -> Resultado:  # Resultado
        req_hash = _hash(  # Huella del cuerpo
            pago_id=str(pago_id),  # Pago
            monto=_monto(cmd.monto_cop) if cmd.monto_cop is not None else None,  # Monto o None (= saldo)
            motivo=cmd.motivo,  # Motivo
        )  # Fin de _hash
        with tracer.start_as_current_span("pagos.reembolsar") as span:  # Span de negocio
            span.set_attribute("pagos.pago_id", str(pago_id))  # Atributo: pago
            resultado = await self._idempotente(  # Ejecuta con idempotencia
                "reembolso", key, req_hash, lambda: self._reembolsar(pago_id, cmd, key, req_hash)  # Scope, llave, hash, operación
            )  # Fin de _idempotente
            span.set_attribute("pagos.idempotent_replay", resultado.replay)  # Atributo: ¿repetición?
            return resultado  # Resultado

    async def _reembolsar(self, pago_id: uuid.UUID, cmd: ReembolsoCrear, key: str, req_hash: str) -> Resultado:  # Reembolso real
        # Una sola transacción con SELECT ... FOR UPDATE sobre el pago: serializa reembolsos
        # concurrentes del mismo pago (evita reembolsar de más). Solo bloquea ese pago.
        async with self._sf() as session:  # Una sesión para toda la operación
            repo = PagoRepository(session)  # Repositorio

            previo = await repo.obtener_reembolso_por_key(key)  # ¿Llave ya usada?
            if previo is not None:  # Sí
                return self._replay_reembolso(previo, req_hash)  # Repite la respuesta

            pago = await repo.obtener_por_id(pago_id, para_actualizar=True)  # Pago bloqueado
            if pago is None:  # No existe
                raise PagoNoEncontradoError(pago_id=str(pago_id))  # 404
            if pago.estado != "APROBADO":  # Solo se reembolsan aprobados
                raise PagoNoReembolsableError(estado_actual=pago.estado)  # 409

            ya_reembolsado = await repo.total_reembolsado(pago_id)  # Suma de reembolsos completados
            restante = pago.monto_cop - ya_reembolsado  # Saldo reembolsable
            monto = cmd.monto_cop if cmd.monto_cop is not None else restante  # Monto pedido o todo el saldo
            if monto > restante or monto <= 0:  # Excede el saldo o no hay saldo
                raise MontoReembolsoExcedidoError(restante_cop=_monto(restante), solicitado_cop=_monto(monto))  # 422

            with tracer.start_as_current_span("pagos.reembolsar_pasarela"):  # Span de la llamada externa
                resultado = await self._pasarela.reembolsar(  # Reembolsa en la pasarela
                    SolicitudReembolso(  # Petición del dominio
                        referencia=key,  # Llave de idempotencia
                        referencia_pago_externa=pago.referencia_externa,  # Cobro original
                        monto_cop=monto,  # Monto
                        motivo=cmd.motivo,  # Motivo
                    )  # Fin de SolicitudReembolso
                )  # Fin de reembolsar

            reembolso = Reembolso(  # Entidad a persistir
                id=uuid.uuid4(),  # Id nuevo
                pago_id=pago_id,  # Pago
                idempotency_key=key,  # Llave
                request_hash=req_hash,  # Huella
                monto_cop=monto,  # Monto
                motivo=cmd.motivo,  # Motivo
                estado="COMPLETADO" if resultado.completado else "FALLIDO",  # Estado
                referencia_externa=resultado.referencia_externa,  # Id externo
                motivo_fallo=resultado.motivo_fallo,  # Motivo de fallo
                trace_id=_trace_id(),  # Trace id
            )  # Fin de Reembolso
            try:  # INSERT protegido
                await repo.agregar_reembolso(reembolso)  # INSERT inmediato
                if resultado.completado and ya_reembolsado + monto >= pago.monto_cop:  # Reembolso total acumulado
                    pago.estado = "REEMBOLSADO"  # El pago pasa a REEMBOLSADO
                await session.commit()  # Confirma reembolso y estado del pago
            except IntegrityError:  # Violó UNIQUE de llave
                await session.rollback()  # Deshace
                previo = await repo.obtener_reembolso_por_key(key)  # ¿Ganó otra petición?
                if previo is not None:  # Sí
                    return self._replay_reembolso(previo, req_hash)  # Repite su resultado
                raise  # Otro error de integridad

        logger.info(  # Log de negocio
            "reembolso_registrado",  # Evento
            extra={"pago_id": str(pago_id), "reembolso_id": str(reembolso.id), "estado": reembolso.estado},  # Contexto
        )  # Fin del log
        return Resultado(  # Resultado original
            status_code=201 if reembolso.estado == "COMPLETADO" else 402,  # 201 completado / 402 fallido
            body=ReembolsoOut.model_validate(reembolso).model_dump(mode="json"),  # Cuerpo
        )  # Fin de Resultado

    @staticmethod  # No usa self
    def _replay_reembolso(reembolso: Reembolso, req_hash: str) -> Resultado:  # Repite un reembolso existente
        if reembolso.request_hash != req_hash:  # Misma llave con otro cuerpo
            raise IdempotencyConflictError()  # 422
        return Resultado(  # Repetición
            status_code=201 if reembolso.estado == "COMPLETADO" else 402,  # Código original
            body=ReembolsoOut.model_validate(reembolso).model_dump(mode="json"),  # Cuerpo
            replay=True,  # Marca de repetición
        )  # Fin de Resultado

    # ------------------------------------------------------------- consultas
    async def obtener_pago(self, pago_id: uuid.UUID, principal: Principal) -> dict[str, Any]:  # Consulta un pago
        async with self._sf() as session:  # Sesión corta
            pago = await PagoRepository(session).obtener_por_id(pago_id)  # Busca
        # Un cliente solo ve sus pagos; para otros devuelve 404 (no revela existencia).
        if pago is None or (not principal.es_personal and pago.usuario_id != principal.sub):  # No existe o no es suyo
            raise PagoNoEncontradoError(pago_id=str(pago_id))  # 404
        return PagoOut.model_validate(pago).model_dump(mode="json")  # Pago serializado

    async def listar_por_orden(self, orden_id: uuid.UUID, principal: Principal) -> list[dict[str, Any]]:  # Lista pagos de una orden
        async with self._sf() as session:  # Sesión corta
            pagos = await PagoRepository(session).listar_por_orden(orden_id)  # Busca
        if not principal.es_personal:  # Un cliente
            pagos = [p for p in pagos if p.usuario_id == principal.sub]  # Solo los suyos
        return [PagoOut.model_validate(p).model_dump(mode="json") for p in pagos]  # Lista serializada

    # ------------------------------------------------------------ idempotencia
    async def _idempotente(  # Envoltorio de idempotencia sobre una operación
        self,  # Instancia
        scope: str,  # "pago" o "reembolso"
        key: str,  # Idempotency-Key
        req_hash: str,  # Huella del cuerpo
        operacion: Callable[[], Awaitable[Resultado]],  # Operación a ejecutar
    ) -> Resultado:  # Resultado
        inicio = await self._idem.comenzar(scope, key, req_hash)  # Reserva o consulta la llave
        if inicio.resultado is Inicio.CONFLICTO:  # Misma llave, otro cuerpo
            raise IdempotencyConflictError()  # 422
        if inicio.resultado is Inicio.EN_CURSO:  # Otra idéntica en curso
            raise OperacionEnProcesoError()  # 409 con Retry-After
        if inicio.resultado is Inicio.REPLAY:  # Ya terminó
            reg = inicio.registro  # Registro guardado
            assert reg is not None  # En REPLAY siempre hay registro
            return Resultado(reg.http_status, reg.body, replay=True)  # Devuelve lo guardado sin cobrar

        try:  # Ejecuta la operación
            resultado = await operacion()  # Cobro/reembolso real
        except BaseException:  # Cualquier fallo (incluye cancelación)
            # Error reintentable (pasarela caída, 409, etc.): libera la reserva para que el
            # cliente pueda reintentar con la MISMA llave. Los errores no se cachean.
            await self._idem.liberar(scope, key)  # Borra la reserva IN_PROGRESS
            raise  # Propaga el error original
        await self._idem.completar(scope, key, req_hash, resultado.status_code, resultado.body)  # Guarda el resultado final 24 h
        return resultado  # Devuelve el resultado
