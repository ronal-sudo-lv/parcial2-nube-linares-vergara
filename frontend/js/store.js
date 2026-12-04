// Carrito persistente en localStorage. Los precios mostrados son una referencia: al comprar,
// pedidos-service valida cada precio contra el catálogo (409 PRECIO_DESACTUALIZADO si cambió).
const CLAVE = "tc_cart";
const oyentes = new Set();
let items = cargar();

function cargar() {
  try {
    const crudo = JSON.parse(localStorage.getItem(CLAVE) || "[]");
    return Array.isArray(crudo) ? crudo.filter((i) => i && i.id && i.cantidad > 0) : [];
  } catch {
    return [];
  }
}

function guardar() {
  try { localStorage.setItem(CLAVE, JSON.stringify(items)); } catch { /* modo privado: el carrito vive solo en memoria */ }
  oyentes.forEach((fn) => fn(items));
}

export const carrito = {
  items: () => items,
  cantidadTotal: () => items.reduce((n, i) => n + i.cantidad, 0),
  total: () => items.reduce((t, i) => t + Number(i.precio) * i.cantidad, 0),
  suscribir(fn) { oyentes.add(fn); fn(items); return () => oyentes.delete(fn); },
  /** Agrega 1 unidad sin superar el stock conocido. Devuelve false si ya está en el tope. */
  agregar(p) {
    const existente = items.find((i) => i.id === p.id);
    const actual = existente ? existente.cantidad : 0;
    if (actual + 1 > p.stock) return false;
    if (existente) { existente.cantidad += 1; existente.stock = p.stock; existente.precio = p.precio_cop; }
    else items.push({ id: p.id, nombre: p.nombre, precio: p.precio_cop, imagen: p.imagen_url, stock: p.stock, cantidad: 1 });
    guardar();
    return true;
  },
  cambiar(id, delta) {
    const i = items.find((x) => x.id === id);
    if (!i) return;
    i.cantidad = Math.max(0, Math.min(i.cantidad + delta, i.stock ?? 500));
    if (i.cantidad === 0) items = items.filter((x) => x.id !== id);
    guardar();
  },
  quitar(id) { items = items.filter((x) => x.id !== id); guardar(); },
  vaciar() { items = []; guardar(); },
  /** Sincroniza precio/stock con el catálogo en vivo; elimina lo que ya no existe o está agotado. Devuelve avisos. */
  sincronizar(catalogo) {
    const avisos = [];
    const porId = new Map(catalogo.map((p) => [p.id, p]));
    items = items.flatMap((i) => {
      const p = porId.get(i.id);
      if (!p) { avisos.push(`«${i.nombre}» ya no está disponible y se quitó del carrito.`); return []; }
      if (Number(p.precio_cop) !== Number(i.precio)) avisos.push(`El precio de «${i.nombre}» cambió.`);
      if (p.stock <= 0) { avisos.push(`«${i.nombre}» se agotó y se quitó del carrito.`); return []; }
      const cantidad = Math.min(i.cantidad, p.stock);
      if (cantidad < i.cantidad) avisos.push(`De «${i.nombre}» solo quedan ${p.stock} unidades.`);
      return [{ ...i, nombre: p.nombre, precio: p.precio_cop, imagen: p.imagen_url, stock: p.stock, cantidad }];
    });
    if (avisos.length) guardar();
    return avisos;
  },
};

const CLAVE_PEDIDO = "tc_last_order";
export const pedidoGuardado = {
  leer() { try { return JSON.parse(localStorage.getItem(CLAVE_PEDIDO) || "null"); } catch { return null; } },
  guardar(p) { try { localStorage.setItem(CLAVE_PEDIDO, JSON.stringify(p)); } catch { /* ignorar */ } },
  borrar() { try { localStorage.removeItem(CLAVE_PEDIDO); } catch { /* ignorar */ } },
};
