# pagos-service

Cobros y reembolsos idempotentes de TechCore Cloud. Esquema `pagos_schema`, Redis para llaves de
idempotencia, ACL resiliente hacia una pasarela de pagos simulada.

## Arquitectura interna

```
POST /payments ──► JWT/RBAC ──► PagoService
                                  │ 1. Redis  SET idemp:pago:{key} NX   (IN_PROGRESS | DONE | conflicto de hash)
                                  │ 2. PG     ¿existe la llave? ¿orden ya APROBADA?
                                  │ 3. ACL    PasarelaACL.cobrar()
                                  │             tenacity (3 intentos, backoff exp.)
                                  │               └─ pybreaker (5 fallos → OPEN, 30 s → HALF-OPEN)
                                  │                    └─ httpx.AsyncClient (conn 1 s / lectura 3 s)
                                  │ 4. PG     INSERT pago  (UNIQUE idempotency_key, UNIQUE parcial orden APROBADA)
                                  └ 5. Redis  DONE {status, body} EX 24 h
```

| Carpeta / archivo            | Responsabilidad |
|------------------------------|-----------------|
| `app/acl/puerto.py`          | Lenguaje del dominio (solicitudes, resultados, errores, `ModoPasarela`) |
| `app/acl/pasarela_http.py`   | **ACL**: traduce dominio ⇄ pasarela, timeouts, reintentos, breaker |
| `app/acl/circuito.py`        | Adaptador asyncio sobre `pybreaker` |
| `app/acl/simulador.py`       | Pasarela simulada (`NORMAL`, `LENTO`, `FALLO_TRANSITORIO`, `RECHAZO`) |
| `app/idempotency.py`         | Llaves de idempotencia en Redis (fail-open si Redis cae) |
| `app/service.py`             | Casos de uso: pago, reembolso, consultas |
| `app/repository.py`, `models.py`, `database.py` | Persistencia SQLAlchemy async |
| `app/security.py`            | JWT (HS256 dev / JWKS) y RBAC |
| `app/telemetry.py`, `logging_config.py` | OpenTelemetry + logs JSON con `trace_id` |

## Contrato

| Método y ruta | Roles | Respuestas |
|---|---|---|
| `POST /payments` (`Idempotency-Key` obligatoria) | cliente, admin | 201 aprobado · 200 repetición (`Idempotent-Replay: true`) · 402 rechazado · 409 en curso / orden ya pagada · 422 llave reutilizada con otro cuerpo · **503 degradado** (`Retry-After`) |
| `GET /payments/{id}`, `GET /payments?orden_id=` | cliente (solo suyos), admin, operador | 200 · 404 |
| `POST /payments/{id}/refunds` (`Idempotency-Key`) | admin | 201 · 402 (fallido) · 404 · 409 · 422 |
| `GET/PUT /admin/pasarela`, `POST /admin/pasarela/circuito/reiniciar` | admin | estado del simulador y del breaker |
| `GET /health`, `GET /health/ready` | — | liveness / readiness |
| `/pasarela-sim/v1/charges`, `/refunds` | — | **sistema externo simulado** |

Errores: `{"codigo": "...", "mensaje": "...", "detalle": {...}}`.
Una respuesta degradada (503) **no** registra ni cobra nada y **no** se cachea: el cliente reintenta con la misma llave.

## Ejecutar

```bash
cd infra && cp .env.example .env
docker compose up -d --build              # postgres, redis, jaeger, pagos-service
docker compose logs -f pagos-service      # logs JSON con trace_id
open http://localhost:8003/docs           # Swagger · Jaeger: http://localhost:16686
```

Si ya habías levantado el compose anterior (solo Postgres/Redis), recrea los volúmenes para que se
ejecute el nuevo `init-schemas.sql`: `docker compose down -v`.

## Demostración (sustentación)

```bash
CLIENTE=$(docker compose exec -T pagos-service python -m app.dev_token --sub ana --roles cliente)
ADMIN=$(docker compose exec -T pagos-service python -m app.dev_token --sub root --roles admin)
ORDEN=$(python3 -c 'import uuid;print(uuid.uuid4())')

# 1) RNF-03: tres reintentos, un solo cobro
for i in 1 2 3; do
  curl -s -o /dev/null -w "%{http_code}\n" -X POST localhost:8003/payments \
    -H "Authorization: Bearer $CLIENTE" -H "Idempotency-Key: demo-0001" -H "Content-Type: application/json" \
    -d "{\"orden_id\":\"$ORDEN\",\"monto_cop\":\"2500000.00\"}"      # 201, 200, 200
done

# 2) FALLO_TRANSITORIO: tenacity absorbe 2 fallos y aprueba
curl -s -X PUT localhost:8003/admin/pasarela -H "Authorization: Bearer $ADMIN" -H "Content-Type: application/json" \
  -d '{"modo":"FALLO_TRANSITORIO","fallos_transitorios":2}'

# 3) RNF-02: caída total -> se abre el circuito -> 503 inmediato con Retry-After
curl -s -X PUT localhost:8003/admin/pasarela -H "Authorization: Bearer $ADMIN" -H "Content-Type: application/json" \
  -d '{"modo":"FALLO_TRANSITORIO","fallos_transitorios":1000}'
# (dos cobros con llaves distintas abren el circuito; el tercero responde en milisegundos)
curl -s localhost:8003/admin/pasarela -H "Authorization: Bearer $ADMIN"   # estado: "open"

# 4) LENTO (timeout 3 s)  /  RECHAZO (402)
curl -s -X PUT localhost:8003/admin/pasarela -H "Authorization: Bearer $ADMIN" -H "Content-Type: application/json" -d '{"modo":"LENTO"}'
curl -s -X PUT localhost:8003/admin/pasarela -H "Authorization: Bearer $ADMIN" -H "Content-Type: application/json" -d '{"modo":"RECHAZO"}'
```

Cada respuesta incluye `X-Trace-Id`; búscalo en Jaeger para ver
`HTTP POST /payments → pagos.crear_pago → pagos.cobrar_pasarela → HTTP POST (httpx) → SQL/Redis`.

## Pruebas

```bash
python3.13 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Cubren: idempotencia (3 reintentos = 1 cobro, pérdida de Redis, Redis caído, llave con otro cuerpo,
petición en curso, orden ya pagada), respuesta degradada, reembolsos, RBAC (401/403/propiedad del recurso),
ACL (centavos, `Idempotency-Key` hacia la pasarela, reintentos, apertura del circuito y fallo rápido < 500 ms,
HALF-OPEN, rechazo 402 sin contar como fallo) y los 4 modos del simulador.

## Decisiones y límites conocidos

* **Un solo worker de uvicorn:** el simulador y el breaker guardan estado en memoria del proceso. Con varias
  réplicas, cada una tendría su propio breaker (válido) pero el modo del simulador no se compartiría.
* **Pago y base de datos:** pagos-service no escribe en `pedidos_schema` (Database-per-Service). El cambio de
  estado de la orden lo dispara el BFF/pedidos tras la respuesta del pago (ver `pedidos-service`).
* **Ventana residual:** dos `Idempotency-Key` distintas para la *misma orden* en el mismo instante podrían
  llegar ambas a la pasarela antes de que PostgreSQL rechace la segunda. Se detecta (`doble_cobro_detectado`,
  409) y el BFF usa una llave por checkout, por lo que no ocurre en el flujo normal.
* **Tablas:** se crean con `create_all` al arrancar (suficiente para el curso). Un entorno real usaría Alembic.
