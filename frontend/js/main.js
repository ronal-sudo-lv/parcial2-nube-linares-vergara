import { carrito, pedidoGuardado } from "./store.js";
import { CONFIG } from "./config.js";
import { el, formatoCOP, urlImagenSegura } from "./format.js";
import { cargar, iniciarCatalogo } from "./catalogo.js";
import { cerrarDialogo, detenerSeguimiento, crearPedidoDesdeCarrito, iniciarPago, mensajeError, mostrarResumen, mostrarSeguimiento } from "./checkout.js";
import { api, obtenerToken } from "./api.js";

const $ = (id) => document.getElementById(id);
let tToast;

function avisar(texto) {
  const t = $("toast");
  t.textContent = texto;
  t.style.opacity = "1";
  clearTimeout(tToast);
  tToast = setTimeout(() => { t.style.opacity = "0"; }, 2800);
}

function mostrarAvisoCatalogo(textos) {
  const caja = $("aviso");
  caja.replaceChildren(...textos.map((t) => el("p", {}, t)));
  caja.classList.toggle("hidden", textos.length === 0);
}

function abrirCarrito(abrir) {
  $("panel-carrito").classList.toggle("translate-x-full", !abrir);
  $("panel-carrito").setAttribute("aria-hidden", String(!abrir));
  $("velo").classList.toggle("hidden", !abrir);
  if (abrir) $("panel-carrito").querySelector("button").focus();
}

function pintarCarrito(items) {
  const lista = $("lista-carrito");
  lista.replaceChildren(...items.map((i) => el("li", { class: "flex gap-3 py-3" },
    el("img", { src: urlImagenSegura(i.imagen), alt: "", class: "h-16 w-16 rounded-lg object-cover" }),
    el("div", { class: "flex-1" },
      el("p", { class: "text-sm font-semibold leading-snug" }, i.nombre),
      el("p", { class: "text-sm text-tinta/70" }, formatoCOP(i.precio)),
      el("div", { class: "mt-1 flex items-center gap-2" },
        el("button", { class: "h-7 w-7 rounded-full border", type: "button", "aria-label": `Quitar una unidad de ${i.nombre}`, onclick: () => carrito.cambiar(i.id, -1) }, "−"),
        el("span", { class: "w-6 text-center text-sm", "aria-live": "polite" }, i.cantidad),
        el("button", { class: "h-7 w-7 rounded-full border disabled:opacity-40", type: "button", disabled: i.cantidad >= i.stock, "aria-label": `Agregar una unidad de ${i.nombre}`, onclick: () => carrito.cambiar(i.id, 1) }, "+"),
        el("button", { class: "ml-auto text-xs text-red-700 underline", type: "button", onclick: () => carrito.quitar(i.id) }, "Quitar"))),
    el("p", { class: "text-sm font-bold" }, formatoCOP(Number(i.precio) * i.cantidad)))));
  $("carrito-vacio").classList.toggle("hidden", items.length > 0);
  $("total-carrito").textContent = formatoCOP(carrito.total());
  $("total-header").textContent = formatoCOP(carrito.total());
  $("btn-checkout").disabled = items.length === 0;
  const n = carrito.cantidadTotal();
  $("badge-carrito").textContent = n;
  $("badge-carrito").classList.toggle("hidden", n === 0);
}

/** Sincroniza el carrito con el catálogo COMPLETO (no con la página filtrada). Con más de 100 productos no se
 *  quita nada (no se puede afirmar que falten); pedidos-service igualmente valida cada línea al comprar. */
async function sincronizarCarrito() {
  if (carrito.items().length === 0) return [];
  try {
    const datos = await api.productos({ por_pagina: 100 });
    return datos.total > 100 ? [] : carrito.sincronizar(datos.items);
  } catch { return []; }
}

function botonPedido() {
  $("btn-pedido").classList.toggle("hidden", !pedidoGuardado.leer());
}

async function irAPagar() {
  abrirCarrito(false);
  // Antes de pagar se re-sincroniza con el catálogo en vivo: precios/stock pudieron cambiar por WhatsApp.
  const avisos = await sincronizarCarrito();
  mostrarAvisoCatalogo(avisos);
  if (carrito.items().length === 0) { avisar("Tu carrito quedó vacío tras actualizar el catálogo."); return; }
  if (avisos.length) { abrirCarrito(true); return; }
  mostrarResumen(avisar, async () => {
    try {
      const pedido = await crearPedidoDesdeCarrito();
      botonPedido();
      await iniciarPago(pedido.id, avisar);
    } catch (e) {
      if (e.codigo === "PRECIO_DESACTUALIZADO" || e.codigo === "STOCK_INSUFICIENTE" || e.codigo === "PRODUCTO_NO_DISPONIBLE") {
        cerrarDialogo();
        mostrarAvisoCatalogo([mensajeError(e), ...(await sincronizarCarrito())]);
        abrirCarrito(true);
        return;
      }
      throw e;
    }
  });
}

async function arrancar() {
  carrito.suscribir(pintarCarrito);
  $("btn-carrito").addEventListener("click", () => abrirCarrito(true));
  document.querySelectorAll("[data-cerrar]").forEach((n) => n.addEventListener("click", () => abrirCarrito(false)));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") abrirCarrito(false); });
  $("btn-checkout").addEventListener("click", irAPagar);
  $("dlg-cerrar").addEventListener("click", cerrarDialogo);
  $("dlg-checkout").addEventListener("close", detenerSeguimiento); // Esc o ✕: deja de sondear el pedido
  $("btn-pedido").addEventListener("click", () => { const p = pedidoGuardado.leer(); if (p) mostrarSeguimiento(p.id, avisar); });
  if (CONFIG.whatsappTienda) $("link-wa").href = `https://wa.me/${CONFIG.whatsappTienda}?text=${encodeURIComponent("Hola, quiero información")}`;
  else $("link-wa").parentElement.classList.add("hidden");
  botonPedido();

  iniciarCatalogo(avisar, async () => {
    const avisos = await sincronizarCarrito(); // precios/stock en vivo también dentro del carrito
    if (avisos.length) mostrarAvisoCatalogo(avisos);
  });
  obtenerToken().catch(() => avisar("No se pudo iniciar la sesión de compra. ¿Está levantado pedidos-service?"));

  // Retorno desde la pasarela o enlace de WhatsApp (?pedido=<id>)
  const params = new URLSearchParams(location.search);
  const pedido = params.get("pedido") || pedidoGuardado.leer()?.id;
  if (params.get("pedido") || params.has("id") || params.get("checkout")) { if (pedido) mostrarSeguimiento(pedido, avisar); }
}

arrancar();
