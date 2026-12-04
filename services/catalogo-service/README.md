# catalogo-service

Catálogo de productos (cosméticos y peluches) e inventario atómico. Puerto interno 8000, host **8001**.

- `GET /health`
- `GET /productos?categoria=cosmeticos|peluches&q=&pagina=&por_pagina=` y `GET /productos/{id}` (públicos)
- `POST|PATCH|DELETE /productos` (rol `admin`)
- `POST /productos/{id}/reservar` y `/liberar` (rol `servicio` o `admin`): lock Redis + transacción PostgreSQL (`SELECT … FOR UPDATE`, CHECK `stock >= 0`), idempotente por `(producto, referencia, tipo)`.
- Seed de 6 productos solo si la tabla está vacía (`SEED_ENABLED`).

Pruebas: `python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt && python -m pytest -q`
