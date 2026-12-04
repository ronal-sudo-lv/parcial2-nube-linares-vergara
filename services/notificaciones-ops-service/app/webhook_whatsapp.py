"""Webhook de la WhatsApp Business Cloud API (Meta).

  GET  /webhooks/whatsapp  verificación: hub.mode=subscribe + hub.verify_token -> devuelve hub.challenge.
  POST /webhooks/whatsapp  mensajes entrantes. Siempre responde 200 (Meta reintenta si no); la
                           deduplicación por id de mensaje evita procesar dos veces un reintento.
Autenticidad: con WHATSAPP_APP_SECRET se exige X-Hub-Signature-256 (HMAC-SHA256 del cuerpo crudo).
"""
import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["whatsapp"])


def extraer_mensajes(payload: dict) -> list[dict]:
    """Normaliza el JSON de Meta a [{from, id, type, texto, media_id, mime, boton_id}]."""
    salida: list[dict] = []
    for entrada in payload.get("entry") or []:
        for cambio in entrada.get("changes") or []:
            valor = cambio.get("value") or {}
            for msg in valor.get("messages") or []:  # `statuses` (entregado/leído) se ignora
                tipo = msg.get("type", "")
                m = {"from": str(msg.get("from", "")), "id": str(msg.get("id", "")), "type": tipo,
                     "texto": None, "media_id": None, "mime": None, "boton_id": None}
                if tipo == "text":
                    m["texto"] = (msg.get("text") or {}).get("body")
                elif tipo == "image":
                    img = msg.get("image") or {}
                    m.update(texto=img.get("caption"), media_id=img.get("id"), mime=img.get("mime_type"))
                elif tipo == "interactive":
                    inter = msg.get("interactive") or {}
                    rep = inter.get("button_reply") or inter.get("list_reply") or {}
                    m.update(boton_id=rep.get("id"), texto=rep.get("title"))
                elif tipo == "button":
                    m.update(boton_id=(msg.get("button") or {}).get("payload"), texto=(msg.get("button") or {}).get("text"))
                if m["from"] and m["id"]:
                    salida.append(m)
    return salida


@router.get("/webhooks/whatsapp", response_class=PlainTextResponse)
async def verificar(
    request: Request,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> str:
    esperado = request.app.state.settings.whatsapp_verify_token
    if hub_mode == "subscribe" and esperado and hub_verify_token and hmac.compare_digest(hub_verify_token, esperado):
        return hub_challenge or ""
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Token de verificación inválido")


@router.post("/webhooks/whatsapp")
async def recibir(request: Request) -> dict:
    settings = request.app.state.settings
    cuerpo = await request.body()
    if settings.whatsapp_app_secret:
        recibido = request.headers.get("x-hub-signature-256", "")
        esperado = "sha256=" + hmac.new(settings.whatsapp_app_secret.encode(), cuerpo, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(recibido, esperado):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Firma X-Hub-Signature-256 inválida")
    try:
        payload = json.loads(cuerpo or b"{}")
    except ValueError:
        return {"status": "ignorado"}
    redis = request.app.state.redis
    chatops = request.app.state.chatops
    procesados = 0
    for m in extraer_mensajes(payload if isinstance(payload, dict) else {}):
        if redis is not None:  # Deduplicación: Meta reintenta si tardamos o fallamos
            try:
                nuevo = await redis.set(f"wa:msg:{m['id']}", "1", nx=True, ex=86_400)
            except Exception:
                nuevo = True  # Sin Redis no se puede deduplicar; se procesa
            if not nuevo:
                continue
        await chatops.manejar(m)
        procesados += 1
    return {"status": "ok", "procesados": procesados}
