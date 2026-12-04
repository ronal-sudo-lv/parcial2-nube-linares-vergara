#!/usr/bin/env bash
# Genera P2_G01_Linares_Vergara.zip limpio y verificado.
# Uso:   bash scripts/empaquetar.sh /ruta/al/Documento_Tecnico_P2.pdf [directorio_de_salida]
# Salida: <directorio_de_salida>/P2_G01_Linares_Vergara.zip (por defecto, el directorio padre del repositorio)
set -euo pipefail

NOMBRE="P2_G01_Linares_Vergara"
RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PDF="${1:-}"
SALIDA="$(cd "${2:-$RAIZ/..}" && pwd)"
ZIP="$SALIDA/$NOMBRE.zip"

[ -n "$PDF" ] && [ -f "$PDF" ] || { echo "ERROR: indica la ruta del PDF del documento técnico. Uso: bash scripts/empaquetar.sh Documento.pdf" >&2; exit 1; }
command -v zip >/dev/null || { echo "ERROR: instala zip (sudo apt install zip)" >&2; exit 1; }

STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
DEST="$STAGE/$NOMBRE"; mkdir -p "$DEST"

# 1) Copia el árbol sin archivos prohibidos (.env real, .venv, cachés, .bak, bases locales, zips)
tar -C "$RAIZ" \
  --exclude='./infra/.env' --exclude='.env' --exclude='.venv' --exclude='venv' --exclude='.git' \
  --exclude='__pycache__' --exclude='.pytest_cache' --exclude='.ruff_cache' --exclude='node_modules' \
  --exclude='*.pyc' --exclude='*.bak' --exclude='*.orig' --exclude='*.swp' --exclude='*.db' \
  --exclude='*.log' --exclude='*.zip' --exclude='.DS_Store' --exclude='*.pem' --exclude='*.key' \
  -cf - . | tar -C "$DEST" -xf -
cp "$PDF" "$DEST/$(basename "$PDF")"

# 2) Estructura exigida
falta=0
req=( docs/diagramas docs/DECLARACION_HERRAMIENTAS.md docs/GUION_SUSTENTACION.md evidencias services/pedidos-service/app \
      services/pagos-service/app services/notificaciones-ops-service/app infra/docker-compose.yml infra/init-schemas.sql infra/.env.example README.md )
for r in "${req[@]}"; do [ -e "$DEST/$r" ] || { echo "FALTA: $r"; falta=1; }; done
for d in c4-nivel1-contexto c4-nivel2-contenedores secuencia-flujo-feliz secuencia-flujo-falla der-esquemas; do
  for ext in mmd puml drawio; do [ -s "$DEST/docs/diagramas/$d.$ext" ] || { echo "FALTA: docs/diagramas/$d.$ext"; falta=1; }; done
done
[ -n "$(ls -A "$DEST/evidencias" | grep -v '^LEEME.md$' || true)" ] || echo "AVISO: evidencias/ solo tiene LEEME.md; agrega tus capturas antes de entregar."
[ "$falta" -eq 0 ] || { echo "ERROR: estructura incompleta" >&2; exit 1; }

# 3) Archivos prohibidos y secretos
prohibidos="$(find "$DEST" \( -name '.env' -o -name '.venv' -o -name 'venv' -o -name '*.bak' -o -name '*.orig' -o -name '*.swp' -o -name '__pycache__' -o -name '.pytest_cache' -o -name '*.db' -o -name '*.pem' -o -name '*.key' \) )"
[ -z "$prohibidos" ] || { echo "ERROR: archivos prohibidos:"; echo "$prohibidos"; exit 1; }
if grep -rIlE 'BEGIN (RSA |EC )?PRIVATE KEY|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9]{20,}' "$DEST" 2>/dev/null; then
  echo "ERROR: posible credencial real en los archivos listados" >&2; exit 1; fi
if grep -E '^(TRELLO_API_KEY|TRELLO_TOKEN)=.+' "$DEST/infra/.env.example" >/dev/null; then echo "ERROR: .env.example trae credenciales de Trello" >&2; exit 1; fi

# 4) Comprime y verifica
rm -f "$ZIP"; (cd "$STAGE" && zip -qrX "$ZIP" "$NOMBRE")
unzip -tq "$ZIP" >/dev/null && echo "OK: $ZIP ($(du -h "$ZIP" | cut -f1), $(unzip -Z1 "$ZIP" | grep -vc '/$') archivos)"
unzip -Z1 "$ZIP" | grep -E "(\.pdf|docs/diagramas/[^/]+\.(mmd|puml|drawio)|DECLARACION|GUION|evidencias/)" | sed 's/^/  /'
