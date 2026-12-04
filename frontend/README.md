# frontend — Tienda «Dulce Capricho» (cosméticos y peluches)

HTML5 + Tailwind CSS (CDN con versión fija) + JavaScript modular (ES modules), servido por Nginx.
Sin Node en ejecución ni en construcción.

| Archivo | Rol |
|---|---|
| `js/config.js` / `js/env.js` | URLs de las APIs (las ve el navegador: `localhost:8001/8002/8003`) |
| `js/api.js` | `fetch` + token de invitado (`POST /auth/guest` en pedidos-service) |
| `js/catalogo.js` | Catálogo en vivo: sondeo cada 5 s; solo repinta si algo cambió |
| `js/store.js` | Carrito en `localStorage` y último pedido |
| `js/checkout.js` | Pedido → sesión de pago → comprobante y seguimiento |
| `js/main.js` | Orquestación y carrito lateral |

Reglas de seguridad aplicadas: todo texto de producto se inserta con `textContent` (los nombres pueden venir de
WhatsApp, nunca se interpretan como HTML); `imagen_url` solo admite rutas relativas o `http(s)`; el monto nunca lo
decide el navegador (pedidos valida cada precio contra el catálogo y pagos toma el total del pedido).

Sin Internet: el CDN de Tailwind no carga; genera el CSS una vez con el CLI standalone (binario único, sin Node):
`tailwindcss -i in.css -o css/tailwind.css --minify` y cambia la etiqueta `<script src="https://cdn.tailwindcss.com…">`
por `<link rel="stylesheet" href="/css/tailwind.css">`.

Fotos subidas por WhatsApp: se guardan en `frontend/img/uploads/` (volumen compartido con notificaciones-ops-service).
