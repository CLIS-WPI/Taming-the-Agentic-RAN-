#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
UE1=10.28.0.21
UE2=10.28.0.22
echo "[check] Core → UE ping"
docker compose exec -T core-5g ping -c1 -W1 "$UE1" >/dev/null
docker compose exec -T core-5g ping -c1 -W1 "$UE2" >/dev/null
echo "[check] bidirectional HTTP echo"
docker compose exec -T core-5g curl -sf "http://127.0.0.1:8081/echo_check?target=${UE1}" | grep -Eq '"ok":\s*true'
docker compose exec -T core-5g curl -sf "http://127.0.0.1:8081/echo_check?target=${UE2}" | grep -Eq '"ok":\s*true'
echo "[check] OK"
