// Valores por defecto para abrir index.html sin Docker. En el contenedor, nginx reemplaza este archivo
// al arrancar (docker-entrypoint/40-env.sh) con las variables CATALOGO_API, PEDIDOS_API, PAGOS_API, etc.
window.__ENV__ = {};
