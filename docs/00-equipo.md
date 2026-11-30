# Ficha del Proyecto e Integrante — Proyecto Integrador

## 1. Información General
* **Asignatura:** Fundamentos de Arquitectura de Software (1419)
* **Nombre del Proyecto:** TechCore Cloud — Plataforma de E-Commerce y Gestión Logística de Hardware
* **Dominio Seleccionado:** Opción A — Tecnología (Computadores, componentes, periféricos y ensambles a medida)
* **Modalidad de Ejecución:** Individual

## 2. Integrante y Roles Asumidos
* **Estudiante:** Ronal Adolfo Linares Vergara
* **Rol Arquitectónico y Técnico:** Arquitecto de Software, Desarrollador Backend/Full-Stack y DevOps
* **Responsabilidades:**
  * Definición de vistas arquitectónicas (C4), atributos de calidad y registros de decisión (ADRs).
  * Diseño e implementación de microservicios en Python 3.13 + FastAPI.
  * Implementación de persistencia híbrida (PostgreSQL + Redis / Redis Streams), patrones de resiliencia (`tenacity`, `pybreaker`) y seguridad (JWT/JWKS).
  * Integración de adaptadores externos (Pasarela de Pagos simulada, API REST de Trello para despacho operativo y canal de notificación WhatsApp).
  * Contenerización multi-stage con Docker Compose, observabilidad con OpenTelemetry y pruebas automatizadas.

## 3. Estructura del Repositorio
```text
techcore-cloud/
├── docs/
│   ├── 00-equipo.md
│   ├── 01-contexto.md
│   ├── 02-casos-de-uso.md
│   ├── 03-rnf.md
│   └── 04-adr/
├── services/
│   ├── catalogo-service/
│   ├── checkout-bff/
│   ├── pedidos-service/
│   ├── pagos-service/
│   └── notificaciones-ops-service/   # Integración Trello API + WhatsApp
├── infra/
│   └── docker-compose.yml
└── README.md