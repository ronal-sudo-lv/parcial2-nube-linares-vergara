import { CONFIG } from "./config.js";

const CLAVE_TOKEN = "tc_token";

export class ApiError extends Error {
  constructor(status, codigo, mensaje, detalle = {}) {
    super(mensaje);
    this.status = status;
    this.codigo = codigo;
    this.detalle = detalle;
  }
}

/** Interpreta los dos formatos de error del backend: {detail: str|{codigo,mensaje,...}} y {codigo,mensaje,detalle}. */
async function aError(resp) {
  let cuerpo = {};
  try { cuerpo = await resp.json(); } catch { /* sin cuerpo */ }
  const d = cuerpo.detail;
  if (d && typeof d === "object") return new ApiError(resp.status, d.codigo || `HTTP_${resp.status}`, d.mensaje || "Error", d);
  if (cuerpo.codigo) return new ApiError(resp.status, cuerpo.codigo, cuerpo.mensaje || "Error", cuerpo.detalle || {});
  return new ApiError(resp.status, `HTTP_${resp.status}`, typeof d === "string" ? d : `Error ${resp.status}`);
}

async function pedir(base, ruta, { metodo = "GET", cuerpo, token } = {}) {
  const headers = { Accept: "application/json" };
  if (cuerpo !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  let resp;
  try {
    resp = await fetch(base + ruta, { method: metodo, headers, body: cuerpo !== undefined ? JSON.stringify(cuerpo) : undefined });
  } catch {
    throw new ApiError(0, "SIN_CONEXION", "No se pudo conectar con el servidor. ¿Están levantados los servicios?");
  }
  if (!resp.ok) throw await aError(resp);
  return resp.status === 204 ? null : resp.json();
}

function leerToken() {
  try {
    const t = JSON.parse(localStorage.getItem(CLAVE_TOKEN) || "null");
    if (t && t.access_token && t.expira > Date.now() + 60_000) return t;
  } catch { /* storage bloqueado o corrupto */ }
  return null;
}

/** Token de invitado (rol cliente) emitido por pedidos-service; se reutiliza hasta que esté por vencer. */
export async function obtenerToken() {
  const guardado = leerToken();
  if (guardado) return guardado.access_token;
  const t = await pedir(CONFIG.pedidos, "/auth/guest", { metodo: "POST" });
  try { localStorage.setItem(CLAVE_TOKEN, JSON.stringify({ ...t, expira: Date.now() + t.expires_in * 1000 })); } catch { /* ignorar */ }
  return t.access_token;
}

export const olvidarToken = () => { try { localStorage.removeItem(CLAVE_TOKEN); } catch { /* ignorar */ } };

export const api = {
  productos: (params) => pedir(CONFIG.catalogo, `/productos?${new URLSearchParams(params)}`),
  async crearPedido(items) {
    return pedir(CONFIG.pedidos, "/orders", { metodo: "POST", token: await obtenerToken(), cuerpo: { items } });
  },
  async obtenerPedido(id) {
    return pedir(CONFIG.pedidos, `/orders/${id}`, { token: await obtenerToken() });
  },
  async crearSesionPago(pedidoId) {
    return pedir(CONFIG.pagos, "/pagos/checkout-session", { metodo: "POST", token: await obtenerToken(), cuerpo: { pedido_id: pedidoId } });
  },
  async simularPago(sesionId, resultado) {
    return pedir(CONFIG.pagos, `/pagos/checkout-session/${sesionId}/simular`, { metodo: "POST", token: await obtenerToken(), cuerpo: { resultado } });
  },
};
