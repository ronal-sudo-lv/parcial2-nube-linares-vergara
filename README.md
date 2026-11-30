# TechCore Cloud - Fundamentos de Arquitectura (Parcial 2)

Sistema de microservicios desacoplados en Python 3.13 + FastAPI para gestion de ordenes, pagos idempotentes con Anti-Corruption Layer y notificaciones operativas mediante Redis Streams.

## Estructura del paquete
- Documento_Tecnico_P2_TechCore_Cloud.pdf: Documento tecnico completo (Anexo B) y declaracion de uso de herramientas.
- docs/: Fuentes de diagramas Mermaid (.mmd), imagenes exportadas y ADRs.
- evidencias/: Registros y capturas de ejecucion (docker compose ps, pytest, trazas con trace_id, logs JSON, circuit breaker y experimento de caos).
- infra/: Configuracion de docker-compose.yml para PostgreSQL, Redis, Jaeger y los microservicios.
- services/: Codigo fuente y pruebas (tests/) de pedidos-service, pagos-service y notificaciones-ops-service.

## Reproduccion y pruebas
1. Levantar servicios: cd infra && docker compose up -d --build
2. Verificar estado: docker compose ps y endpoints /health en :8002, :8003 y :8004
3. Ejecutar pruebas: cd services/pagos-service && python -m pytest -q
4. Apagar entorno: cd infra && docker compose down
