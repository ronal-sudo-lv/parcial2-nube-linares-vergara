#!/bin/sh
# Genera js/env.js desde variables de entorno (las lee el NAVEGADOR, por eso son URLs del host: localhost:8001...).
set -eu
destino=/usr/share/nginx/html/js/env.js
seguro() {  # solo caracteres de URL/números: evita inyectar JavaScript por una variable mal escrita
  case "$1" in
    *[!A-Za-z0-9:/._-]*) echo "40-env.sh: valor inválido en $2" >&2; exit 1 ;;
  esac
  printf '%s' "$1"
}
{
  echo "window.__ENV__ = {"
  echo "  CATALOGO_API: \"$(seguro "${CATALOGO_API:-http://localhost:8001}" CATALOGO_API)\","
  echo "  PEDIDOS_API: \"$(seguro "${PEDIDOS_API:-http://localhost:8002}" PEDIDOS_API)\","
  echo "  PAGOS_API: \"$(seguro "${PAGOS_API:-http://localhost:8003}" PAGOS_API)\","
  echo "  REFRESCO_CATALOGO_MS: \"$(seguro "${REFRESCO_CATALOGO_MS:-5000}" REFRESCO_CATALOGO_MS)\","
  echo "  REFRESCO_PEDIDO_MS: \"$(seguro "${REFRESCO_PEDIDO_MS:-3000}" REFRESCO_PEDIDO_MS)\","
  echo "  WHATSAPP_TIENDA: \"$(seguro "${WHATSAPP_TIENDA:-}" WHATSAPP_TIENDA)\""
  echo "};"
} > "$destino"
