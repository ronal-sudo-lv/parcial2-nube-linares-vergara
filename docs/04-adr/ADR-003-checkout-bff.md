# ADR-003: Backend for Frontend (`checkout-bff`) para orquestar el checkout

* **Estado:** Aceptado
* **Contexto:** El cliente no debe orquestar directamente múltiples llamadas secuenciales a inventario, órdenes y pagos desde el frontend/consumidor, ni exponer la lógica de coordinación interna.
* **Decisión:** Introducir `checkout-bff` en Python 3.13 + FastAPI como punto de orquestación del flujo de compra (`POST /checkout`), coordinando reserva de stock en `catalogo-service`, creación de orden en `pedidos-service` y cobro en `pagos-service`.
* **Consecuencias:**
  * **Positivas:** Contrato simple para el cliente, propagación uniforme de cabeceras de trazabilidad (`traceparent`) y centralización del manejo de errores parciales.
  * **Negativas / Trade-offs:** Añade un salto de red adicional en el camino crítico del checkout, mitigado con llamadas asíncronas (`httpx.AsyncClient`) y *timeouts* estrictos.