#!/usr/bin/env bash
set -euo pipefail

QUOTA_PATH="${QUOTA_PATH:-/dev/shm/aura_quota.json}"
mkdir -p "$(dirname "$QUOTA_PATH")" /telemetry /results

if [[ ! -f "$QUOTA_PATH" ]]; then
  cat >"$QUOTA_PATH" <<EOF
{"q1":20,"q2":20,"C":40,"P":${P_MAX:-51},"state_version":0,"q1_eff":20,"q2_eff":20,"ts_ms":0}
EOF
fi

MODE="${AURA_MODE:-sim}"
echo "[ocudu-gnb] AURA_MODE=$MODE quota=$QUOTA_PATH"

if [[ "$MODE" == "rf" ]]; then
  echo "[ocudu-gnb] RF mode: expecting OCUDU binary with aura_quota_hook linked."
  echo "[ocudu-gnb] Falling back to mac_sim side-car if gnb not present."
  if command -v gnb >/dev/null 2>&1; then
    gnb -c /configs/gnb_n78_20mhz.yml &
  fi
fi

exec python3 /ocudu/mac_sim/mac_simulator.py
