#!/usr/bin/env bash
set -euo pipefail

MODE="${AURA_MODE:-rf}"
if [[ "$MODE" != "rf" ]]; then
  echo "[core-5g] AURA_MODE=$MODE → lightweight UPF sim"
  exec /scripts/entrypoint.sh
fi

echo "[core-5g] AURA_MODE=rf starting Open5GS"
export OPEN5GS_IP="${OPEN5GS_IP:-10.28.0.10}"
export UPF_ADVERTISE_IP="${UPF_ADVERTISE_IP:-$OPEN5GS_IP}"
export MONGODB_IP="${MONGODB_IP:-127.0.0.1}"
export UE_IP_BASE="${UE_IP_BASE:-10.45.0}"
export SUBSCRIBER_DB="${SUBSCRIBER_DB:-subscriber_db.csv}"
export NETWORK_NAME_FULL="${NETWORK_NAME_FULL:-AURA}"
export NETWORK_NAME_SHORT="${NETWORK_NAME_SHORT:-AURA}"
export DEBUG="${DEBUG:-false}"
export UE1_PDU_IP="${UE1_PDU_IP:-10.45.0.2}"
export UE2_PDU_IP="${UE2_PDU_IP:-10.45.0.3}"

# Bidirectional echo / health API used by Stage 0 and compose checks
python3 - <<'PY' &
import json, os, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
UE1 = os.environ.get("UE1_PDU_IP", "10.45.0.2")
UE2 = os.environ.get("UE2_PDU_IP", "10.45.0.3")

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def do_GET(self):
        body = {
            "status": "ok",
            "ok": True,
            "mode": "rf",
            "ue1": UE1,
            "ue2": UE2,
            "ts_ms": int(time.time() * 1000),
        }
        if self.path.startswith("/echo_check"):
            from urllib.parse import parse_qs, urlparse
            target = parse_qs(urlparse(self.path).query).get("target", [UE1])[0]
            ok, detail = False, ""
            try:
                with urllib.request.urlopen(f"http://{target}:8088/echo", timeout=2) as r:
                    detail = r.read().decode()
                    ok = True
            except Exception as exc:  # noqa: BLE001
                detail = str(exc)
            body = {"ok": ok, "target": target, "detail": detail}
        elif self.path.startswith("/health"):
            pass
        b = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

ThreadingHTTPServer(("0.0.0.0", 8081), H).serve_forever()
PY

cd /open5gs
./open5gs_entrypoint.sh 5gc -c open5gs-5gc.yml &
CORE_PID=$!

# Wait for mongo then stamp slice SDs / static IPs
for i in $(seq 1 60); do
  if python3 /open5gs/provision_slices.py; then
    break
  fi
  sleep 2
done

# Extra UPF NAT toward aura-net (in case harness reaches UE PDUs)
iptables -t nat -C POSTROUTING -s 10.45.0.0/16 ! -o ogstun -j MASQUERADE 2>/dev/null \
  || iptables -t nat -A POSTROUTING -s 10.45.0.0/16 ! -o ogstun -j MASQUERADE
# Route aura-net hosts into UE PDUs via ogstun when needed
ip route replace 10.45.0.0/16 dev ogstun 2>/dev/null || true

wait $CORE_PID
