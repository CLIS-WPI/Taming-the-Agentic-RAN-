#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

echo "=== RF verification gate ==="
echo "[1] Attachment / PDU IPs"
for c in aura-ue1 aura-ue2; do
  echo "--- $c ---"
  docker exec "$c" ip -4 addr show tun_srsue || true
done

echo "[2] Bidirectional echo (UPF/harness ↔ UE PDUs)"
docker compose -f docker-compose.yml -f docker-compose.rf.yml exec -T core-5g \
  curl -sf "http://127.0.0.1:8081/echo_check?target=10.45.0.2" | tee /tmp/echo_ue1.json
docker compose -f docker-compose.yml -f docker-compose.rf.yml exec -T core-5g \
  curl -sf "http://127.0.0.1:8081/echo_check?target=10.45.0.3" | tee /tmp/echo_ue2.json
grep -Eq '"ok":\s*true' /tmp/echo_ue1.json
grep -Eq '"ok":\s*true' /tmp/echo_ue2.json
echo "echo OK"

echo "[3] Stage 0 actuator validation"
docker compose -f docker-compose.yml -f docker-compose.rf.yml exec -T harness \
  python /harness/run_experiments.py --stage 0 --quick | tee /results/stage0_rf_console.txt || \
docker compose -f docker-compose.yml -f docker-compose.rf.yml exec -T harness \
  python /harness/run_experiments.py --stage 0 --quick | tee results/stage0_rf_console.txt

echo "=== done ==="
cat results/stage0_calibration.json 2>/dev/null || true
