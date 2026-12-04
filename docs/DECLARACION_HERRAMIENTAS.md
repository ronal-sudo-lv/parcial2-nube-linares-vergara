# Declaración de uso de herramientas e IA generativa

**Proyecto:** TechCore Cloud — Segundo Parcial (35 %), Fundamentos de Arquitectura (Código 1419), Ciclo VIII
**Estudiante:** Ronal Adolfo Linares Vergara — **Docente:** Edgar Humberto Angel Millán
**Institución:** Politécnico Internacional I.E.S. — **Fecha:** 1 de diciembre de 2026

Yo, Ronal Adolfo Linares Vergara, declaro de forma expresa y verídica las herramientas que utilicé para desarrollar, probar, documentar y diagramar este proyecto, incluido el uso de inteligencia artificial generativa, conforme a la Sección 8 y al Anexo B del enunciado.

## 1. Entorno de desarrollo y ejecución

| Categoría | Herramienta | Uso en el proyecto |
|---|---|---|
| Sistema operativo | Ubuntu Linux | Entorno de desarrollo y ejecución local |
| Editor | Visual Studio Code | Edición de código y documentación |
| Contenedores | Docker y Docker Compose (v1.29.2) | `infra/docker-compose.yml`: PostgreSQL, Redis, Jaeger, Traefik y los tres servicios |
| Lenguaje y framework | Python 3 (3.13), FastAPI, Pydantic v2 / pydantic-settings | Servicios `pedidos`, `pagos` y `notificaciones-ops` |
| Acceso a datos | SQLAlchemy 2.0 asíncrono (asyncpg), PostgreSQL 16 | Un esquema por servicio (`infra/init-schemas.sql`) |
| Mensajería y caché | Redis 7 (Streams, `SET NX`) | Outbox → `stream:ordenes`, DLQ e idempotencia |
| Seguridad | PyJWT | Validación de JWT y RBAC |
| Resiliencia | `httpx`, `tenacity`, `pybreaker` | Timeouts, reintentos y Circuit Breaker |
| Observabilidad | OpenTelemetry, Jaeger | Trazas distribuidas con propagación W3C `traceparent` |
| Borde | Traefik | Único punto de entrada y enrutamiento |
| Pruebas | pytest, pytest-asyncio, fakeredis | Pruebas de RBAC, Outbox, idempotencia, ACL, Circuit Breaker y canales |

## 2. Herramientas de diagramación

- **Mermaid** (`.mmd`) y **PlantUML** (`.puml`): fuentes editables de texto, versionables en Git.
- **draw.io / diagrams.net** (`.drawio`): fuentes editables en XML.
- **Mermaid CLI** para exportar las imágenes PNG que se incrustan en el documento técnico.
- Los 5 diagramas (C4 nivel 1, C4 nivel 2, secuencia del flujo feliz, secuencia del flujo de falla y DER) están en `docs/diagramas/` en los tres formatos.

## 3. Uso de IA generativa

**Herramienta:** Claude (Anthropic), asistente de IA generativa, usado mediante Claude Code y el chat de Claude.

### 3.1 Tareas en las que se usó

| Tarea | Alcance del apoyo de la IA |
|---|---|
| Estructura de *boilerplate* y revisión de arranque | Revisión del código de los tres servicios y propuesta de correcciones de arranque: creación idempotente de esquemas/tablas con bloqueo asesor de PostgreSQL, URL de la pasarela en la red Docker (`PASARELA_BASE_URL`) y ruta OTLP `/v1/traces` hacia Jaeger |
| Robustez | Propuestas sobre manejo de errores (422/500 uniformes), cola de mensajes fallidos (DLQ) y reintento de pendientes en `notificaciones-ops`, claims `role`/`rol` y apagado limpio en `lifespan` |
| Revisión de pruebas | Lectura de las pruebas existentes y sugerencias de casos (RBAC, idempotencia, Circuit Breaker) |
| Validación de arquitectura | Contraste de la arquitectura con los patrones Outbox, idempotencia, ACL, Circuit Breaker y observabilidad |
| Documentación | Comentarios línea a línea en los archivos `app/*.py`, redacción técnica del documento del parcial, de la guía de verificación y del guion de sustentación |
| Diagramación | Borrador de las fuentes `.mmd`, `.puml` y `.drawio` a partir del código real |

### 3.2 Autoría, verificación y ajuste por el estudiante

- **Autoría propia:** la definición del dominio TechCore Cloud, los requerimientos, la elección del stack y de la descomposición en servicios, los ADR (`docs/04-adr/`), el modelo de datos, la estrategia de resiliencia y de seguridad, y los umbrales y supuestos numéricos del documento técnico.
- **Código:** el código propuesto por la IA no se aceptó sin revisión. Lo revisé, lo ajusté y respondo por él. Las modificaciones sugeridas por la IA no cambian la lógica funcional de los servicios, salvo las correcciones listadas en la sección 3.1 (arranque, errores y resiliencia).
- **Verificación realizada por mí:** levanté el sistema con Docker Compose y comprobé que los servicios arrancaron (`/health` de pedidos con `redis: true` y `db: true`; pagos y notificaciones en `ok`; mensajes de esquema verificado; sin errores `404` de exportación OTLP). La verificación con la suite de pruebas se ejecuta con `python -m pytest -q` en cada servicio.
- **Limitaciones que declaro:** la IA no ejecutó Docker ni `pytest` por sí misma en su entorno; las pruebas automáticas y la ejecución del sistema son mías. Las afirmaciones del documento técnico sobre elementos aún no implementados (por ejemplo `checkout-bff` y `catalogo-service`) están marcadas como diseño.
- **Responsabilidad:** asumo la responsabilidad plena por el contenido entregado y puedo explicar y sustentar cada decisión y cada archivo ante el docente. El uso de IA no sustituye mi autoría ni mi comprensión del trabajo.

### 3.3 Lo que no se hizo

- No se copió código de terceros sin atribución.
- No se enviaron secretos ni credenciales reales a la IA: el proyecto solo usa contraseñas de desarrollo local (`infra/.env.example`).

---

**Firma:** ______________________________

Ronal Adolfo Linares Vergara — Estudiante, Fundamentos de Arquitectura (1419), Ciclo VIII

---

## Sección lista para insertar en el documento técnico (PDF) — 1 página

> Copiar desde aquí como **Sección 10. Declaración de uso de herramientas e IA generativa**.

**10. Declaración de uso de herramientas e IA generativa**

Yo, **Ronal Adolfo Linares Vergara**, declaro que en este trabajo utilicé las herramientas siguientes, conforme a la Sección 8 y al Anexo B del enunciado.

| Herramienta | Uso |
|---|---|
| Ubuntu Linux, Visual Studio Code | Entorno de desarrollo |
| Docker / Docker Compose 1.29.2 | Ejecución de PostgreSQL 16, Redis 7, Jaeger, Traefik y los tres servicios |
| Python 3.13, FastAPI, Pydantic v2, SQLAlchemy, httpx, tenacity, pybreaker, PyJWT | Implementación de los servicios |
| OpenTelemetry y Jaeger | Trazas distribuidas (W3C `traceparent`) |
| pytest, pytest-asyncio, fakeredis | Pruebas automatizadas |
| Mermaid, PlantUML, draw.io | Diagramas fuente editables en `docs/diagramas/` |
| **Claude (Anthropic), IA generativa** | Revisión de arranque y robustez del código, comentarios línea a línea, revisión de pruebas, validación de arquitectura, borradores de diagramas y redacción técnica |

**Autoría propia.** Dominio, requerimientos, selección del stack, descomposición en servicios, ADR, modelo de datos, estrategia de resiliencia y seguridad, y supuestos y umbrales de los cálculos.

**Verificación.** Revisé y ajusté el código propuesto con IA, levanté el sistema con Docker Compose y respondo por todo lo entregado. La IA no sustituye mi autoría ni mi comprensión del trabajo. Las partes aún no implementadas (`checkout-bff`, `catalogo-service`) están marcadas como diseño.

Firma: ______________________________  Ronal Adolfo Linares Vergara — 1 de diciembre de 2026
