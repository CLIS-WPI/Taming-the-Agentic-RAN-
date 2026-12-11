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

# Bidirectional echo / health / continuous UDP load API for Stage 0–3
python3 - <<'PY' &
import json, os, socket, struct, time, threading, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UE1 = os.environ.get("UE1_PDU_IP", "10.45.0.2")
UE2 = os.environ.get("UE2_PDU_IP", "10.45.0.3")

_lock = threading.Lock()
_load = {
    "ue1_dst": UE1,
    "ue2_dst": UE2,
    "ue1_mbps": 0.0,
    "ue2_mbps": 0.0,
    "port": 9105,
}


def _udp_blast(dst: str, port: int, duration_s: float, payload: int = 1200) -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    data = b"x" * payload
    t0 = time.time()
    n = 0
    while time.time() - t0 < duration_s:
        try:
            sock.sendto(data, (dst, port))
            n += 1
        except OSError:
            time.sleep(0.001)
    sock.close()
    return n


def _load_loop() -> None:
    """Pace UDP DL to both UE PDUs at the configured Mbps targets."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 * 1024 * 1024)
    payload = b"x" * 1200
    tick = 0.02  # 20 ms
    while True:
        with _lock:
            cfg = dict(_load)
        port = int(cfg["port"])
        for key_dst, key_mbps in (("ue1_dst", "ue1_mbps"), ("ue2_dst", "ue2_mbps")):
            mbps = float(cfg.get(key_mbps) or 0.0)
            dst = str(cfg.get(key_dst) or "")
            if mbps <= 0.0 or not dst:
                continue
            # bytes this tick
            nbytes = mbps * 1e6 / 8.0 * tick
            n_pkts = max(1, int(nbytes / len(payload)))
            for _ in range(n_pkts):
                try:
                    sock.sendto(payload, (dst, port))
                except OSError:
                    break
        time.sleep(tick)


threading.Thread(target=_load_loop, daemon=True).start()


def _owd_sender() -> None:
    """Timestamped downlink probe. The UE records arrival on tun_srsue."""
    port = int(os.environ.get("OWD_UDP_PORT", "9103"))
    period = float(os.environ.get("OWD_PERIOD_S", "0.05"))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq = 0
    while True:
        try:
            sock.sendto(struct.pack("!Id", seq & 0xFFFFFFFF, time.time()), (UE1, port))
        except OSError:
            pass
        seq += 1
        time.sleep(period)


threading.Thread(target=_owd_sender, daemon=True).start()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def _json(self, code, body):
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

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
        elif self.path.startswith("/udp_load"):
            with _lock:
                body = {"ok": True, **_load}
        self._json(200, body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw.decode() or "{}")
        except Exception:
            data = {}
        if self.path.startswith("/udp_blast"):
            dst = str(data.get("dst") or UE1)
            port = int(data.get("port") or 9105)
            dur = float(data.get("duration_s") or 5.0)
            payload = int(data.get("payload") or 1200)
            sent = _udp_blast(dst, port, dur, payload)
            self._json(200, {"ok": True, "dst": dst, "port": port, "sent": sent, "duration_s": dur})
            return
        if self.path.startswith("/udp_load"):
            with _lock:
                if "ue1_mbps" in data:
                    _load["ue1_mbps"] = float(data["ue1_mbps"])
                if "ue2_mbps" in data:
                    _load["ue2_mbps"] = float(data["ue2_mbps"])
                if "ue1_dst" in data:
                    _load["ue1_dst"] = str(data["ue1_dst"])
                if "ue2_dst" in data:
                    _load["ue2_dst"] = str(data["ue2_dst"])
                if "port" in data:
                    _load["port"] = int(data["port"])
                body = {"ok": True, **_load}
            self._json(200, body)
            return
        self._json(404, {"error": "not found"})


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
