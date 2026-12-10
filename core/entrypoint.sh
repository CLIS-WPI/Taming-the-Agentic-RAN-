#!/usr/bin/env bash
set -euo pipefail

echo "[core-5g] starting lightweight UPF/Core sim (slices/DNNs: ${DNN1:-urllc}, ${DNN2:-embb})"
# Ensure loopback / forwarding friendly for health probes
sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true

exec python3 /core/upf_sim.py
