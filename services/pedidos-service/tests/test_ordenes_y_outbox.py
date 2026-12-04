import uuid
import pytest
from sqlalchemy import select

from app.models import OutboxEvent
from app.outbox_worker import publicar_eventos_pendientes
from tests.conftest import make_token


@pytest.mark.asyncio
async def test_crear_orden_guarda_outbox_y_worker_publica_a_redis_stream(test_env):
    client = test_env["client"]
    redis = test_env["redis"]
    session_factory = test_env["session_factory"]

    token = make_token("cliente-10", ["cliente"])
    body = {
        "items": [
            {
                "producto_id": str(uuid.uuid4()),
                "nombre_snapshot": "Tarjeta Gráfica RTX 4060 8GB",
                "cantidad": 2,
                "precio_unitario_cop": "1550000.00",
            }
        ]
    }

    resp = await client.post("/orders", json=body, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 201
    assert "X-Trace-Id" in resp.headers
    data = resp.json()
    assert data["estado"] == "PENDIENTE_PAGO"
    assert data["total_cop"] == "3100000.00"

    async with session_factory() as session:
        eventos = list((await session.execute(select(OutboxEvent))).scalars().all())
        assert len(eventos) == 1
        assert eventos[0].event_type == "OrdenCreada"
        assert eventos[0].published is False

    publicados = await publicar_eventos_pendientes(session_factory, redis, "stream:ordenes")
    assert publicados == 1

    stream_entries = await redis.xrange("stream:ordenes", min="-", max="+")
    assert len(stream_entries) == 1
    _, fields = stream_entries[0]
    assert fields["event_type"] == "OrdenCreada"
    assert fields["aggregate_id"] == data["id"]

    async with session_factory() as session:
        evento_db = (await session.execute(select(OutboxEvent))).scalar_one()
        assert evento_db.published is True
        assert evento_db.published_at is not None
