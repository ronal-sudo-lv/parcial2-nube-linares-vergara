# `pedidos-service` — TechCore Cloud

Microservicio en **Python 3.13 + FastAPI** encargado de gestionar el ciclo de vida de órdenes sobre `pedidos_schema` y publicar eventos de dominio mediante **Transactional Outbox** hacia **Redis Streams** (`stream:ordenes`).

## Pruebas locales
```bash
cd services/pedidos-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v