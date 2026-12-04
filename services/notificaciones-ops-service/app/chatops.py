"""ChatOps por WhatsApp: administración de la tienda (admin) y consultas (clientes).

Seguridad del modo administrador:
  * Solo el número WHATSAPP_ADMIN_PHONE. Si está vacío, el modo administrador NO existe.
  * Dos pasos: el mensaje solo PROPONE una acción (guardada en Redis 10 min); nada cambia hasta
    CONFIRMAR <código>. El código es de un solo uso (GETDEL atómico) y ligado al número del admin.
  * Al confirmar se llama a catalogo-service con un JWT interno de servicio (rol admin, 60 s): el
    RBAC del catálogo sigue siendo la autoridad.
"""
import asyncio
import json
import logging
import re
import secrets
import unicodedata
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

from opentelemetry import trace

from app.catalogo_client import CatalogoOps, PedidosLectura, ServicioError
from app.config import Settings
from app.whatsapp_cloud import WhatsAppCloudClient, solo_digitos

logger = logging.getLogger(__name__)
tracer = trace.get_tracer("notificaciones-ops-service")

ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # Sin 0/O/1/I: el código se teclea desde el celular
RE_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
EXT_POR_MIME = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
MAX_FOTO_BYTES = 5 * 1024 * 1024
ESTADOS_TEXTO = {
    "PENDIENTE_PAGO": "pendiente de pago ⏳", "PAGADA": "pago confirmado ✅", "EN_ALISTAMIENTO": "en alistamiento 📦",
    "ENVIADA": "enviada 🚚", "CANCELADA": "cancelada ❌",
}
AYUDA_ADMIN = (
    "🛠️ *Administración de la tienda*\n"
    "• crear cosmeticos|peluches | Nombre | precio | stock | descripción (opcional)\n"
    "   (adjunta una foto y escribe esto en el pie de la foto)\n"
    "• precio <SKU o nombre> <nuevo precio>\n"
    "• stock <SKU o nombre> <cantidad>  (o +5 / -3 para sumar o restar)\n"
    "• pausar <SKU o nombre>  /  activar <SKU o nombre>\n"
    "• lista\n"
    "Cada cambio te pedirá CONFIRMAR <código> antes de aplicarse."
)


def _sin_tildes(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


def parsear_precio(texto: str) -> Decimal:
    """'54900', '54.900', '$54,900' y '54900.50' -> Decimal. Un separador seguido de 3 dígitos es de miles."""
    t = re.sub(r"[^\d.,]", "", texto)
    t = re.sub(r"[.,](?=\d{3}(?!\d))", "", t).replace(",", ".")
    try:
        v = Decimal(t)
    except InvalidOperation as exc:
        raise ValueError(f"precio inválido: {texto!r}") from exc
    if v <= 0:
        raise ValueError("el precio debe ser mayor que cero")
    return v.quantize(Decimal("0.01"))


def _cop(v) -> str:
    return f"${Decimal(str(v)):,.0f}".replace(",", ".")


def normalizar_categoria(texto: str) -> str | None:
    t = _sin_tildes(texto.strip().lower())
    if t.startswith("cosm"):
        return "cosmeticos"
    if t.startswith("pelu"):
        return "peluches"
    return None


class ChatOps:
    def __init__(self, settings: Settings, redis, wa: WhatsAppCloudClient, catalogo: CatalogoOps | None, pedidos: PedidosLectura | None) -> None:
        self._s = settings
        self._redis = redis
        self._wa = wa
        self._cat = catalogo
        self._ped = pedidos

    def usar_redis(self, redis) -> None:
        self._redis = redis

    @property
    def admin_habilitado(self) -> bool:
        return bool(solo_digitos(self._s.whatsapp_admin_phone))

    def es_admin(self, telefono: str) -> bool:
        return self.admin_habilitado and solo_digitos(telefono) == solo_digitos(self._s.whatsapp_admin_phone)

    async def manejar(self, m: dict) -> None:
        """m: {from, id, type, texto, media_id, mime, boton_id}. Nunca lanza: ChatOps no puede tumbar el webhook."""
        es_admin = self.es_admin(m["from"])
        with tracer.start_as_current_span("chatops.mensaje") as span:
            span.set_attribute("chatops.rol", "admin" if es_admin else "cliente")
            try:
                if es_admin:
                    await self._admin(m)
                else:
                    await self._cliente(m)
            except ServicioError as exc:
                logger.warning("chatops_servicio_error", extra={"extra_fields": {"http_status": exc.http_status, "error": exc.mensaje}})
                await self._wa.enviar_texto(m["from"], f"❌ No pude completar la operación: {exc.mensaje}")
            except Exception:
                logger.exception("chatops_error_inesperado")
                await self._wa.enviar_texto(m["from"], "⚠️ Ocurrió un error inesperado. Intenta de nuevo en un momento.")

    # ------------------------------------------------------------------ administrador
    async def _admin(self, m: dict) -> None:
        to = m["from"]
        if self._cat is None:
            await self._wa.enviar_texto(to, "El catálogo no está configurado (CATALOGO_URL vacío).")
            return
        if m.get("boton_id"):
            accion, _, codigo = m["boton_id"].partition(":")
            if accion == "confirmar":
                return await self._confirmar(to, codigo)
            if accion == "cancelar":
                return await self._cancelar(to, codigo)
        texto = (m.get("texto") or "").strip()
        t = _sin_tildes(texto.lower())
        if (mt := re.match(r"^confirmar\s+([a-z0-9]{4,12})\b", t)):
            return await self._confirmar(to, mt.group(1).upper())
        if (mt := re.match(r"^cancelar\s+([a-z0-9]{4,12})\b", t)):
            return await self._cancelar(to, mt.group(1).upper())
        if t.startswith("lista"):
            return await self._listar(to)
        if t.startswith("crear"):
            return await self._proponer_crear(m, texto)
        if (mt := re.match(r"^precio\s+(.+?)\s+(\$?[\d.,]+)$", t)):
            return await self._proponer_precio(to, mt.group(1), mt.group(2))
        if (mt := re.match(r"^stock\s+(.+?)\s+([+-]?\d+)$", t)):
            return await self._proponer_stock(to, mt.group(1), mt.group(2))
        if (mt := re.match(r"^(pausar|activar)\s+(.+)$", t)):
            return await self._proponer_estado(to, mt.group(2), mt.group(1) == "activar")
        if m.get("type") == "image":
            await self._wa.enviar_texto(to, "📷 Recibí la foto sin instrucción. Reenvíala con este pie de foto:\ncrear peluches | Nombre | precio | stock | descripción")
            return
        await self._wa.enviar_texto(to, AYUDA_ADMIN)

    async def _resolver(self, to: str, ref: str) -> dict | None:
        """SKU exacto o búsqueda por nombre; si es ambiguo, pide el SKU."""
        producto = await self._cat.obtener_por_sku(ref.strip())
        if producto:
            return producto
        candidatos = await self._cat.buscar(ref.strip())
        if len(candidatos) == 1:
            return candidatos[0]
        if not candidatos:
            await self._wa.enviar_texto(to, f"No encontré ningún producto con «{ref}». Escribe *lista* para ver los SKU.")
        else:
            opciones = "\n".join(f"• {p['sku']} — {p['nombre']}" for p in candidatos[:6])
            await self._wa.enviar_texto(to, f"Encontré varios productos para «{ref}». Repite el comando con el SKU:\n{opciones}")
        return None

    async def _listar(self, to: str) -> None:
        items = await self._cat.listar(20)
        if not items:
            await self._wa.enviar_texto(to, "El catálogo está vacío.")
            return
        filas = [f"• {p['sku']} | {p['nombre']} | {_cop(p['precio_cop'])} | stock {p['stock']}{'' if p['activo'] else ' | ⏸️ PAUSADO'}" for p in items]
        await self._wa.enviar_texto(to, "📋 *Catálogo*\n" + "\n".join(filas))

    async def _proponer_crear(self, m: dict, texto: str) -> None:
        to = m["from"]
        partes = [p.strip() for p in re.sub(r"^\s*crear\b[:\s]*", "", texto, flags=re.I).split("|")]
        if len(partes) < 4:
            await self._wa.enviar_texto(to, "Formato: crear cosmeticos|peluches | Nombre | precio | stock | descripción (opcional)")
            return
        categoria = normalizar_categoria(partes[0])
        if categoria is None:
            await self._wa.enviar_texto(to, "La categoría debe ser *cosmeticos* o *peluches*.")
            return
        try:
            precio = parsear_precio(partes[2])
            stock = int(re.sub(r"\D", "", partes[3]))
        except (ValueError, TypeError):
            await self._wa.enviar_texto(to, "Precio o stock inválidos. Ejemplo: crear peluches | Pingüino 30 cm | 54900 | 12")
            return
        if not partes[1] or len(partes[1]) < 2:
            await self._wa.enviar_texto(to, "Falta el nombre del producto.")
            return
        sku = f"{'COS' if categoria == 'cosmeticos' else 'PEL'}-{secrets.randbelow(9000) + 1000}"
        datos = {"sku": sku, "nombre": partes[1][:200], "descripcion": (partes[4] if len(partes) > 4 else "")[:2000],
                 "categoria": categoria, "precio_cop": str(precio), "stock": stock, "activo": True}
        foto = "📷 con la foto adjunta" if m.get("media_id") else "sin foto"
        resumen = f"➕ *Crear producto* ({foto})\n{datos['nombre']}\nCategoría: {categoria}\nPrecio: {_cop(precio)}\nStock: {stock}\nSKU: {sku}"
        await self._proponer(to, {"accion": "crear", "datos": datos, "media_id": m.get("media_id"), "mime": m.get("mime")}, resumen)

    async def _proponer_precio(self, to: str, ref: str, valor: str) -> None:
        try:
            precio = parsear_precio(valor)
        except ValueError as exc:
            await self._wa.enviar_texto(to, f"❌ {exc}")
            return
        p = await self._resolver(to, ref)
        if p:
            await self._proponer(to, {"accion": "precio", "id": p["id"], "precio": str(precio)},
                                 f"💲 *Cambiar precio*\n{p['nombre']} ({p['sku']})\n{_cop(p['precio_cop'])} → {_cop(precio)}")

    async def _proponer_stock(self, to: str, ref: str, valor: str) -> None:
        p = await self._resolver(to, ref)
        if not p:
            return
        relativo = valor[0] in "+-"
        cantidad = int(valor)
        destino = p["stock"] + cantidad if relativo else cantidad
        if destino < 0:
            await self._wa.enviar_texto(to, f"❌ El stock quedaría negativo ({destino}). Stock actual: {p['stock']}.")
            return
        await self._proponer(to, {"accion": "stock", "id": p["id"], "valor": cantidad, "relativo": relativo},
                             f"📦 *Actualizar stock*\n{p['nombre']} ({p['sku']})\n{p['stock']} → {destino}")

    async def _proponer_estado(self, to: str, ref: str, activar: bool) -> None:
        p = await self._resolver(to, ref)
        if p:
            await self._proponer(to, {"accion": "activo", "id": p["id"], "activo": activar},
                                 f"{'▶️ *Activar*' if activar else '⏸️ *Pausar*'} producto\n{p['nombre']} ({p['sku']})")

    async def _proponer(self, to: str, propuesta: dict, resumen: str) -> None:
        codigo = "".join(secrets.choice(ALFABETO) for _ in range(6))
        propuesta["admin"] = solo_digitos(to)
        await self._redis.set(f"chatops:propuesta:{codigo}", json.dumps(propuesta, ensure_ascii=False), ex=self._s.chatops_ttl_s)
        minutos = self._s.chatops_ttl_s // 60
        texto = f"{resumen}\n\nResponde *CONFIRMAR {codigo}* (vigente {minutos} min) o toca un botón."
        ok = await self._wa.enviar_botones(to, texto, [(f"confirmar:{codigo}", "Confirmar"), (f"cancelar:{codigo}", "Cancelar")])
        if not ok:  # Sin botones (p. ej. fallo de la API interactiva): al menos el texto plano
            await self._wa.enviar_texto(to, texto)
        logger.info("chatops_accion_propuesta", extra={"extra_fields": {"accion": propuesta["accion"], "codigo": codigo}})

    async def _tomar(self, to: str, codigo: str) -> dict | None:
        raw = await self._redis.getdel(f"chatops:propuesta:{codigo}")  # Atómico: un código solo se usa una vez
        if raw is None:
            await self._wa.enviar_texto(to, "⌛ Ese código no existe, ya se usó o venció (10 min). Vuelve a enviar el comando.")
            return None
        propuesta = json.loads(raw)
        if propuesta.get("admin") != solo_digitos(to):
            return None
        return propuesta

    async def _cancelar(self, to: str, codigo: str) -> None:
        if await self._tomar(to, codigo):
            await self._wa.enviar_texto(to, "🚫 Acción cancelada. No se cambió nada.")

    async def _confirmar(self, to: str, codigo: str) -> None:
        propuesta = await self._tomar(to, codigo)
        if propuesta is None:
            return
        accion = propuesta["accion"]
        with tracer.start_as_current_span("chatops.ejecutar") as span:
            span.set_attribute("chatops.accion", accion)
            if accion == "crear":
                datos = dict(propuesta["datos"])
                aviso = ""
                if propuesta.get("media_id"):
                    url = await self._guardar_foto(propuesta["media_id"])
                    if url:
                        datos["imagen_url"] = url
                    else:
                        aviso = "\n⚠️ No pude guardar la foto; el producto quedó sin imagen."
                p = await self._cat.crear(datos)
                detalle = f"Producto creado: {p['nombre']} ({p['sku']}) a {_cop(p['precio_cop'])}.{aviso}"
            elif accion == "precio":
                p = await self._cat.actualizar(propuesta["id"], {"precio_cop": propuesta["precio"]})
                detalle = f"Precio de {p['nombre']}: {_cop(p['precio_cop'])}."
            elif accion == "stock":
                if propuesta["relativo"]:  # Se recalcula con el stock ACTUAL (pudo cambiar por compras)
                    actual = (await self._cat.obtener(propuesta["id"]))["stock"]
                    nuevo = actual + propuesta["valor"]
                    if nuevo < 0:
                        await self._wa.enviar_texto(to, f"❌ El stock quedaría negativo ({nuevo}). No se aplicó.")
                        return
                else:
                    nuevo = propuesta["valor"]
                p = await self._cat.actualizar(propuesta["id"], {"stock": nuevo})
                detalle = f"Stock de {p['nombre']}: {p['stock']} unidades."
            else:
                p = await self._cat.actualizar(propuesta["id"], {"activo": propuesta["activo"]})
                detalle = f"{p['nombre']} ahora está {'visible' if p['activo'] else 'pausado ⏸️'}."
        logger.info("chatops_accion_ejecutada", extra={"extra_fields": {"accion": accion, "admin": f"***{solo_digitos(to)[-4:]}"}})
        await self._wa.enviar_texto(to, f"✅ ¡Tienda actualizada!\n{detalle}\nVer: {self._s.tienda_url}")

    async def _guardar_foto(self, media_id: str) -> str | None:
        if not self._s.media_dir:
            return None
        descarga = await self._wa.descargar_media(media_id)
        if descarga is None:
            return None
        datos, mime = descarga
        ext = EXT_POR_MIME.get(mime.split(";")[0].strip().lower())
        if ext is None or len(datos) > MAX_FOTO_BYTES:
            logger.warning("Foto rechazada por tipo o tamaño", extra={"extra_fields": {"mime": mime, "bytes": len(datos)}})
            return None
        nombre = f"{uuid.uuid4().hex}.{ext}"
        ruta = Path(self._s.media_dir) / nombre
        try:
            await asyncio.to_thread(ruta.write_bytes, datos)
        except OSError as exc:
            logger.error("No se pudo escribir la foto", extra={"extra_fields": {"error": str(exc)}})
            return None
        return f"{self._s.media_public_path.rstrip('/')}/{nombre}"

    # ------------------------------------------------------------------ cliente
    async def _cliente(self, m: dict) -> None:
        to, texto = m["from"], (m.get("texto") or "").strip()
        if (mt := RE_UUID.search(texto)):
            return await self._estado_pedido(to, mt.group(0).lower())
        t = _sin_tildes(texto.lower())
        if re.search(r"\b[0-9a-f]{8}\b", t) and re.search(r"(pedido|orden|#)", t):
            await self._wa.enviar_texto(to, "Para consultar tu pedido envíame el *ID completo* (36 caracteres con guiones) que aparece en tu comprobante.")
            return
        if re.search(r"(tienda|catalogo|link|enlace|comprar|productos|hola|buenas|precio|cosmetic|peluche)", t):
            base = self._s.tienda_url.rstrip("/")
            await self._wa.enviar_texto(to, f"¡Hola! 💄🧸 Esta es nuestra tienda:\n• Todo: {base}\n• Cosméticos: {base}/?categoria=cosmeticos\n• Peluches: {base}/?categoria=peluches\n\nPara ver tu pedido, envíame su ID completo.")
            return
        await self._wa.enviar_texto(to, f"Puedo ayudarte con:\n• Enlaces de la tienda: escribe *tienda*\n• Estado de tu pedido: envíame el ID completo\n{self._s.tienda_url}")

    async def _estado_pedido(self, to: str, orden_id: str) -> None:
        if self._ped is None:
            await self._wa.enviar_texto(to, f"Consulta tu pedido en la tienda: {self._s.tienda_url}/?pedido={orden_id}")
            return
        try:
            orden = await self._ped.obtener_orden(uuid.UUID(orden_id))
        except ServicioError as exc:
            if exc.http_status == 404:
                await self._wa.enviar_texto(to, "No encontré un pedido con ese ID. Revisa que esté completo.")
                return
            raise
        estado = ESTADOS_TEXTO.get(orden["estado"], orden["estado"])
        await self._wa.enviar_texto(
            to,
            f"🧾 Pedido #{orden_id[:8]}\nEstado: *{estado}*\nTotal: {_cop(orden['total_cop'])}\nSeguimiento: {self._s.tienda_url.rstrip('/')}/?pedido={orden_id}",
        )
