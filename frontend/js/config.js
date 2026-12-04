// URLs de las APIs que ve el NAVEGADOR (puertos publicados en el host por docker-compose).
// En Docker, nginx genera js/env.js desde variables de entorno (ver docker-entrypoint/40-env.sh).
const env = (typeof window !== "undefined" && window.__ENV__) || {};

export const CONFIG = {
  catalogo: (env.CATALOGO_API || "http://localhost:8001").replace(/\/$/, ""),
  pedidos: (env.PEDIDOS_API || "http://localhost:8002").replace(/\/$/, ""),
  pagos: (env.PAGOS_API || "http://localhost:8003").replace(/\/$/, ""),
  refrescoCatalogoMs: Number(env.REFRESCO_CATALOGO_MS || 5000), // el catálogo se vuelve a consultar cada 5 s: los cambios hechos por WhatsApp aparecen solos
  refrescoPedidoMs: Number(env.REFRESCO_PEDIDO_MS || 3000),
  whatsappTienda: env.WHATSAPP_TIENDA || "", // número del negocio (solo dígitos) para el botón "Escríbenos"
};
