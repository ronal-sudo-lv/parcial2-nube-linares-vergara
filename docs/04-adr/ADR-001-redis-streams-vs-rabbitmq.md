# ADR-001: Uso de Redis Streams frente a RabbitMQ para eventos y Outbox

* **Estado:** Aceptado
* **Contexto:** Se requiere publicar eventos de dominio (como `OrdenPagada`) y procesar tareas operativas de forma asíncrona, manteniendo un consumo bajo de memoria RAM en un entorno local de 8 GB y evitando levantar brokers pesados adicionales.
* **Decisión:** Utilizar **Redis Streams** (`XADD` / `XREADGROUP`) sobre la misma instancia de Redis empleada para caché e idempotencia, en lugar de desplegar RabbitMQ.
* **Consecuencias:**
  * **Positivas:** Menor huella de memoria en Docker Compose, un solo componente operativo para caché/idempotencia/streams y soporte nativo de *Consumer Groups*.
  * **Negativas / Trade-offs:** Menor riqueza de enrutamiento avanzado por *exchanges/bindings* que RabbitMQ, compensada con streams dedicados por dominio (`stream:ordenes`) y manejo explícito de reintentos/DLQ en el consumidor.