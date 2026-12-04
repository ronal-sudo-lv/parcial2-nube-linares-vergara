# Guion de sustentación técnica — TechCore Cloud (Parcial 2)

Cada respuesta está pensada para decirse en 30–60 segundos y apunta a archivo y línea reales. Las líneas corresponden al árbol de este repositorio; antes de sustentar, confírmalas con `grep -n "<texto>" <archivo>` por si tu copia difiere.

## 0. Apertura (60 s)

> "TechCore Cloud vende hardware de precio alto. Los tres errores caros son: **cobrar dos veces**, **perder una orden pagada** y **caerse cuando la pasarela falla**. Cada servicio tiene su esquema en PostgreSQL. Los eventos viajan por Outbox y Redis Streams. El cobro es idempotente detrás de un ACL con timeout, reintentos y Circuit Breaker. Todo se traza con OpenTelemetry en Jaeger y se protege con JWT y roles."

Muestra primero `docs/diagramas/png/c4-nivel2-contenedores.png`, luego los dos diagramas de secuencia.

## 1. Transactional Outbox — `pedidos-service/app/outbox_worker.py`

**¿Qué problema resuelve?** Guardar la orden en PostgreSQL y publicar el evento en Redis son dos sistemas distintos. Si falla uno entre ambos, hay una orden sin aviso o un aviso sin orden.

**¿Cómo lo resolviste?**
- La orden, sus líneas y el evento se guardan en **un único commit**: `main.py` líneas 175–193 (`OutboxEvent(...)`, `session.add(...)`, `await session.commit()`).
- Un worker lee los eventos con `published = false` y los publica: `outbox_worker.py` líneas 24–33 (consulta con `.with_for_update(skip_locked=True)` en la 30), `xadd` en la 49, marca `published = True` en las 50–52 y confirma en la 63.
- El worker corre cada 1 s con lotes de 50 (`config.py` líneas 19–20) y se detiene limpiamente con un `asyncio.Event` (`outbox_worker.py` 67–91).

**¿Para qué `SKIP LOCKED`?** Pueden correr a la vez el worker y el endpoint `POST /outbox/flush` (`main.py` línea 274). `SKIP LOCKED` hace que cada uno tome filas distintas, sin esperar ni publicar el mismo evento dos veces.

**¿Y si Redis falla?** `outbox_worker.py` 54–59: se guarda `error_detail`, el evento queda `published = false` y se reintenta en el siguiente ciclo. No se pierde nada.

**¿Es *exactly-once*?** No. Es **al menos una vez**: si el proceso muere después del `XADD` y antes del commit, el evento se publicará de nuevo. Por eso el consumidor es idempotente: `consumer.py` línea 83 no duplica un `message_id` ya guardado.

**¿Por qué no 2PC?** PostgreSQL y Redis no comparten un coordinador transaccional; el Outbox obtiene la misma garantía con una sola transacción local (ADR-002, `docs/04-adr/`).

**Cambio de estado:** `PATCH /orders/{id}/status` bloquea la fila (`main.py` 222), valida la máquina de estados (`models.py` `TRANSICIONES_PERMITIDAS`) y guarda orden + evento en un commit (269). Si el estado no cambia, no emite evento.

**Prueba:** `pedidos-service/tests/test_ordenes_y_outbox.py::test_crear_orden_guarda_outbox_y_worker_publica_a_redis_stream`.

## 2. Idempotencia y Anti-Corruption Layer — `pagos-service`

**¿Cómo evitas el doble cobro? Dos capas:**
1. **Redis, primera defensa** (`idempotency.py`): `comenzar` (líneas 63–88) hace `SET idemp:pago:<llave> IN_PROGRESS NX EX 60` (línea 68). Resultados (`Inicio`, 33–37): `NUEVA` (ejecuta), `REPLAY` (devuelve la respuesta guardada), `EN_CURSO` (otra petición idéntica en vuelo → 409 + `Retry-After`) y `CONFLICTO` (misma llave con otro cuerpo → 422). `completar` (90–100) guarda el resultado 24 h; `liberar` (102–112) borra solo reservas `IN_PROGRESS`, nunca un resultado `DONE`.
2. **PostgreSQL, última barrera** (`models.py` 68–75): `UNIQUE(idempotency_key)` y un **índice único parcial** `uq_pagos_orden_aprobado` (`orden_id` donde `estado='APROBADO'`). Si dos peticiones compiten, `service.py` 143–154 captura el `IntegrityError`: si ganó la misma llave, repite su resultado; si otra llave ya cobró la orden, responde 409 y registra `doble_cobro_detectado` (línea 150) para conciliar.

**¿Y si Redis se cae?** `idempotency.py` 83–88: *fail-open*. El servicio sigue y manda la restricción UNIQUE de PostgreSQL, además de la llave que se reenvía a la pasarela. Prueba: `test_idempotencia_sobrevive_a_perdida_de_redis` y `test_funciona_sin_redis_y_sigue_siendo_idempotente`.

**¿Cómo lo muestras en vivo?** El mismo `POST /payments` con la misma `Idempotency-Key`: primer `201`, segundo `200` con `Idempotent-Replay: true` (`routers/pagos.py` 22–24). Prueba: `test_tres_reintentos_cobran_una_sola_vez`.

**¿Qué es el ACL y por qué existe?**
- `acl/puerto.py` define el **puerto** `PasarelaPort` (líneas 75–84) con tipos del dominio (`SolicitudCobro`, `ResultadoCobro`). Nada del vocabulario de la pasarela (centavos, códigos HTTP) entra al dominio.
- `acl/pasarela_http.py` es el **adaptador** `PasarelaACL` (línea 56): convierte pesos a centavos (52), traduce errores a `PasarelaTransitoriaError`, `PasarelaErrorPermanente` y `PasarelaNoDisponibleError` (`puerto.py` 53–72) y envía la `Idempotency-Key` a la pasarela (`_enviar`, 168 en adelante).
- Hay un simulador con modos `NORMAL`, `LENTO`, `FALLO_TRANSITORIO` y `RECHAZO` (`acl/simulador.py`) para probar la resiliencia sin un tercero real. Cambiar de proveedor no toca el dominio (ADR-004).

**Timeouts y reintentos:** cliente `httpx` aislado para la pasarela con conexión 1 s, lectura 3 s, escritura 2 s, pool 1 s y 50 conexiones (`pasarela_http.py` 66–72). Reintentos con `tenacity` (`_ejecutar`, 134–156): 3 intentos, espera exponencial 0,2 s → 0,4 s, solo errores transitorios; un 4xx no se reintenta. Es seguro reintentar porque cada intento lleva la misma `Idempotency-Key`.

## 3. RBAC y JWT — `security.py`

**¿Cómo validas el token?** (`pedidos-service/app/security.py`)
- `decode_token` (32–49): el **algoritmo viene de la configuración**, no del token (`algorithms=[settings.jwt_algorithm]`), así que `alg: none` se rechaza. Exige `exp`, valida `iss` y `aud` y tolera 10 s de reloj. Con JWKS usa RS256 y la clave por `kid` (44–47).
- `get_current_actor` (79–92): sin token o token inválido → **401**.
- `extract_actor_from_claims` (52–76): lee los roles de `roles`, `role` o `rol`, los normaliza a minúsculas y descarta los desconocidos (`VALID_ROLES`, línea 14).
- **403** cuando el token es válido pero el rol no alcanza (`actor.has_role(...)` en los handlers, por ejemplo `/stream/poll`).
- `pagos-service/app/security.py`: `extraer_roles` (42), `VerificadorJWT` (54; lista blanca de algoritmos en 75, `exp` y `sub` obligatorios en 79) y la dependencia `requiere_roles(...)` (110), que devuelve 403 `ROL_INSUFICIENTE` y deja un log de auditoría `rbac_denegado`.

**¿Y el acceso a recursos ajenos (BOLA)?** El propietario sale del `sub` del token, no del cuerpo. En pagos, un cliente que consulta el pago de otro recibe **404** (no se revela que existe). Pruebas: `test_cliente_solo_ve_sus_pagos_staff_ve_todos` y `test_cliente_no_puede_ver_orden_de_otro_ni_cambiar_estado`.

**Pruebas de RBAC:** `test_sin_token_401`, `test_token_invalido_y_expirado_401`, `test_operador_no_puede_cobrar_403`, `test_cliente_no_puede_reembolsar_ni_administrar_403`, `test_rol_desconocido_se_ignora`, `test_rbac_poll_y_aislamiento_notificaciones`.

**Si preguntan por *scopes*:** el sistema autoriza por **rol** (`admin`, `operador`, `cliente`); no usa un claim `scope`. Cada rol equivale a un conjunto de permisos (matriz del documento técnico).

## 4. Consumo asíncrono, DLQ y Circuit Breaker

**Consumidor** — `notificaciones-ops-service/app/consumer.py`
- El grupo `cg-notificaciones-ops` se crea al arrancar (`asegurar_grupo_consumidor`, 18–23; ignora `BUSYGROUP`).
- `procesar_lote_stream` (103–129) lee **primero los pendientes propios (`"0"`) y luego los nuevos (`">"`)** (línea 117): un mensaje que falló se reintenta en el siguiente ciclo.
- `_procesar_mensaje` (47–100): éxito → `XACK` (86); payload corrupto → DLQ de inmediato (63–70); fallo temporal → queda pendiente y suma un intento (90); al llegar a 5 (`consumer_max_entregas`, `config.py` 17) → **DLQ** `stream:ordenes:dlq` (91–92).
- `_enviar_a_dlq` (33–44): guarda origen, id y motivo, y recién entonces hace `XACK`; si el `XADD` falla, el mensaje sigue pendiente y no se pierde.
- Un `asyncio.Lock` evita que el worker y `POST /stream/poll` procesen a la vez.
- Prueba: `test_consumidor_lee_stream_genera_whatsapp_y_hace_xack`.

**Circuit Breaker** — `pagos-service/app/acl/circuito.py`
- `CircuitoAsync` (47) envuelve `pybreaker` con una API síncrona de *consulta + registro*, porque `call_async` de pybreaker depende de Tornado y no corre en asyncio.
- `permitir()` (72): si el circuito está OPEN lanza `CircuitBreakerError` sin tocar la red (**fail-fast**); pasados `reset_timeout` pasa a HALF_OPEN y deja una llamada de prueba. `registrar_exito()` (84) y `registrar_fallo()` (92) alimentan el contador.
- Parámetros (`config.py` 37–38): se abre con **5 fallos consecutivos** y prueba de nuevo a los **30 s**.
- Integración (`pasarela_http.py` 158–166): cada intento consulta el breaker; un fallo de infraestructura cuenta; una respuesta de negocio (402/4xx) cuenta como éxito. Con el circuito abierto responde **503 `CIRCUITO_ABIERTO` + `Retry-After`** y **no se reintenta** (`_ejecutar`, 148–156).
- Trello usa el mismo componente (`trello_client.py` línea 9: 5 fallos / 30 s).
- Pruebas: `test_circuit_breaker_se_abre_tras_5_fallos_y_falla_rapido`, `test_un_exito_reinicia_la_cuenta_de_fallos_consecutivos`, `test_half_open_se_cierra_con_un_exito`, `test_half_open_vuelve_a_abrirse_si_la_prueba_falla`.

**Demo del caos (2 min):**
```bash
curl -s -X PUT localhost:8003/admin/pasarela -H "Authorization: Bearer $ADM" -H 'Content-Type: application/json' \
  -d '{"modo":"FALLO_TRANSITORIO","fallos_transitorios":1000}'
# 3 POST /payments con llaves y órdenes distintas -> 503 PASARELA_NO_DISPONIBLE
curl -s localhost:8003/admin/pasarela -H "Authorization: Bearer $ADM"   # circuito.estado = "open"
```
Luego restaura el modo `NORMAL` y reinicia el circuito (ver `GUIA_VERIFICACION_Y_ENTREGA.md` §4).

## 5. Observabilidad distribuida (OpenTelemetry + Jaeger)

- **Instrumentación:** FastAPI, SQLAlchemy y Redis en los tres servicios, más `httpx` en pagos, que propaga `traceparent` hacia la pasarela (`pedidos-service/app/telemetry.py` 5–8; `pagos-service/app/telemetry.py` 7–11).
- **El error 404 de OTLP:** el exporter usa la URL tal cual; con `http://jaeger:4318` hacía `POST /` y Jaeger respondía 404. `normalizar_endpoint_otlp()` (`pedidos` 20–24, `pagos` 28) añade `/v1/traces` sin duplicarlo.
- **Correlación:** el middleware toma el `trace_id` del `traceparent` W3C y lo devuelve en `X-Trace-Id` (`pedidos main.py` 107; `pagos main.py` 84–94). Los logs JSON incluyen `trace_id` mediante un `ContextVar` (`logging_config.py`). La telemetría se configura **después** del middleware para que OpenTelemetry quede más externo (`pedidos main.py` 117).
- **A través de Redis:** el Outbox guarda el `trace_id` en el evento (`outbox_worker.py` 39 y 46) y el consumidor lo restaura al procesar (`consumer.py` 72). Así se sigue una orden desde el `POST` hasta la tarjeta de Trello por el mismo `trace_id` en los logs de los tres servicios.
- **En vivo:** ejecuta un `POST /orders`, copia `X-Trace-Id` y búscalo en `http://localhost:16686`.

## 6. Preguntas difíciles

| Pregunta | Respuesta breve y honesta |
|---|---|
| ¿Por qué Redis Streams y no RabbitMQ? | Un solo componente para caché, idempotencia y eventos en un entorno de 8 GB; Consumer Groups nativos. Costo: reintentos y DLQ a cargo del consumidor, que implementé (ADR-001). |
| ¿Qué pasa si Redis se cae? | Outbox: los eventos quedan en PostgreSQL y se publican al volver. Idempotencia: *fail-open*, manda el UNIQUE de PostgreSQL. |
| ¿Garantizan *exactly-once*? | No: *at-least-once* + consumidores idempotentes, que da el mismo efecto práctico. |
| ¿Por qué el pago no cambia la orden solo? | Decisión de alcance: el estado se actualiza con `PATCH` (no hay integración automática pagos → pedidos en este repositorio); es la mejora natural y la declaro como límite. |
| ¿`checkout-bff` y `catalogo-service`? | Están diseñados y documentados (ADR-003, modelo de datos), con las carpetas sin implementar; en el documento van marcados como diseño. |
| ¿Cómo se prueba la DLQ? | El reintento y la DLQ de `notificaciones-ops` se verificaron con un Redis falso en pruebas manuales; en el repositorio solo está la prueba del camino feliz del consumidor. Añadir pruebas de DLQ es mi siguiente paso. |
| ¿Dónde están Traefik y el rate limit? | `[Completa con tu configuración: archivo y etiquetas de Traefik en tu repositorio]`. Verifica en tu `infra/docker-compose.yml` antes de sustentar: debe mostrar `exposedByDefault=false` y las rutas `/v1`. |
| ¿Qué parte hizo la IA? | Ver `docs/DECLARACION_HERRAMIENTAS.md`: revisión de arranque y robustez, comentarios, borradores de diagramas y redacción. Las decisiones de arquitectura, la verificación y la responsabilidad son mías. |

## 7. Plan de 8 minutos

1. **0:00–1:00** Contexto y diagrama C4 nivel 2.
2. **1:00–3:00** Flujo feliz (diagrama de secuencia) y demo: orden → `outbox/flush` → pago idempotente (201 y luego 200 con `Idempotent-Replay`).
3. **3:00–5:00** Flujo de falla: modo `FALLO_TRANSITORIO` → 503 → circuito `open` → restaurar.
4. **5:00–6:00** Seguridad: token sin rol → 403; sin token → 401.
5. **6:00–7:00** Jaeger: traza completa con `X-Trace-Id`.
6. **7:00–8:00** Límites honestos (diseño vs implementado) y cierre con el DER.
