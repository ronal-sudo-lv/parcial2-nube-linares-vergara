"""Contratos HTTP de catalogo-service."""
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Categoria = Literal["cosmeticos", "peluches"]


class ProductoCrear(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(min_length=2, max_length=40)
    nombre: str = Field(min_length=2, max_length=200)
    descripcion: str = Field(default="", max_length=2000)
    categoria: Categoria
    precio_cop: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    stock: int = Field(default=0, ge=0, le=1_000_000)
    imagen_url: str | None = Field(default=None, max_length=500)
    activo: bool = True


class ProductoActualizar(BaseModel):
    """PATCH parcial: solo se modifican los campos enviados."""
    model_config = ConfigDict(extra="forbid")
    nombre: str | None = Field(default=None, min_length=2, max_length=200)
    descripcion: str | None = Field(default=None, max_length=2000)
    categoria: Categoria | None = None
    precio_cop: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)
    stock: int | None = Field(default=None, ge=0, le=1_000_000)
    imagen_url: str | None = Field(default=None, max_length=500)
    activo: bool | None = None


class ProductoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    sku: str
    nombre: str
    descripcion: str
    categoria: str
    precio_cop: Decimal
    stock: int
    imagen_url: str | None
    activo: bool
    creado_en: datetime
    actualizado_en: datetime


class ProductoPagina(BaseModel):
    items: list[ProductoOut]
    total: int
    pagina: int
    por_pagina: int


class MovimientoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cantidad: int = Field(gt=0, le=500)
    referencia: str = Field(min_length=3, max_length=120)  # id de la orden: hace la operación idempotente


class MovimientoOut(BaseModel):
    producto_id: uuid.UUID
    tipo: str
    cantidad: int
    referencia: str
    stock_resultante: int
    idempotente: bool  # True si la operación ya se había aplicado antes (no se volvió a descontar)
