import json
import uuid
import pytest

from tests.conftest import make_token


@pytest.mark.asyncio
async def test_consumidor_lee_stream_genera_whatsapp_y_hace_xack(ops_env):
    client = ops_env["client"]
    redis = ops_env["redis"]
    order_id = str(uuid.uuid4())

    await redis.xadd(
        "stream:ordenes",
        {
            "event_id": str(uuid.uuid4()),
            "aggregate_id": order_id,
            "event_type": "OrdenPagada",
            "trace_id": "abc123trace",
            "payload": json.dumps(
                {
                    "order_id": order_id,
                    "usuario_id": "cliente-77",
                    "estado": "PAGADA",
                    "total_cop": "2450000.00",
                    "trace_id": "abc123trace",
                }
            ),
        },
    )

    token_op = make_token("operador-1", ["operador"])
    resp = await client.post("/stream/poll", headers={"Authorization": f"Bearer {token_op}"})
    assert resp.status_code == 200
    assert resp.json()["procesados"] == 1

    pending = await redis.xpending("stream:ordenes", "cg-notificaciones-ops")
    assert pending["pending"] == 0

    token_cli = make_token("cliente-77", ["cliente"])
    notif_resp = await client.get("/notifications", headers={"Authorization": f"Bearer {token_cli}"})
    assert notif_resp.status_code == 200
    items = notif_resp.json()["items"]
    assert len(items) == 1
    assert items[0]["wa_url"].startswith("https://wa.me/")
    assert items[0]["trello_card_id"] is not None


@pytest.mark.asyncio
async def test_rbac_poll_y_aislamiento_notificaciones(ops_env):
    client = ops_env["client"]
    redis = ops_env["redis"]

    sin_auth = await client.post("/stream/poll")
    assert sin_auth.status_code == 401

    token_cli_a = make_token("cliente-A", ["cliente"])
    cli_poll = await client.post("/stream/poll", headers={"Authorization": f"Bearer {token_cli_a}"})
    assert cli_poll.status_code == 403

    for uid in ("cliente-A", "cliente-B"):
        oid = str(uuid.uuid4())
        await redis.xadd(
            "stream:ordenes",
            {
                "event_id": str(uuid.uuid4()),
                "aggregate_id": oid,
                "event_type": "OrdenCreada",
                "trace_id": "trace-rbac",
                "payload": json.dumps({"order_id": oid, "usuario_id": uid, "estado": "PENDIENTE_PAGO", "total_cop": "150000.00"}),
            },
        )

    token_admin = make_token("admin-1", ["admin"])
    poll_ok = await client.post("/stream/poll", headers={"Authorization": f"Bearer {token_admin}"})
    assert poll_ok.status_code == 200
    assert poll_ok.json()["procesados"] == 2

    res_a = await client.get("/notifications", headers={"Authorization": f"Bearer {token_cli_a}"})
    assert res_a.status_code == 200
    assert len(res_a.json()["items"]) == 1
    assert res_a.json()["items"][0]["usuario_id"] == "cliente-A"

    res_admin = await client.get("/notifications", headers={"Authorization": f"Bearer {token_admin}"})
    assert res_admin.status_code == 200
    assert len(res_admin.json()["items"]) == 2
