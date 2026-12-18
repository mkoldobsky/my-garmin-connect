#!/usr/bin/env bash
# Configura los secretos del servidor remoto en Vercel y sube tus tokens de Garmin al Blob privado.
# Correlo vos, desde esta carpeta, después de `uv run --script login.py`:
#   ./setup_vercel.sh            -> todo (secreto OAuth, contraseña, tokens, deploy)
#   ./setup_vercel.sh tokens     -> solo volver a subir los tokens de Garmin
#   ./setup_vercel.sh password   -> solo cambiar la contraseña de dueño (y redeploy)
#   ./setup_vercel.sh revoke     -> rotar OAUTH_SECRET: invalida todas las conexiones (y redeploy)
set -euo pipefail
cd "$(dirname "$0")"

TOKENS_FILE="${GARMINTOKENS:-$HOME/.garminconnect}/garmin_tokens.json"
step="${1:-all}"

set_env() {  # set_env NOMBRE VALOR  (producción, marcado como sensible)
  printf '%s' "$2" | vercel env add "$1" --environment production --sensitive --force >/dev/null 2>&1
  echo "  ✓ $1 configurado"
}

oauth_secret() {
  echo "→ Generando OAUTH_SECRET nuevo"
  set_env OAUTH_SECRET "$(openssl rand -hex 32)"
}

owner_password() {
  echo "→ Contraseña de dueño (la vas a escribir cuando Claude se conecte; mínimo 12 caracteres)"
  while true; do
    read -rsp "  Contraseña: " p1; echo
    read -rsp "  Repetila:   " p2; echo
    if [[ "$p1" != "$p2" ]]; then echo "  No coinciden, de nuevo."; continue; fi
    if (( ${#p1} < 12 )); then echo "  Muy corta, de nuevo."; continue; fi
    break
  done
  set_env OWNER_PASSWORD "$p1"
  unset p1 p2
}

upload_tokens() {
  echo "→ Subiendo tokens de Garmin al Blob privado"
  [[ -f "$TOKENS_FILE" ]] || { echo "  No encuentro $TOKENS_FILE. Corré primero: uv run --script login.py"; exit 1; }
  tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' RETURN
  vercel env pull "$tmp/env" --environment=production --yes >/dev/null 2>&1
  BLOB_READ_WRITE_TOKEN="$(grep '^BLOB_READ_WRITE_TOKEN=' "$tmp/env" | cut -d= -f2- | tr -d '"')"
  [[ -n "$BLOB_READ_WRITE_TOKEN" ]] || { echo "  No pude leer BLOB_READ_WRITE_TOKEN del proyecto"; exit 1; }
  BLOB_READ_WRITE_TOKEN="$BLOB_READ_WRITE_TOKEN" uv run -q python - "$TOKENS_FILE" <<'PY'
import sys
from vercel.blob import sync as blob
data = open(sys.argv[1], "rb").read()
blob.put_blob("garmin/tokens.json", data, access="private", allow_overwrite=True,
              content_type="application/json", cache_control_max_age=60)
print("  ✓ tokens subidos")
PY
}

deploy() {
  echo "→ Desplegando a producción para aplicar los cambios"
  vercel deploy --prod --yes >/dev/null 2>&1
  echo "  ✓ listo: https://my-garmin-connect.vercel.app/mcp"
}

case "$step" in
  all)      oauth_secret; owner_password; upload_tokens; deploy ;;
  tokens)   upload_tokens ;;
  password) owner_password; deploy ;;
  revoke)   oauth_secret; deploy ;;
  *) echo "Uso: $0 [all|tokens|password|revoke]"; exit 1 ;;
esac
