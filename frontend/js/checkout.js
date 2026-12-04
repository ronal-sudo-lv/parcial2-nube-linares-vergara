import { api, ApiError } from "./api.js";
import { CONFIG } from "./config.js";
import { carrito, pedidoGuardado } from "./store.js";
import { el, formatoCOP } from "./format.js";

const PASOS = [
  ["PENDIENTE_PAGO", "Pedido recibido · esperando pago"],
  ["PAGADA", "Pago confirmado"],
  ["EN_ALISTAMIENTO", "Preparando tu pedido"],
  ["ENVIADA", "Enviado"],
];
let timerPedido = null;
const dlg = () => document.getElementById("dlg-checkout");
const contenido = () => document.getElementById("dlg-contenido");
const titulo = (t) => { document.getElementById("dlg-titulo").textContent = t; };

export function abrirDialogo() { if (!dlg().open) dlg().showModal(); }
export function detenerSeguimiento() { clearInterval(timerPedido); }
export function cerrarDialogo() { detenerSeguimiento(); if (dlg().open) dlg().close(); }

function lineaItem(i) {
  return el("li", { class: "flex justify-between gap-3 py-1 text-sm" }, el("span", {}, `${i.cantidad} × ${i.nombre}`), el("span", { class: "font-medium" }, formatoCOP(Number(i.precio) * i.cantidad)));
}

/** Paso 1: resumen del carrito antes de crear el pedido. */
export function mostrarResumen(avisar, alCrear) {
  titulo("Resumen de tu compra");
  const btn = el("button", { class: "mt-5 w-full rounded-full bg-brand-600 py-3 font-semibold text-white hover:bg-brand-700 disabled:opacity-50", type: "button" }, "Confirmar y pagar");
  const error = el("p", { class: "mt-3 hidden rounded-lg bg-red-50 p-3 text-sm text-red-800", role: "alert" });
  btn.addEventListener("click", async () => {
    btn.disabled = true; btn.textContent = "Reservando tus productos…"; error.classList.add("hidden");
    try {
      await alCrear();
    } catch (e) {
      error.textContent = mensajeError(e);
      error.classList.remove("hidden");
      btn.disabled = false; btn.textContent = "Confirmar y pagar";
    }
  });
  contenido().replaceChildren(
    el("ul", { class: "divide-y" }, carrito.items().map(lineaItem)),
    el("div", { class: "mt-3 flex justify-between border-t pt-3 text-lg font-bold" }, el("span", {}, "Total"), el("span", {}, formatoCOP(carrito.total()))),
    el("p", { class: "mt-2 text-xs text-tinta/60" }, "Reservamos tus productos al crear el pedido. El precio final lo confirma el catálogo."),
    error, btn);
  abrirDialogo();
}

export function mensajeError(e) {
  if (!(e instanceof ApiError)) return "Ocurrió un error inesperado. Intenta de nuevo.";
  if (e.codigo === "STOCK_INSUFICIENTE") return `${e.detalle.mensaje || "Sin stock suficiente"}${e.detalle.disponible !== undefined ? ` (disponibles: ${e.detalle.disponible})` : ""}. Ajusta tu carrito.`;
  if (e.codigo === "PRECIO_DESACTUALIZADO") return `${e.detalle.mensaje}. Actualizamos los precios; revisa tu carrito.`;
  if (e.codigo === "PRODUCTO_NO_DISPONIBLE") return e.detalle.mensaje || "Un producto ya no está disponible.";
  if (e.status === 401 || e.status === 403) return "Tu sesión expiró. Recarga la página e intenta de nuevo.";
  if (e.status === 503) return "El servicio está ocupado. Reintenta en unos segundos.";
  return e.message || "No se pudo completar la operación.";
}

/** Crea el pedido con los precios que el cliente VIO; si cambiaron, el backend responde 409 y no se cobra nada. */
export async function crearPedidoDesdeCarrito() {
  const items = carrito.items().map((i) => ({ producto_id: i.id, nombre_snapshot: i.nombre, cantidad: i.cantidad, precio_unitario_cop: String(Number(i.precio).toFixed(2)) }));
  const pedido = await api.crearPedido(items);
  pedidoGuardado.guardar({ id: pedido.id, total: pedido.total_cop, items: pedido.items.map((i) => ({ nombre: i.nombre_snapshot, cantidad: i.cantidad, precio: i.precio_unitario_cop })), creado: new Date().toISOString() });
  carrito.vaciar(); // el stock ya quedó reservado
  return pedido;
}

/** Paso 2: sesión de pago (simulador = botón de prueba; pasarela real = redirección al checkout). */
export async function iniciarPago(pedidoId, avisar) {
  titulo("Pago");
  contenido().replaceChildren(el("p", { class: "py-8 text-center text-tinta/70" }, "Preparando el pago seguro…"));
  abrirDialogo();
  let sesion;
  try {
    sesion = await api.crearSesionPago(pedidoId);
  } catch (e) {
    contenido().replaceChildren(el("p", { class: "rounded-lg bg-red-50 p-3 text-sm text-red-800" }, mensajeError(e)),
      el("button", { class: "mt-4 rounded-full border px-5 py-2", type: "button", onclick: () => iniciarPago(pedidoId, avisar) }, "Reintentar"));
    return;
  }
  if (sesion.modo === "simulador") {
    contenido().replaceChildren(
      el("div", { class: "rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm" }, el("strong", {}, "Modo de prueba."), " No se cobra dinero real. Usa estos botones para simular la respuesta de la pasarela."),
      el("p", { class: "mt-4 text-center text-2xl font-bold" }, formatoCOP(sesion.monto_cop)),
      el("div", { class: "mt-4 grid gap-2 sm:grid-cols-2" },
        botonSimular(sesion, "aprobar", "✅ Pagar (aprobar)", "bg-emerald-600 hover:bg-emerald-700", pedidoId, avisar),
        botonSimular(sesion, "rechazar", "❌ Simular rechazo", "bg-tinta hover:bg-red-700", pedidoId, avisar)));
  } else {
    contenido().replaceChildren(
      el("p", { class: "text-sm" }, "Te llevaremos al checkout seguro de la pasarela. Al terminar volverás a la tienda y verás el estado de tu pedido."),
      el("p", { class: "mt-3 text-center text-2xl font-bold" }, formatoCOP(sesion.monto_cop)),
      el("a", { class: "mt-4 block w-full rounded-full bg-brand-600 py-3 text-center font-semibold text-white hover:bg-brand-700", href: sesion.checkout_url, rel: "noopener" }, "Ir a pagar"));
  }
}

function botonSimular(sesion, resultado, texto, clases, pedidoId, avisar) {
  const b = el("button", { class: `rounded-full py-3 font-semibold text-white disabled:opacity-50 ${clases}`, type: "button" }, texto);
  b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      await api.simularPago(sesion.sesion_id, resultado);
      if (resultado === "rechazar") avisar("Pago rechazado. Tu pedido sigue pendiente: puedes reintentar.");
      mostrarSeguimiento(pedidoId, avisar);
    } catch (e) { avisar(mensajeError(e)); b.disabled = false; }
  });
  return b;
}

/** Paso 3: comprobante y seguimiento en vivo (sondeo de GET /orders/{id} hasta un estado final). */
export async function mostrarSeguimiento(pedidoId, avisar) {
  clearInterval(timerPedido);
  titulo("Tu pedido");
  const guardado = pedidoGuardado.leer();
  abrirDialogo();
  const pintar = (orden) => {
    const idx = PASOS.findIndex(([e]) => e === orden.estado);
    const cancelada = orden.estado === "CANCELADA";
    contenido().replaceChildren(
      el("div", { class: "rounded-xl bg-brand-50 p-4" },
        el("p", { class: "text-xs uppercase tracking-wide text-brand-700" }, "Comprobante"),
        el("p", { class: "break-all font-mono text-sm" }, orden.id),
        el("p", { class: "mt-1 text-2xl font-bold" }, formatoCOP(orden.total_cop))),
      el("ul", { class: "mt-3 divide-y" }, orden.items.map((i) => lineaItem({ cantidad: i.cantidad, nombre: i.nombre_snapshot, precio: i.precio_unitario_cop }))),
      el("ol", { class: "mt-4" }, cancelada
        ? el("li", { class: "paso cancelado" }, el("span", { class: "punto" }, "✕"), "Pedido cancelado")
        : PASOS.map(([e, t], n) => el("li", { class: `paso ${n < idx || (n === idx && e === "ENVIADA") ? "hecho" : n === idx ? "actual" : ""}` }, el("span", { class: "punto" }, n < idx || (n === idx && e === "ENVIADA") ? "✓" : n + 1), t))),
      orden.estado === "PENDIENTE_PAGO" ? el("button", { class: "mt-3 w-full rounded-full bg-brand-600 py-3 font-semibold text-white", type: "button", onclick: () => iniciarPago(orden.id, avisar) }, "Pagar ahora") : null,
      el("p", { class: "mt-3 text-xs text-tinta/60" }, "Se actualiza solo. También puedes consultar este ID por WhatsApp."));
    if (["ENVIADA", "CANCELADA"].includes(orden.estado)) clearInterval(timerPedido);
  };
  const consultar = async () => {
    try { pintar(await api.obtenerPedido(pedidoId)); }
    catch (e) {
      clearInterval(timerPedido);
      contenido().replaceChildren(el("p", { class: "rounded-lg bg-red-50 p-3 text-sm text-red-800" }, e.status === 403 || e.status === 404 ? "No encontramos este pedido en este dispositivo. Consúltalo por WhatsApp con su ID." : mensajeError(e)));
    }
  };
  if (guardado && guardado.id === pedidoId) contenido().replaceChildren(el("p", { class: "py-6 text-center text-tinta/60" }, "Consultando estado…"));
  await consultar();
  timerPedido = setInterval(consultar, CONFIG.refrescoPedidoMs);
}
