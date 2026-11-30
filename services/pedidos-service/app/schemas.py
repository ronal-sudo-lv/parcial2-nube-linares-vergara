from datetime import datetime  # datetime: tipo de las marcas de tiempo de la respuesta
from decimal import Decimal  # Decimal: dinero exacto en entrada y salida
import uuid  # uuid: tipo de los identificadores
from pydantic import BaseModel, Field  # BaseModel: modelos validados; Field: restricciones por campo

from app.models import EstadoOrden  # Enum de estados, reutilizado para validar/serializar


class ItemEntrada(BaseModel):  # Línea de producto que envía el cliente al crear una orden
    producto_id: uuid.UUID  # Debe ser un UUID válido (si no, FastAPI responde 422)
    nombre_snapshot: str = Field(min_length=1, max_length=200)  # Nombre del producto, 1 a 200 caracteres
    cantidad: int = Field(gt=0, le=500)  # Entero entre 1 y 500
    precio_unitario_cop: Decimal = Field(gt=0, max_digits=14, decimal_places=2)  # > 0, cabe en Numeric(14,2): si no, 422 en vez de error 500 de la BD


class CrearOrdenRequest(BaseModel):  # Cuerpo de POST /orders
    usuario_id: str | None = Field(default=None, min_length=1, max_length=120)  # Opcional: si falta se usa el sub del token; solo admin/operador pueden fijar otro
    items: list[ItemEntrada] = Field(min_length=1)  # Al menos una línea


class ActualizarEstadoRequest(BaseModel):  # Cuerpo de PATCH /orders/{id}/status
    estado: EstadoOrden  # Nuevo estado; un valor fuera del enum da 422
    trello_card_id: str | None = Field(default=None, max_length=120)  # Opcional: id de tarjeta Trello a guardar


class ItemResponse(BaseModel):  # Línea de producto tal como se devuelve
    id: uuid.UUID  # Id de la línea
    producto_id: uuid.UUID  # Id del producto
    nombre_snapshot: str  # Nombre congelado al comprar
    cantidad: int  # Unidades
    precio_unitario_cop: Decimal  # Precio unitario

    model_config = {"from_attributes": True}  # Permite construir la respuesta directamente desde objetos ORM


class OrdenResponse(BaseModel):  # Orden completa devuelta por la API
    id: uuid.UUID  # Id de la orden
    usuario_id: str  # Dueño
    estado: EstadoOrden  # Estado actual
    total_cop: Decimal  # Total calculado en el servidor
    trello_card_id: str | None  # Tarjeta Trello asociada o None
    creada_en: datetime  # Fecha de creación
    actualizada_en: datetime  # Fecha de última modificación
    items: list[ItemResponse]  # Líneas de la orden

    model_config = {"from_attributes": True}  # Lectura desde atributos del ORM


class OutboxStatsResponse(BaseModel):  # Respuesta de POST /outbox/flush
    stream: str  # Nombre del Redis Stream usado
    pendientes: int  # Eventos aún sin publicar
    publicados: int  # Eventos ya publicados
