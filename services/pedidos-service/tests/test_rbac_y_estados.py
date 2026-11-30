import uuid
import pytest

from tests.conftest import make_token


@pytest.mark.asyncio
async def test_cliente_no_puede_ver_orden_de_otro_ni_cambiar_estado(test_env):
    client = test_env["client"]
    token_c1 = make_token("cliente-1", ["cliente"])
    token_c2 = make_token("cliente-2", ["cliente"])

    body = {
        "items": [
            {
                "producto_id": str(uuid.uuid4()),
                "nombre_snapshot": "SSD NVMe 1TB PCIe 4.0",
                "cantidad": 1,
                "precio_unitario_cop": "320000.00",
            }
        ]
    }
    create_resp = await client.post("/orders", json=body, headers={"Authorization": f"Bearer {token_c1}"})
    assert create_resp.status_code == 201
    order_id = create_resp.json()["id"]

    get_other = await client.get(f"/orders/{order_id}", headers={"Authorization": f"Bearer {token_c2}"})
    assert get_other.status_code in {403, 404}

    patch_cliente = await client.patch(
        f"/orders/{order_id}/status",
        json={"estado": "PAGADA"},
        headers={"Authorization": f"Bearer {token_c1}"},
    )
    assert patch_cliente.status_code == 403


@pytest.mark.asyncio
async def test_transiciones_validas_e_invalidas_de_estado(test_env):
    client = test_env["client"]
    token_cli = make_token("cliente-20", ["cliente"])
    token_op = make_token("operador-20", ["operador"])

    body = {
        "items": [
            {
                "producto_id": str(uuid.uuid4()),
                "nombre_snapshot": "Memoria RAM DDR5 32GB",
                "cantidad": 1,
                "precio_unitario_cop": "580000.00",
            }
        ]
    }
    create_resp = await client.post("/orders", json=body, headers={"Authorization": f"Bearer {token_cli}"})
    assert create_resp.status_code == 201
    order_id = create_resp.json()["id"]

    salto_invalido = await client.patch(
        f"/orders/{order_id}/status",
        json={"estado": "ENVIADA"},
        headers={"Authorization": f"Bearer {token_op}"},
    )
    assert salto_invalido.status_code in {400, 409, 422}

    for nuevo_estado in ("PAGADA", "EN_ALISTAMIENTO", "ENVIADA"):
        ok_resp = await client.patch(
            f"/orders/{order_id}/status",
            json={"estado": nuevo_estado},
            headers={"Authorization": f"Bearer {token_op}"},
        )
        assert ok_resp.status_code == 200, f"Falló transición a {nuevo_estado}: {ok_resp.text}"
        assert ok_resp.json()["estado"] == nuevo_estado


@pytest.mark.asyncio
async def test_sin_token_retorna_401(test_env):
    client = test_env["client"]
    resp = await client.post("/orders", json={"items": []})
    assert resp.status_code == 401
