"""Circuit Breaker (pybreaker) utilizable desde código asyncio (mismo diseño que pagos-service).

`pybreaker.CircuitBreaker.call_async` depende de Tornado, así que aquí se usa la API
síncrona `call()` solo para REGISTRAR el resultado de cada intento (éxito/fallo) y
se consulta el estado antes de cada intento:

    permitir()            -> lanza CircuitBreakerError si el circuito está ABIERTO
                             (fallo inmediato, sin tocar la red: < 1 ms).
                             Si ya pasó reset_timeout, pasa a HALF-OPEN y deja
                             salir un intento de prueba.
    registrar_exito()     -> breaker.call(lambda: None)
    registrar_fallo(exc)  -> breaker.call(<función que lanza exc>)

Estados: CLOSED --(fail_max fallos consecutivos)--> OPEN --(reset_timeout)--> HALF-OPEN
         HALF-OPEN --éxito--> CLOSED ;  HALF-OPEN --fallo--> OPEN
"""

import logging  # Logs de cambios de estado
import math  # math.ceil para Retry-After
import time  # Reloj monotónico
from typing import Any  # Tipos

import pybreaker  # Implementación del Circuit Breaker

logger = logging.getLogger(__name__)  # Logger del módulo


class _Oyente(pybreaker.CircuitBreakerListener):  # Escucha las transiciones del breaker
    def __init__(self, dueno: "CircuitoAsync") -> None:  # Recibe el circuito dueño
        self._dueno = dueno  # Lo guarda

    def state_change(self, cb, old_state, new_state) -> None:  # noqa: ANN001  # Callback de pybreaker en cada cambio de estado
        nuevo = new_state.name  # Nombre del nuevo estado
        if nuevo == pybreaker.STATE_OPEN:  # Si se abrió
            self._dueno._abierto_en = time.monotonic()  # Marca el instante (para calcular Retry-After)
        self._dueno._transiciones += 1  # Cuenta la transición
        logger.warning(  # Deja constancia (nivel warning: es un evento operativo relevante)
            "circuit_breaker_cambio_estado",  # Evento
            extra={  # Contexto
                "circuito": cb.name,  # Nombre del circuito
                "estado_anterior": old_state.name if old_state else None,  # Estado previo
                "estado_nuevo": nuevo,  # Estado nuevo
            },  # Fin del contexto
        )  # Fin del log


class CircuitoAsync:  # Envoltorio asyncio del breaker
    def __init__(self, nombre: str, fail_max: int, reset_timeout_s: int) -> None:  # Parámetros del circuito
        self._reset_timeout_s = reset_timeout_s  # Segundos en OPEN antes de HALF-OPEN
        self._abierto_en: float | None = None  # Instante de apertura
        self._transiciones = 0  # Contador de transiciones
        self._exitos = 0  # Contador de éxitos
        self._fallos = 0  # Contador de fallos
        self._rechazos = 0  # Contador de rechazos por circuito abierto
        self._breaker = pybreaker.CircuitBreaker(  # Breaker subyacente
            fail_max=fail_max,  # Fallos consecutivos para abrir
            reset_timeout=reset_timeout_s,  # Tiempo de enfriamiento
            name=nombre,  # Nombre
            listeners=[_Oyente(self)],  # Oyente de transiciones
        )  # Fin de CircuitBreaker

    @property  # Se lee como atributo
    def estado(self) -> str:  # Estado actual
        return self._breaker.current_state  # 'closed' | 'open' | 'half-open'

    def retry_after_s(self) -> int:  # Segundos sugeridos para reintentar
        if self._abierto_en is None:  # Nunca se abrió
            return max(1, self._reset_timeout_s)  # Usa el tiempo de reset completo
        restante = self._reset_timeout_s - (time.monotonic() - self._abierto_en)  # Tiempo que falta
        return max(1, math.ceil(restante))  # Entero >= 1

    def permitir(self) -> None:  # Decide si se puede intentar la llamada
        """Lanza pybreaker.CircuitBreakerError si no se debe intentar la llamada."""
        if self._breaker.current_state == pybreaker.STATE_OPEN:  # Circuito abierto
            transcurrido = (  # Tiempo desde la apertura
                time.monotonic() - self._abierto_en if self._abierto_en is not None else None  # None si no hay marca
            )  # Fin del cálculo
            if transcurrido is not None and transcurrido >= self._reset_timeout_s:  # Ya pasó el enfriamiento
                self._breaker.half_open()  # permite un intento de prueba
                return  # Deja pasar
            self._rechazos += 1  # Cuenta el rechazo
            raise pybreaker.CircuitBreakerError("Circuito abierto: pasarela no disponible")  # Fail-fast

    def registrar_exito(self) -> None:  # Anota un intento exitoso
        self._exitos += 1  # Contador
        try:  # call() puede lanzar si el circuito se abrió entretanto
            self._breaker.call(lambda: None)  # Registra el éxito (cierra HALF-OPEN, reinicia el contador de fallos)
        except pybreaker.CircuitBreakerError:  # Circuito abierto
            # Un intento iniciado antes de abrirse el circuito terminó después: se ignora.
            pass  # Nada que hacer

    def registrar_fallo(self, exc: BaseException) -> None:  # Anota un intento fallido
        self._fallos += 1  # Contador

        def _fallar() -> None:  # Función que lanza el error original
            raise exc  # Hace que el breaker cuente el fallo

        try:  # call() relanza la excepción
            self._breaker.call(_fallar)  # Registra el fallo
        except Exception:  # noqa: BLE001  # Se captura todo: el fallo ya fue contabilizado
            # `call` relanza exc, o CircuitBreakerError cuando este fallo abre el circuito.
            # En ambos casos el fallo ya quedó contabilizado; el llamador conserva `exc`.
            pass  # El llamador relanza el error original

    def reiniciar(self) -> None:  # Fuerza el cierre del circuito
        self._breaker.close()  # Estado CLOSED
        self._abierto_en = None  # Borra la marca de apertura

    def instantanea(self) -> dict[str, Any]:  # Foto del estado y contadores (para /admin/pasarela)
        return {  # Diccionario serializable
            "estado": self.estado,  # Estado
            "fallos_consecutivos": self._breaker.fail_counter,  # Fallos seguidos
            "umbral_fallos": self._breaker.fail_max,  # Umbral de apertura
            "reset_timeout_s": self._reset_timeout_s,  # Tiempo de enfriamiento
            "retry_after_s": self.retry_after_s() if self.estado == pybreaker.STATE_OPEN else 0,  # Espera restante si está abierto
            "totales": {  # Contadores acumulados
                "exitos": self._exitos,  # Éxitos
                "fallos": self._fallos,  # Fallos
                "rechazados_por_circuito_abierto": self._rechazos,  # Rechazos fail-fast
                "transiciones": self._transiciones,  # Cambios de estado
            },  # Fin de totales
        }  # Fin del diccionario
