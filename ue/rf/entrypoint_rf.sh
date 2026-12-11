#!/usr/bin/env bash
set -euo pipefail

UE_ID="${UE_ID:-1}"
MODE="${AURA_MODE:-rf}"

if [[ "$MODE" != "rf" ]]; then
  echo "[ue${UE_ID}] AURA_MODE=$MODE → probe-only sim entrypoint"
  exec /app/entrypoint.sh
fi

CFG_SRC="/etc/srsran/ue${UE_ID}.conf.tmpl"
CFG="/tmp/ue${UE_ID}.conf"
cp "$CFG_SRC" "$CFG"

echo "[ue${UE_ID}] starting srsue (5G-SA ZMQ) + probes"
# iperf3 + OWD probe on tun_srsue once up (restart loop — probe must survive)
(
  for i in $(seq 1 120); do
    if ip link show tun_srsue >/dev/null 2>&1; then
      ADDR=$(ip -4 -o addr show tun_srsue | awk '{print $4}' | cut -d/ -f1 || true)
      echo "[ue${UE_ID}] tun_srsue up addr=${ADDR}"
      # Keep PDU MTU conservative for ZMQ RF (avoid IP frag stalls)
      ip link set tun_srsue mtu 1300 || true
      iperf3 -s -D -p 5201 ${ADDR:+-B "$ADDR"} || true
      break
    fi
    sleep 2
  done
  export BIND_DEV=tun_srsue
  export BIND_ADDR="0.0.0.0"
  export UE_ID ROLE GNB_ADDR CORE_ADDR AURA_MODE
  while true; do
    python3 /app/owd_probe.py >>"/results/ue${UE_ID}_probe.log" 2>&1 || true
    echo "[ue${UE_ID}] probe exited — restarting" >>"/results/ue${UE_ID}_probe.log"
    sleep 1
  done
) &

exec srsue "$CFG"
