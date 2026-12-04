import re  # re: limpia el teléfono para que wa.me reciba solo dígitos
from urllib.parse import quote  # quote: escapa texto para usarlo dentro de una URL


def construir_notificacion_whatsapp(event_type: str, payload: dict, default_phone: str) -> dict[str, str]:  # Evento -> notificación con enlace wa.me
    order_id = str(payload.get("order_id", ""))  # Id de la orden (texto)
    estado = str(payload.get("estado", ""))  # Estado de la orden
    total = str(payload.get("total_cop", ""))  # Total en pesos como texto
    usuario = str(payload.get("usuario_id", ""))  # Dueño de la orden
    telefono_crudo = str(payload.get("telefono") or default_phone).strip()  # Teléfono del evento o el de respaldo
    telefono = re.sub(r"\D", "", telefono_crudo) or re.sub(r"\D", "", default_phone)  # wa.me exige solo dígitos con indicativo: "+57 300..." -> "57300..."

    if event_type == "OrdenCreada":  # Orden recién creada
        mensaje = f"TechCore Cloud: recibimos tu orden #{order_id[:8]} por ${total} COP (estado: {estado})."  # Confirmación de recepción
    elif event_type == "OrdenPagada":  # Pago confirmado
        mensaje = f"TechCore Cloud: pago confirmado para la orden #{order_id[:8]}. Pasamos a alistamiento de hardware."  # Aviso de pago
    elif event_type == "OrdenEnviada":  # Orden despachada
        mensaje = f"TechCore Cloud: tu orden #{order_id[:8]} ya fue enviada. ¡Gracias por tu compra!"  # Aviso de envío
    elif event_type == "OrdenCancelada":  # Orden cancelada
        mensaje = f"TechCore Cloud: la orden #{order_id[:8]} fue cancelada."  # Aviso de cancelación
    else:  # Cualquier otro evento (p. ej. OrdenEnAlistamiento)
        mensaje = f"TechCore Cloud: actualización de orden #{order_id[:8]} -> {estado}."  # Aviso genérico

    url = f"https://wa.me/{quote(telefono)}?text={quote(mensaje)}"  # Enlace "click to chat" con el mensaje precargado
    return {  # Notificación lista para el historial y la API
        "order_id": order_id,  # Id de la orden
        "usuario_id": usuario,  # Dueño (permite filtrar por usuario)
        "event_type": event_type,  # Tipo de evento
        "telefono": telefono,  # Teléfono normalizado
        "mensaje": mensaje,  # Texto del mensaje
        "wa_url": url,  # Enlace wa.me
    }  # Fin de la notificación


def construir_notificacion_pago(event_type: str, payload: dict, default_phone: str) -> dict[str, str]:
    """Notificación para eventos de stream:pagos (pago.aprobado / pago.rechazado). No altera la función de órdenes."""
    orden_id = str(payload.get("orden_id", ""))
    monto = str(payload.get("monto_cop", ""))
    telefono = re.sub(r"\D", "", str(payload.get("telefono") or default_phone)) or re.sub(r"\D", "", default_phone)
    if event_type == "pago.aprobado":
        mensaje = f"TechCore Tienda: ¡pago aprobado por ${monto} COP para el pedido #{orden_id[:8]}! Ya lo estamos preparando."
    else:
        mensaje = f"TechCore Tienda: el pago del pedido #{orden_id[:8]} no fue aprobado. Puedes intentarlo de nuevo desde la tienda."
    return {
        "order_id": orden_id,
        "usuario_id": str(payload.get("usuario_id", "")),
        "event_type": event_type,
        "telefono": telefono,
        "mensaje": mensaje,
        "wa_url": f"https://wa.me/{quote(telefono)}?text={quote(mensaje)}",
    }
