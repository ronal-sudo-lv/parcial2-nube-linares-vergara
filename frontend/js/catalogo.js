import { api } from "./api.js";
import { CONFIG } from "./config.js";
import { carrito } from "./store.js";
import { el, formatoCOP, urlImagenSegura } from "./format.js";

const POR_PAGINA = 12;
const filtro = { categoria: "", q: "", pagina: 1 };
let ultimaFirma = "";
let productos = [];
let temporizador = null;
let alCambiar = () => {};

export const catalogoActual = () => productos;

function tarjeta(p, avisar) {
  const agotado = p.stock <= 0;
  const enCarrito = carrito.items().find((i) => i.id === p.id)?.cantidad || 0;
  const tope = enCarrito >= p.stock;
  return el("article", { class: `tarjeta ${agotado ? "agotado" : ""}` },
    el("img", { src: urlImagenSegura(p.imagen_url), alt: p.nombre, loading: "lazy", width: 400, height: 400 }),
    el("div", { class: "flex flex-1 flex-col gap-1 p-3" },
      el("span", { class: "text-xs font-medium uppercase tracking-wide text-brand-600" }, p.categoria === "peluches" ? "🧸 Peluche" : "💄 Cosmético"),
      el("h3", { class: "font-semibold leading-snug" }, p.nombre),
      el("p", { class: "line-clamp-2 text-sm text-tinta/70" }, p.descripcion),
      el("div", { class: "mt-auto flex items-end justify-between pt-2" },
        el("div", {},
          el("p", { class: "text-lg font-bold" }, formatoCOP(p.precio_cop)),
          el("p", { class: `text-xs ${agotado ? "font-semibold text-red-700" : p.stock <= 5 ? "text-amber-700" : "text-tinta/50"}` },
            agotado ? "Agotado" : p.stock <= 5 ? `¡Quedan ${p.stock}!` : "Disponible")),
        el("button", {
          class: "rounded-full bg-tinta px-4 py-2 text-sm font-semibold text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-40",
          type: "button", disabled: agotado || tope, "aria-label": `Agregar ${p.nombre} al carrito`,
          onclick: () => avisar(carrito.agregar(p) ? `«${p.nombre}» agregado` : `No hay más unidades de «${p.nombre}»`),
        }, tope && !agotado ? "En carrito" : "Agregar"))));
}

function pintar(datos, avisar) {
  const grid = document.getElementById("grid");
  grid.replaceChildren(...datos.items.map((p) => tarjeta(p, avisar)));
  document.getElementById("vacio").classList.toggle("hidden", datos.items.length > 0);
  const paginas = Math.max(1, Math.ceil(datos.total / datos.por_pagina));
  const nav = document.getElementById("paginacion");
  nav.replaceChildren(...(paginas > 1 ? Array.from({ length: paginas }, (_, i) => i + 1).map((n) =>
    el("button", { class: "chip", type: "button", "aria-selected": n === datos.pagina, "aria-label": `Página ${n}`, onclick: () => { filtro.pagina = n; cargar(avisar, true); } }, n)) : []));
}

/** Consulta el catálogo. Solo repinta si algo cambió (evita parpadeos y no pierde el foco del usuario). */
export async function cargar(avisar, forzar = false) {
  const estado = document.getElementById("estado-vivo");
  try {
    const params = { pagina: filtro.pagina, por_pagina: POR_PAGINA };
    if (filtro.categoria) params.categoria = filtro.categoria;
    if (filtro.q) params.q = filtro.q;
    const datos = await api.productos(params);
    const firma = JSON.stringify(datos) + "|" + carrito.cantidadTotal();
    productos = datos.items;
    if (forzar || firma !== ultimaFirma) {
      ultimaFirma = firma;
      pintar(datos, avisar);
      alCambiar(datos.items);
    }
    estado.textContent = `● En vivo · actualizado ${new Date().toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
    estado.style.color = "#1f8a4c";
  } catch (e) {
    estado.textContent = "● Sin conexión con el catálogo, reintentando…";
    estado.style.color = "#b42318";
  }
}

export function iniciarCatalogo(avisar, cuandoCambia) {
  alCambiar = cuandoCambia;
  const params = new URLSearchParams(location.search);
  if (["cosmeticos", "peluches"].includes(params.get("categoria"))) filtro.categoria = params.get("categoria");
  const chips = [...document.querySelectorAll(".chip[data-cat]")];
  const marcar = () => chips.forEach((c) => c.setAttribute("aria-selected", String(c.dataset.cat === filtro.categoria)));
  chips.forEach((c) => c.addEventListener("click", () => { filtro.categoria = c.dataset.cat; filtro.pagina = 1; marcar(); cargar(avisar, true); }));
  marcar();
  let espera;
  for (const id of ["buscar", "buscar-movil"]) {
    document.getElementById(id).addEventListener("input", (ev) => {
      clearTimeout(espera);
      espera = setTimeout(() => { filtro.q = ev.target.value.trim(); filtro.pagina = 1; cargar(avisar, true); }, 300);
    });
  }
  carrito.suscribir(() => cargar(avisar, true));
  const ciclo = () => { if (!document.hidden) cargar(avisar); };
  temporizador = setInterval(ciclo, CONFIG.refrescoCatalogoMs); // "en vivo": WhatsApp cambia el catálogo -> aquí aparece solo
  document.addEventListener("visibilitychange", ciclo);
  return () => clearInterval(temporizador);
}
