import logging  # logging: trazas de tarjetas simuladas
import httpx  # httpx: cliente HTTP async para la API de Trello
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential  # Reintentos con backoff

from app.circuito import CircuitoAsync  # Circuit Breaker compatible con asyncio (call_async de pybreaker exige Tornado)
from app.config import Settings  # Configuración de Trello

logger = logging.getLogger(__name__)  # Logger del módulo
trello_circuito = CircuitoAsync("trello", 5, 30)  # Se abre tras 5 fallos de infraestructura seguidos; prueba de nuevo a los 30 s


class TrelloError(Exception):  # Error de Trello SIN la URL (la URL lleva key y token en la query)
    """Respuesta de error de Trello sin datos sensibles."""


class TrelloAdapter:  # Adaptador hacia Trello (real o simulado)
    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:  # Dependencias
        self._settings = settings  # Configuración
        self._client = http_client  # Cliente HTTP inyectado (tests) o None = uno por llamada

    @retry(  # Reintenta solo errores de red/timeout, no respuestas HTTP de negocio
        reraise=True,  # Relanza el último error original
        stop=stop_after_attempt(3),  # Máximo 3 intentos
        wait=wait_exponential(multiplier=0.2, min=0.2, max=2.0),  # Backoff exponencial entre 0,2 y 2 s
        retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException)),  # Solo red y timeouts
    )  # Fin del decorador
    async def _post_card(self, list_id: str, name: str, desc: str) -> str:  # Crea una tarjeta; devuelve su id
        def _sync_stub():  # Genera un id simulado
            return f"sim-card-{name[:18].replace(' ', '-').lower()}"  # Id derivado del nombre

        if not self._settings.trello_enabled or not self._settings.trello_api_key or not self._settings.trello_token:  # Modo simulado
            card_id = _sync_stub()  # No hay red: id simulado
            logger.info(  # Deja constancia
                "Tarjeta operativa simulada en Trello",  # Mensaje
                extra={"extra_fields": {"list_id": list_id, "card_id": card_id}},  # Contexto
            )  # Fin del log
            return card_id  # Devuelve el id simulado

        owns_client = self._client is None  # ¿Creamos el cliente aquí? Entonces lo cerramos
        client = self._client or httpx.AsyncClient(timeout=5.0)  # Cliente inyectado o uno nuevo con timeout de 5 s
        try:  # Garantiza el cierre del cliente
            trello_circuito.permitir()  # CircuitBreakerError si el circuito está abierto (fail-fast, sin tocar la red)
            try:  # Llamada real
                resp = await client.post(  # POST a la API de Trello
                    "https://api.trello.com/1/cards",  # Endpoint de creación de tarjetas
                    params={  # Parámetros de query (Trello los exige así)
                        "key": self._settings.trello_api_key,  # API key
                        "token": self._settings.trello_token,  # Token
                        "idList": list_id,  # Lista destino
                        "name": name,  # Título de la tarjeta
                        "desc": desc,  # Descripción
                    },  # Fin de params
                )  # Fin del POST
                resp.raise_for_status()  # Lanza HTTPStatusError si el código es 4xx/5xx
            except httpx.HTTPStatusError as exc:  # Trello respondió con error
                codigo = exc.response.status_code  # Código HTTP
                if codigo >= 500 or codigo == 429:  # Fallo temporal del servidor
                    trello_circuito.registrar_fallo(exc)  # Cuenta para abrir el circuito
                else:  # 4xx: Trello está vivo, el problema es de configuración
                    trello_circuito.registrar_exito()  # No cuenta como caída
                raise TrelloError(f"Trello respondió HTTP {codigo}") from None  # Se oculta la URL original: contiene key y token
            except (httpx.TransportError, httpx.TimeoutException) as exc:  # Red caída o timeout
                trello_circuito.registrar_fallo(exc)  # Cuenta para abrir el circuito
                raise  # tenacity decide si reintenta
            trello_circuito.registrar_exito()  # Trello respondió bien
            return resp.json().get("id", "trello-card")  # Id real de la tarjeta
        finally:  # Siempre
            if owns_client:  # Solo si lo creamos nosotros
                await client.aclose()  # Libera conexiones

    async def sincronizar_orden(self, event_type: str, payload: dict) -> str | None:  # Evento de orden -> tarjeta (si aplica)
        order_id = str(payload.get("order_id", ""))  # Id de la orden
        estado = str(payload.get("estado", ""))  # Estado
        total = str(payload.get("total_cop", ""))  # Total como texto
        usuario = str(payload.get("usuario_id", ""))  # Cliente

        if event_type in {"OrdenPagada", "OrdenEnAlistamiento"}:  # Pasa a alistamiento
            list_id = self._settings.trello_list_alistamiento_id or "lista-alistamiento"  # Lista configurada o por defecto
            return await self._post_card(  # Crea la tarjeta
                list_id=list_id,  # Lista destino
                name=f"[{estado}] Orden {order_id[:8]} - ${total} COP",  # Título
                desc=f"Orden: {order_id}\nCliente: {usuario}\nEstado: {estado}\nTotal COP: {total}",  # Descripción
            )  # Fin de _post_card
        if event_type == "OrdenEnviada":  # Despachada
            list_id = self._settings.trello_list_enviada_id or "lista-despacho"  # Lista configurada o por defecto
            return await self._post_card(  # Crea la tarjeta
                list_id=list_id,  # Lista destino
                name=f"[ENVIADA] Orden {order_id[:8]}",  # Título
                desc=f"Orden despachada: {order_id}\nCliente: {usuario}",  # Descripción
            )  # Fin de _post_card
        return None  # Otros eventos no generan tarjeta
