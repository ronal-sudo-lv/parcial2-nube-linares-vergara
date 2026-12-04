# Evidencias de ejecución (completar antes de empaquetar)

Guarda aquí las capturas o salidas de texto reales de tu ejecución. Nombres sugeridos:

| Archivo | Cómo obtenerlo |
|---|---|
| `01-docker-compose-ps.txt` | `cd infra && docker compose ps` (todos *healthy*) |
| `02-health.txt` | `curl -s localhost:8002/health; curl -s localhost:8003/health; curl -s localhost:8004/health` |
| `03-pytest-pedidos.txt`, `04-pytest-pagos.txt`, `05-pytest-notificaciones.txt` | `python -m pytest -q` en cada servicio |
| `06-idempotencia.txt` | Dos `POST /payments` con la misma `Idempotency-Key`: `201` y luego `200` + `Idempotent-Replay: true` |
| `07-circuit-breaker.txt` | Modo `FALLO_TRANSITORIO`, respuestas `503` y `circuito.estado = "open"` |
| `08-jaeger-traza.png` | Captura de una traza en `http://localhost:16686` (usa el `X-Trace-Id` de la respuesta) |
| `09-flujo-outbox-notificacion.txt` | Pasos 3 de `GUIA_VERIFICACION_Y_ENTREGA.md` con `XLEN stream:ordenes:dlq` en 0 |

No incluyas tokens ni contraseñas en las evidencias.
