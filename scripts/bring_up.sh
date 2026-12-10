#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

echo "[bring_up] ensuring external network ollama_default exists"
docker network inspect ollama_default >/dev/null

echo "[bring_up] building + starting AURA v2 stack"
docker compose build
docker compose up -d

echo "[bring_up] waiting for health…"
for i in $(seq 1 60); do
  if docker compose exec -T aura-arbiter curl -sf http://127.0.0.1:8080/health >/dev/null 2>&1 \
     && docker compose exec -T ue1 python3 /app/health.py >/dev/null 2>&1 \
     && docker compose exec -T ue2 python3 /app/health.py >/dev/null 2>&1; then
    echo "[bring_up] stack healthy"
    docker compose ps
    exit 0
  fi
  sleep 2
done
echo "[bring_up] timeout waiting for health" >&2
docker compose ps
docker compose logs --tail=40
exit 1
