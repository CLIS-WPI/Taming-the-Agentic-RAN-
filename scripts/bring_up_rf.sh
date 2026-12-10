#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export AURA_MODE=rf
echo "[bring_up_rf] building + starting real 5G SA stack (Open5GS + OCUDU + srsUE)"
docker compose -f docker-compose.yml -f docker-compose.rf.yml build
docker compose -f docker-compose.yml -f docker-compose.rf.yml up -d
echo "[bring_up_rf] waiting for UE attachments (tun_srsue)…"
for i in $(seq 1 90); do
  u1=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' aura-ue1 2>/dev/null || echo missing)
  u2=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' aura-ue2 2>/dev/null || echo missing)
  echo "  ue1=$u1 ue2=$u2"
  if [[ "$u1" == "healthy" && "$u2" == "healthy" ]]; then
    echo "[bring_up_rf] both UEs attached"
    ./scripts/verify_rf.sh
    exit 0
  fi
  sleep 5
done
echo "[bring_up_rf] timeout — dumping logs" >&2
docker compose -f docker-compose.yml -f docker-compose.rf.yml ps
docker compose -f docker-compose.yml -f docker-compose.rf.yml logs --tail=80 core-5g ocudu-gnb ue1 ue2 zmq-broker
exit 1
