# TechCore Cloud – Guía de verificación local y resumen de entrega (29-nov-2026)

## 1. Levantar todo

```bash
cd infra
docker-compose up -d --build          # postgres, redis, jaeger, pagos, pedidos, notificaciones
docker-compose ps                     # todos "Up (healthy)"
curl -s localhost:8002/health         # pedidos        -> {"status":"ok",...,"redis":true,"db":true}
curl -s localhost:8003/health         # pagos          -> {"status":"ok"}
curl -s localhost:8004/health         # notificaciones -> {"status":"ok",...,"redis":true}
```

Logs esperados al arrancar (`docker-compose logs <servicio>`):
`Esquema y tablas verificados` (pedidos) · `db_inicializada` + `otel_habilitado` (pagos) ·
`Grupo de consumidores verificado` (notificaciones) · sin `Failed to export spans ... 404`.

```bash
docker-compose logs | grep -iE "404|Failed to export|UndefinedTable|ConnectError"   # debe salir vacío
docker-compose exec postgres psql -U techcore -d techcore_db -c "\dt pedidos_schema.*" -c "\dt pagos_schema.*"
```

## 2. Tokens de desarrollo (mismo secreto/issuer/audience en los 3 servicios)

```bash
CLI=$(docker-compose exec -T pedidos-service python -m app.dev_token --sub cliente-1 --roles cliente)
ADM=$(docker-compose exec -T pedidos-service python -m app.dev_token --sub admin-1  --roles admin)
OPE=$(docker-compose exec -T pedidos-service python -m app.dev_token --sub ops-1    --roles operador)
```
(Los servicios aceptan los claims `roles`, `role` o `rol`.)

## 3. Flujo completo: pedido -> Outbox -> Redis Stream -> notificación

```bash
OID=$(curl -s -X POST localhost:8002/orders -H "Authorization: Bearer $CLI" -H 'Content-Type: application/json' \
  -d '{"items":[{"producto_id":"11111111-1111-1111-1111-111111111111","nombre_snapshot":"RTX 4070","cantidad":1,"precio_unitario_cop":"2500000.00"}]}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')
curl -s -X POST localhost:8002/outbox/flush -H "Authorization: Bearer $ADM"          # publica en stream:ordenes
curl -s -X PATCH localhost:8002/orders/$OID/status -H "Authorization: Bearer $ADM" -H 'Content-Type: application/json' -d '{"estado":"PAGADA"}'
curl -s -X POST localhost:8002/outbox/flush -H "Authorization: Bearer $ADM"
curl -s -X POST localhost:8004/stream/poll -H "Authorization: Bearer $OPE"            # {"procesados":N,...}
curl -s localhost:8004/notifications -H "Authorization: Bearer $OPE"                  # mensaje + wa_url https://wa.me/...
docker-compose exec redis redis-cli XLEN stream:ordenes:dlq                           # 0 = ningún mensaje descartado
```
Nota: el estado de la orden se cambia a mano con `PATCH` (no hay integración automática pagos -> pedidos en este repositorio).

## 4. Pagos: idempotencia, circuit breaker y pasarela

```bash
KEY=demo-$(date +%s)
B="{\"orden_id\":\"$OID\",\"monto_cop\":\"2500000.00\"}"
curl -si -X POST localhost:8003/payments -H "Authorization: Bearer $CLI" -H "Idempotency-Key: $KEY" -H 'Content-Type: application/json' -d "$B"   # 201
curl -si -X POST localhost:8003/payments -H "Authorization: Bearer $CLI" -H "Idempotency-Key: $KEY" -H 'Content-Type: application/json' -d "$B"   # 200 + Idempotent-Replay: true
curl -s "localhost:8003/payments?orden_id=$OID" -H "Authorization: Bearer $CLI"

# Circuit breaker: provocar caída total de la pasarela y observar la apertura
curl -s -X PUT localhost:8003/admin/pasarela -H "Authorization: Bearer $ADM" -H 'Content-Type: application/json' -d '{"modo":"FALLO_TRANSITORIO","fallos_transitorios":1000}'
# 2-3 POST /payments con Idempotency-Key distintas y orden_id nuevos -> 503 PASARELA_NO_DISPONIBLE (Retry-After)
curl -s localhost:8003/admin/pasarela -H "Authorization: Bearer $ADM"                # circuito.estado = "open"
curl -s -X PUT localhost:8003/admin/pasarela -H "Authorization: Bearer $ADM" -H 'Content-Type: application/json' -d '{"modo":"NORMAL"}'
curl -s -X POST localhost:8003/admin/pasarela/circuito/reiniciar -H "Authorization: Bearer $ADM"
```

## 5. Trazas en Jaeger

Abrir <http://localhost:16686> -> servicios `pedidos-service`, `pagos-service`, `notificaciones-ops-service`.
La cabecera `X-Trace-Id` de las respuestas corresponde al trace id visible en Jaeger.

## 6. Pruebas automáticas (por servicio)

```bash
cd services/<servicio> && pip install -r requirements-dev.txt && pytest -q
```

## 7. Resumen de cambios por fase

| Fase | Servicio | Cambios clave |
|---|---|---|
| 1 | infra | `PASARELA_BASE_URL` y `PAGOS_URL` correctos en la red Docker; pedidos y notificaciones sin `profiles`; `OUTBOX_STREAM` |
| 1 | pedidos | Creación idempotente de esquema/tablas con advisory lock; OTLP `/v1/traces`; Outbox con `SKIP LOCKED`; PATCH con bloqueo de fila y sin eventos duplicados; 422 en vez de 500 por decimales; JWT `role`/`rol`; apagado limpio; `/health` con `db` |
| 2 | pagos | Default de `PASARELA_BASE_URL` = `http://pagos-service:8002/pasarela-sim/v1`; `init_db` sin `CREATE SCHEMA` innecesario y con lock; OTLP sin duplicar ruta; registros corruptos en Redis no dan 500; errores 422/500 con formato uniforme; roles robustos |
| 3 | notificaciones | OTLP `/v1/traces` (nuevo `telemetry.py`); mensajes venenosos y fallos persistentes a la DLQ (antes un mensaje malo dejaba el resto del lote sin procesar para siempre); reintento automático de pendientes; Circuit Breaker de Trello compatible con asyncio (`call_async` exige Tornado); errores de Trello sin key/token en logs; historial acotado; lock worker/endpoint; grupo creado al arrancar; cierre limpio con timeout |

## 8. Pendientes conocidos

- `notificaciones-ops-service` guarda su historial en memoria (se pierde al reiniciar). `notificaciones_schema` existe pero el servicio no usa PostgreSQL.
- Rutas `/pasarela-sim/v1` del simulador sin autenticación (decisión de diseño: sistema externo ficticio).
- `STREAM_CONSUMER_GROUP` del compose no se mapea: el grupo real es `cg-notificaciones-ops` (cambiarlo en vivo releería todo el stream).
- Ejecutar `pytest` de los tres servicios y `docker-compose up` antes de entregar: las verificaciones de este trabajo se hicieron sin Docker ni dependencias instaladas.
