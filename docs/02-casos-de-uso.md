
#### 3. `docs/02-casos-de-uso.md` (Entregable E1 — Parte 2: Casos de Uso Principales)

```markdown
# Especificación de Casos de Uso Principales

| ID | Caso de Uso | Actor Principal | Flujo y Comportamiento Arquitectónico |
|---|---|---|---|
| **CU-01** | **Consultar Catálogo Técnico** | Cliente Comprador | Consulta productos por categoría/especificaciones. El servicio consulta primero caché en **Redis** (Cache-Aside) antes de ir a **PostgreSQL**. |
| **CU-02** | **Gestionar Productos e Inventario** | Administrador | Crea o actualiza componentes y stock. Invalida la caché en Redis y publica evento `InventarioActualizado` en **Redis Streams**. |
| **CU-03** | **Ejecutar Checkout y Reserva de Stock** | Cliente Comprador | `checkout-bff` orquesta la validación de precios, reserva atómica de inventario (evitando sobreventa) y creación de orden en estado `PENDIENTE_PAGO`. |
| **CU-04** | **Procesar Pago Idempotente** | Cliente Comprador | `pagos-service` recibe `Idempotency-Key`, invoca la pasarela mediante un **Anti-Corruption Layer (ACL)** protegido con `timeout`, `retry` (`tenacity`) y `Circuit Breaker` (`pybreaker`). |
| **CU-05** | **Publicar Evento de Orden Pagada (Outbox)** | Sistema (Interno) | Al confirmarse el pago, se guarda el estado y el evento `OrdenPagada` en la tabla `outbox_events` dentro de la misma transacción ACID en PostgreSQL, publicándose luego en **Redis Streams**. |
| **CU-06** | **Sincronizar Orden con Trello y WhatsApp** | Sistema / Operador | `notificaciones-ops-service` consume `OrdenPagada` desde Redis Streams, crea una tarjeta en **Trello API** con el detalle del hardware y genera la notificación/enlace de confirmación para **WhatsApp**. |
| **CU-07** | **Actualizar Estado Logístico desde Trello** | Operador Logístico | Al mover la tarjeta en Trello a `Despachado`, un webhook actualiza la orden en `pedidos-service` a `ENVIADO` y notifica al cliente. |