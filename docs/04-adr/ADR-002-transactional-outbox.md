
# ADR-002: Patrón Transactional Outbox para publicación confiable de eventos

* **Estado:** Aceptado
* **Contexto:** Si `pedidos-service` guarda una orden en PostgreSQL y luego publica un evento en Redis Streams en dos pasos separados, un fallo entre ambos dejaría el sistema inconsistente (orden guardada sin notificar a Trello/WhatsApp o evento publicado sin orden).
* **Decisión:** Registrar el evento en la tabla `outbox_events` (`published = false`) dentro de la **misma transacción ACID** que crea o actualiza la orden en PostgreSQL, y usar un worker que publica hacia Redis Streams y marca `published = true`.
* **Consecuencias:**
  * **Positivas:** Atomicidad entre estado de negocio y evento emitido; cero pérdida de eventos ante caídas del broker o del consumidor.
  * **Negativas / Trade-offs:** Ligera latencia adicional de publicación según el intervalo del worker y necesidad de hacer idempotentes a los consumidores (`notificaciones-ops-service`).