#### 2. `docs/01-contexto.md` (Entregable E1 — Parte 1: Contexto y C4 Nivel 1)

```markdown
# Contexto del Sistema y Alcance Arquitectónico

## 1. Propósito del Sistema
**TechCore Cloud** es una plataforma distribuida de comercio electrónico especializada en hardware, componentes de PC y estaciones de trabajo. Resuelve la venta minorista con control estricto de inventario concurrente, procesamiento tolerante a fallos de pagos, trazabilidad de órdenes y coordinación logística automatizada hacia tableros operativos (Trello) y comunicación directa con el cliente (WhatsApp).

## 2. Actores del Sistema
* **Cliente Comprador:** Explora el catálogo técnico (filtros por socket, chipset, gama, precio), arma su carrito, ejecuta el checkout, realiza el pago y recibe confirmaciones y enlaces de seguimiento en WhatsApp.
* **Administrador de Catálogo:** Gestiona productos, especificaciones técnicas, precios y niveles de stock inicial.
* **Técnico / Operador Logístico:** Gestiona el alistamiento, ensamble y despacho de pedidos desde el tablero operativo en **Trello**, donde cada orden pagada se convierte automáticamente en una tarjeta de trabajo.

## 3. Sistemas Externos (Integraciones)
* **Pasarela de Pagos Externa (Simulada vía ACL):** Procesa autorizaciones y reembolsos con soporte para latencias variables, errores transitorios y verificación de idempotencia.
* **Trello REST API (Gratuita):** Recibe eventos de órdenes confirmadas para crear y mover tarjetas en listas (`Pendiente de Alistamiento`, `En Ensamble/Empaque`, `Despachado`).
* **Canal WhatsApp (Webhook / Enlaces Click-to-Chat):** Canal de comunicación asíncrono para enviar resúmenes de orden, confirmaciones de pago y actualizaciones de estado al cliente.
* **Proveedor de Identidad (IdP / JWKS):** Emisor y validador de tokens JWT para autenticación y control de acceso basado en roles (`cliente`, `admin`, `operador`).

## 4. Diagrama de Contexto (C4 — Nivel 1)

```mermaid
C4Context
    title Diagrama de Contexto - TechCore Cloud

    Person(cliente, "Cliente Comprador", "Consulta catálogo, arma carrito, paga y recibe seguimiento.")
    Person(admin, "Administrador", "Administra productos, precios e inventario.")
    Person(operador, "Operador Logístico", "Gestiona alistamiento y despacho en Trello.")

    System(techcore, "TechCore Cloud", "Plataforma de e-commerce y gestión de órdenes basada en microservicios (FastAPI, PostgreSQL, Redis Streams).")

    System_Ext(pasarela, "Pasarela de Pagos", "Procesa cobros y reembolsos de forma idempotente.")
    System_Ext(trello, "Trello API", "Tablero Kanban gratuito para flujo operativo y despacho.")
    System_Ext(whatsapp, "WhatsApp Gateway / Enlaces", "Notificaciones y contacto directo con el cliente sobre su pedido.")

    Rel(cliente, techcore, "Navega catálogo, crea orden y paga", "HTTPS / JSON")
    Rel(admin, techcore, "Gestiona catálogo e inventario", "HTTPS / JWT")
    Rel(techcore, pasarela, "Solicita cobro / reembolso", "HTTPS / ACL")
    Rel(techcore, trello, "Crea tarjeta de pedido y sincroniza estado", "HTTPS / REST API")
    Rel(techcore, whatsapp, "Envía confirmación y link de seguimiento", "HTTPS / Webhook")
    Rel(operador, trello, "Actualiza estado de alistamiento", "Web / App")