#!/usr/bin/env bash
# Configura los secretos del servidor remoto en Vercel y sube tus tokens de Garmin al Blob privado.
# Correlo vos, desde esta carpeta, después de `uv run --script login.py`:
#   ./setup_vercel.sh            -> todo (secreto OAuth, contraseña, tokens, deploy)
#   ./setup_vercel.sh tokens     -> solo volver a subir los tokens de Garmin
#   ./setup_vercel.sh password   -> solo cambiar la contraseña de dueño (y redeploy)
#   ./setup_vercel.sh revoke     -> rotar OAUTH_SECRET: invalida todas las conexiones (y redeploy)
#
# Para otro servidor (otra persona), agregá el nombre de su proyecto de Vercel al final:
#   ./setup_vercel.sh all her-garmin-connect
# Usa .vercel/<proyecto>.json y guarda sus tokens en ~/.garminconnect-<proyecto>, sin tocar los tuyos.
set -euo pipefail
cd "$(dirname "$0")"

step="${1:-all}"
project="${2:-}"

if [[ -n "$project" ]]; then
  link=".vercel/$project.json"
  [[ -f "$link" ]] || { echo "No encuentro $link (vínculo del proyecto $project)"; exit 1; }
  # Estas variables tienen prioridad sobre .vercel/project.json en la CLI de Vercel
  VERCEL_PROJECT_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["projectId"])' "$link")"
  VERCEL_ORG_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["orgId"])' "$link")"
  export VERCEL_PROJECT_ID VERCEL_ORG_ID
  export GARMINTOKENS="$HOME/.garminconnect-$project"
else
  project="my-garmin-connect"
fi
TOKENS_FILE="${GARMINTOKENS:-$HOME/.garminconnect}/garmin_tokens.json"
echo "Proyecto: $project"

garmin_login() {
  [[ -f "$TOKENS_FILE" ]] && return 0
  echo "→ Login de Garmin (la cuenta de quien va a usar $project)"
  uv run -q --script login.py
}

set_env() {  # set_env NOMBRE VALOR  (producción, marcado como sensible)
  printf '%s' "$2" | vercel env add "$1" --environment production --sensitive --force >/dev/null 2>&1 \
    || { echo "  ✗ No pude configurar $1 en Vercel"; exit 1; }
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
  local log; log="$(mktemp)"
  if ! vercel deploy --prod --yes >"$log" 2>&1; then
    echo "  ✗ Falló el deploy:"; tail -20 "$log"; rm -f "$log"; exit 1
  fi
  rm -f "$log"
  echo "  ✓ listo: https://$project.vercel.app/mcp"
}

case "$step" in
  all)      garmin_login; oauth_secret; owner_password; upload_tokens; deploy ;;
  tokens)   garmin_login; upload_tokens ;;
  password) owner_password; deploy ;;
  revoke)   oauth_secret; deploy ;;
  *) echo "Uso: $0 [all|tokens|password|revoke] [proyecto]"; exit 1 ;;
esac
