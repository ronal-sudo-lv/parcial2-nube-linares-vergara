# Modelo de Datos (Database-per-Service en PostgreSQL y Redis)

Cada microservicio posee su propio esquema o base lógica para evitar acoplamiento de datos y garantizar independencia de despliegue.

## 1. `catalogo-service`
* **`productos`:** `id` (UUID/PK), `sku` (VARCHAR único), `nombre` (VARCHAR), `categoria` (`CPU`, `GPU`, `RAM`, `SSD`, `PERIFERICO`, `PC_ARMADO`), `especificaciones` (JSONB con socket, TDP y frecuencia), `precio_cop` (NUMERIC), `stock_disponible` (INT), `stock_reservado` (INT), `actualizado_en` (TIMESTAMPTZ).
* **Redis:** `cache:producto:{id}` y `cache:catalogo:lista` (TTL de 60 a 300 s, invalidados al crear, editar o reservar stock).

## 2. `pedidos-service`
* **`ordenes`:** `id` (UUID/PK), `usuario_id` (VARCHAR), `estado` (`PENDIENTE_PAGO`, `PAGADA`, `EN_ALISTAMIENTO`, `ENVIADA`, `CANCELADA`), `total_cop` (NUMERIC), `trello_card_id` (VARCHAR nullable), `creada_en` (TIMESTAMPTZ), `actualizada_en` (TIMESTAMPTZ).
* **`orden_items`:** `id` (UUID/PK), `orden_id` (UUID/FK a `ordenes.id`), `producto_id` (UUID), `nombre_snapshot` (VARCHAR), `cantidad` (INT), `precio_unitario_cop` (NUMERIC).
* **`outbox_events`:** `id` (UUID/PK), `aggregate_id` (UUID), `event_type` (VARCHAR con `OrdenCreada`, `OrdenPagada`, `OrdenEnviada`), `payload` (JSONB), `published` (BOOLEAN default `false`), `created_at` (TIMESTAMPTZ), `published_at` (TIMESTAMPTZ nullable).
* **Redis Streams:** `stream:ordenes` con *Consumer Group* `ops-group`.

## 3. `pagos-service`
* **`pagos`:** `id` (UUID/PK), `orden_id` (UUID), `idempotency_key` (VARCHAR único), `monto_cop` (NUMERIC), `moneda` (VARCHAR default `COP`), `modo_pasarela` (VARCHAR con `NORMAL`, `LENTO`, `FALLO_TRANSITORIO`, `RECHAZO`), `estado` (`APROBADO`, `RECHAZADO`, `REEMBOLSADO`), `referencia_externa` (VARCHAR), `creado_en` (TIMESTAMPTZ).
* **`reembolsos`:** `id` (UUID/PK), `pago_id` (UUID/FK a `pagos.id`), `idempotency_key` (VARCHAR único), `monto_cop` (NUMERIC), `motivo` (VARCHAR), `estado` (`COMPLETADO`, `FALLIDO`), `creado_en` (TIMESTAMPTZ).
* **Redis:** `idemp:pago:{key}` (almacena respuesta serializada y estado con TTL de 24 h).

## 4. `notificaciones-ops-service`
* **`entregas_operativas`:** `id` (UUID/PK), `orden_id` (UUID único), `trello_card_id` (VARCHAR), `trello_url` (TEXT), `estado_trello` (VARCHAR), `whatsapp_notificado` (BOOLEAN), `ultimo_evento_id` (VARCHAR), `actualizado_en` (TIMESTAMPTZ).