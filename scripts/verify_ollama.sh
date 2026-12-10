#!/usr/bin/env bash
# Verify connectivity to the EXISTING Ollama container via ollama_default.
set -euo pipefail

OLLAMA_BASE_URL="${OLLAMA_BASE_URL:-http://ollama:11434}"
OLLAMA_MODEL="${OLLAMA_MODEL:-nemotron-3-nano:4b}"

echo "[verify] host curl → published port 11436"
curl -sf http://127.0.0.1:11436/api/tags >/dev/null && echo "  host OK"

if docker compose ps agents >/dev/null 2>&1; then
  echo "[verify] from agents container → ${OLLAMA_BASE_URL}"
  docker compose exec -T agents curl -sf "${OLLAMA_BASE_URL}/api/tags" | head -c 200
  echo
  echo "[verify] chat smoke (${OLLAMA_MODEL})"
  docker compose exec -T agents python3 - <<PY
import json, os, urllib.request
url = os.environ["OLLAMA_BASE_URL"].rstrip("/") + "/api/chat"
body = {
  "model": os.environ.get("OLLAMA_MODEL", "nemotron-3-nano:4b"),
  "stream": False,
  "keep_alive": -1,
  "options": {"temperature": 0.1},
  "messages": [{"role": "user", "content": "Reply with OK"}],
}
req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type":"application/json"})
with urllib.request.urlopen(req, timeout=120) as r:
    data = json.loads(r.read().decode())
print("  model response:", data.get("message", {}).get("content", "")[:120])
PY
else
  echo "[verify] agents service not up yet — start stack first"
fi
