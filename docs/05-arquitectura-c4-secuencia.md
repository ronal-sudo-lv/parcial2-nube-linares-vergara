# Arquitectura de Contenedores (C4 Nivel 2) y Diagramas de Secuencia

## 1. Diagrama de Contenedores (C4 — Nivel 2)
Los microservicios se implementan en **Python 3.13 + FastAPI**, con persistencia aislada por servicio en **PostgreSQL**, apoyo en **Redis** (caché *Cache-Aside*, llaves de idempotencia y **Redis Streams** para eventos y *Transactional Outbox*) e instrumentación con **OpenTelemetry**.

```mermaid
C4Container
    title Diagrama de Contenedores - TechCore Cloud

    Person(cliente, "Cliente Comprador", "Navega, compra hardware y recibe seguimiento.")
    Person(admin, "Administrador", "Gestiona catálogo e inventario.")
    Person(operador, "Operador Logístico", "Gestiona alistamiento y despacho en Trello.")

    System_Boundary(techcore, "TechCore Cloud") {
        Container(bff, "checkout-bff", "Python 3.13 - FastAPI", "Orquesta carrito, reserva de inventario, creación de orden y coordinación de pago.")
        Container(catalogo, "catalogo-service", "Python 3.13 - FastAPI", "Gestiona productos de tecnología y stock con caché en Redis.")
        Container(pedidos, "pedidos-service", "Python 3.13 - FastAPI", "Administra órdenes, estados y tabla outbox_events en PostgreSQL.")
        Container(pagos, "pagos-service", "Python 3.13 - FastAPI", "Ejecuta cobros y reembolsos idempotentes con ACL y resiliencia.")
        Container(notif, "notificaciones-ops-service", "Python 3.13 - FastAPI Worker", "Consume Redis Streams, crea tarjetas en Trello y genera alertas WhatsApp.")

        ContainerDb(pg, "PostgreSQL", "Base Relacional por Servicio", "Almacena catálogos, órdenes, outbox_events, pagos e idempotencia.")
        ContainerDb(redis, "Redis", "In-Memory y Streams", "Caché de catálogo, llaves de idempotencia y Streams de eventos.")
    }

    System_Ext(pasarela, "Pasarela de Pagos", "API externa simulada vía ACL.")
    System_Ext(trello, "Trello REST API", "Tablero Kanban operativo gratuito.")
    System_Ext(whatsapp, "Canal WhatsApp", "Webhook o enlace de notificación al cliente.")

    Rel(cliente, bff, "Checkout y estado de orden", "HTTPS JSON JWT")
    Rel(cliente, catalogo, "Consulta catálogo de hardware", "HTTPS JSON")
    Rel(admin, catalogo, "Crea y actualiza productos y stock", "HTTPS JSON JWT")

    Rel(bff, catalogo, "Valida y reserva stock", "HTTP JSON traceparent")
    Rel(bff, pedidos, "Crea orden PENDIENTE_PAGO", "HTTP JSON traceparent")
    Rel(bff, pagos, "Solicita cobro con Idempotency-Key", "HTTP JSON traceparent")

    Rel(catalogo, pg, "Lee y escribe productos", "SQLAlchemy AsyncPG")
    Rel(catalogo, redis, "Cache-Aside e invalidación", "Redis Protocol")

    Rel(pedidos, pg, "Guarda orden y outbox_events ACID", "SQLAlchemy AsyncPG")
    Rel(pedidos, redis, "Publica eventos desde Outbox", "Redis Streams XADD")

    Rel(pagos, pg, "Registra pagos e idempotencia", "SQLAlchemy AsyncPG")
    Rel(pagos, redis, "Valida y guarda Idempotency-Key", "Redis Protocol")
    Rel(pagos, pasarela, "Autoriza cobro via ACL resiliente", "HTTPS JSON")

    Rel(notif, redis, "Consume eventos de órdenes", "Redis Streams XREADGROUP")
    Rel(notif, trello, "Crea tarjeta de pedido y lee estado", "HTTPS REST API")
    Rel(notif, whatsapp, "Envía resumen y seguimiento", "HTTPS Webhook")
    Rel(operador, trello, "Mueve tarjeta a Despachado", "Web App")
    Rel(notif, pedidos, "Actualiza estado logístico", "HTTP JSON")
    ```


## 2. Diagrama de Secuencia: Checkout, Pago Idempotente y Outbox
```mermaid
sequenceDiagram
    autonumber
    actor Cliente
    participant BFF as checkout-bff
    participant Cat as catalogo-service
    participant Ped as pedidos-service
    participant Pag as pagos-service
    participant PG as PostgreSQL
    participant Red as Redis / Streams
    participant Pas as Pasarela ACL

    Cliente->>BFF: POST /checkout (items, Idempotency-Key, JWT)
    BFF->>Cat: POST /stock/reserve (items)
    Cat-->>BFF: 200 OK (stock reservado)
    BFF->>Ped: POST /orders (items, total)
    Ped->>PG: BEGIN TX -> INSERT order (PENDIENTE_PAGO) + INSERT outbox_events -> COMMIT
    Ped-->>BFF: 201 Created (order_id)

    BFF->>Pag: POST /payments (order_id, monto, Idempotency-Key)
    Pag->>Red: SETNX idempotency:{key}
    alt Llave ya procesada
        Pag-->>BFF: 200/201 Respuesta previa cacheada
    else Primera ejecución
        Pag->>Pas: Cobrar (httpx timeout + tenacity + pybreaker)2. Diagrama de Secuencia: Checkout, Pago Idempotente y Outbox
        Pas-->>Pag: 200 Aprobado
        Pag->>PG: INSERT pago + actualizar estado orden
        Pag-->>BFF: 200 Pago Aprobado
    end

    Note over Ped,Red: Worker de Outbox lee outbox_events no publicados
    Ped->>PG: SELECT outbox_events WHERE published = false
    Ped->>Red: XADD stream:ordenes OrdenPagada (order_id, trace_id)
    Ped->>PG: UPDATE outbox_events SET published = true

    BFF-->>Cliente: 200 OK (orden confirmada + comprobante)
    ```

## 3. Diagrama de Secuencia: Sincronización Operativa con Trello y WhatsApp

```mermaid
sequenceDiagram
    autonumber
    participant Red as Redis Streams
    participant Notif as notificaciones-ops-service
    participant Trello as Trello REST API
    participant WA as Canal WhatsApp
    actor Operador
    participant Ped as pedidos-service

    Notif->>Red: XREADGROUP group-ops consumer-1 stream:ordenes
    Red-->>Notif: Evento OrdenPagada (order_id, hardware, cliente)
    Notif->>Trello: POST /1/cards (lista Pendiente de Alistamiento, detalle PC/componentes)
    Trello-->>Notif: 200 OK (card_id, url)
    Notif->>WA: Notificar confirmación de orden + enlace de seguimiento
    WA-->>Notif: 200 OK / Link generado

    Operador->>Trello: Mueve tarjeta a columna "Despachado"
    Trello-->>Notif: Webhook / consulta de cambio de columna
    Notif->>Ped: PATCH /orders/{order_id}/status (ENVIADO)
    Ped-->>Notif: 200 OK
    Notif->>WA: Enviar aviso de despacho al cliente ```