#!/usr/bin/env bash
set -euo pipefail
curl -sf http://127.0.0.1:8081/health >/dev/null || curl -sf http://127.0.0.1:8081/ >/dev/null
# AMF SBI / NGAP process alive
pgrep -f open5gs-amfd >/dev/null || pgrep -f "5gc" >/dev/null
exit 0
