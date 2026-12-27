#!/usr/bin/env bash
# Start n8n (port 5678) and the API + dashboard (port 8000) locally. Ctrl+C stops both.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
N8N_DIR="${N8N_DIR:-$HOME/.local/share/n8n-local}"
TOKEN="$(grep -E '^INTERNAL_TOKEN=' "$ROOT/.env" 2>/dev/null | cut -d= -f2- || true)"
TOKEN="${TOKEN:-dev-internal-token}"
# Keep the embedding model out of /tmp so it survives reboots/cleanup (gitignored via backend/var/).
export FASTEMBED_CACHE_PATH="${FASTEMBED_CACHE_PATH:-$ROOT/backend/var/fastembed_cache}"
mkdir -p "$FASTEMBED_CACHE_PATH"

(
  cd "$N8N_DIR"
  N8N_USER_FOLDER="$N8N_DIR/data" N8N_DIAGNOSTICS_ENABLED=false N8N_PORT=5678 \
  API_BASE=http://localhost:8000 INTERNAL_TOKEN="$TOKEN" N8N_BLOCK_ENV_ACCESS_IN_NODE=false \
  N8N_WEBHOOK_URL=http://localhost:5678/ N8N_SECURE_COOKIE=false GENERIC_TIMEZONE=UTC \
  exec node_modules/.bin/n8n start
) > "$N8N_DIR/n8n.log" 2>&1 &
N8N_PID=$!
trap 'kill $N8N_PID 2>/dev/null' EXIT

echo "Starting n8n (log: $N8N_DIR/n8n.log) ..."
until curl -sf localhost:5678/healthz >/dev/null; do sleep 2; done
echo "n8n ready:      http://localhost:5678"
echo "Sign in:        http://localhost:8000/login   (Ctrl+C to stop both)"
echo "Logins:         backend/var/demo-credentials.txt  (create with: cd backend && .venv/bin/python -m scripts.create_users)"

cd "$ROOT/backend"
N8N_INTAKE_WEBHOOK=http://localhost:5678/webhook/maternal-intake \
  .venv/bin/uvicorn app.main:create_app --factory --port 8000
