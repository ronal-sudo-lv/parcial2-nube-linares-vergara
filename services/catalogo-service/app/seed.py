"""Seed inicial: 6 productos reales de ejemplo (cosméticos y peluches), solo si la tabla está vacía."""
import logging
import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Producto

logger = logging.getLogger(__name__)

# Imágenes: rutas relativas a frontend/img/ (ilustraciones SVG incluidas, sin depender de internet).
# Una URL absoluta (CDN, foto de WhatsApp) también funciona: el frontend solo antepone su origen a las rutas que empiezan con '/'.
PRODUCTOS_SEMILLA = [
    ("COS-001", "Labial Mate Rosa Nude", "Labial de larga duración, acabado mate y fórmula hidratante con vitamina E.", "cosmeticos", "34900.00", 40,
     "/img/labial.svg"),
    ("COS-002", "Sérum Facial Vitamina C 30 ml", "Sérum antioxidante con vitamina C y ácido hialurónico para una piel luminosa.", "cosmeticos", "69900.00", 25,
     "/img/serum.svg"),
    ("COS-003", "Paleta de Sombras Atardecer", "12 tonos cálidos mate y satinados, altamente pigmentados.", "cosmeticos", "89900.00", 15,
     "/img/paleta.svg"),
    ("PEL-001", "Oso de Peluche Clásico 40 cm", "Peluche suave hipoalergénico, ideal para regalar.", "peluches", "79900.00", 30,
     "/img/oso.svg"),
    ("PEL-002", "Conejo Orejón Rosado 30 cm", "Conejo de felpa extra suave con orejas largas.", "peluches", "59900.00", 20,
     "/img/conejo.svg"),
    ("PEL-003", "Unicornio Arcoíris 35 cm", "Unicornio de peluche con crin multicolor y cuerno brillante.", "peluches", "99900.00", 10,
     "/img/unicornio.svg"),
]


async def sembrar_si_vacio(session_factory: async_sessionmaker[AsyncSession]) -> int:
    """Inserta la semilla si no hay productos. Devuelve cuántos insertó (0 si ya había datos).

    Seguro ante arranques concurrentes: sku es UNIQUE, y quien pierde la carrera hace rollback.
    """
    async with session_factory() as session:
        total = (await session.execute(select(func.count(Producto.id)))).scalar_one()
        if total:
            return 0
        for sku, nombre, desc, cat, precio, stock, img in PRODUCTOS_SEMILLA:
            session.add(Producto(id=uuid.uuid4(), sku=sku, nombre=nombre, descripcion=desc, categoria=cat,
                                 precio_cop=Decimal(precio), stock=stock, imagen_url=img, activo=True))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            logger.info("Seed omitido: otro proceso ya lo aplicó")
            return 0
    logger.info("Seed de catálogo aplicado", extra={"extra_fields": {"productos": len(PRODUCTOS_SEMILLA)}})
    return len(PRODUCTOS_SEMILLA)
