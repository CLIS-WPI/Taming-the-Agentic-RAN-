#!/usr/bin/env bash
set -euo pipefail

UE_ID="${UE_ID:-1}"
ROLE="${ROLE:-latency}"
echo "[ue${UE_ID}] role=$ROLE gnb=${GNB_ADDR:-10.28.0.11}"

# iperf3 server for throughput / load generation peers
iperf3 -s -D -p 5201 || true

exec python3 /app/owd_probe.py
