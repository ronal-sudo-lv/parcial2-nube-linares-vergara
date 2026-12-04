const cop = new Intl.NumberFormat("es-CO", { style: "currency", currency: "COP", maximumFractionDigits: 0 });

/** 34900 | "34900.00" -> "$ 34.900" */
export const formatoCOP = (valor) => cop.format(Number(valor));

/** Crea un elemento DOM con atributos y hijos. Los textos van como textContent: el nombre de un producto
 *  (que puede venir de un mensaje de WhatsApp) NUNCA se interpreta como HTML (sin XSS). */
export function el(tag, atributos = {}, ...hijos) {
  const nodo = document.createElement(tag);
  for (const [k, v] of Object.entries(atributos)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") nodo.className = v;
    else if (k.startsWith("on") && typeof v === "function") nodo.addEventListener(k.slice(2), v);
    else nodo.setAttribute(k, v === true ? "" : v);
  }
  for (const h of hijos.flat()) {
    if (h === null || h === undefined || h === false) continue;
    nodo.append(h instanceof Node ? h : document.createTextNode(String(h)));
  }
  return nodo;
}

/** Solo rutas relativas ("/img/x.svg") o http(s). Evita "javascript:" y similares en imagen_url. */
export function urlImagenSegura(url, origen = location.origin) {
  if (!url) return "/img/oso.svg";
  if (url.startsWith("/") && !url.startsWith("//")) return origen + url;
  try {
    const u = new URL(url);
    return ["http:", "https:"].includes(u.protocol) ? u.href : "/img/oso.svg";
  } catch {
    return "/img/oso.svg";
  }
}
