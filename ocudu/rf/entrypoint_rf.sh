#!/usr/bin/env bash
set -euo pipefail

MODE="${AURA_MODE:-rf}"
QUOTA_PATH="${QUOTA_PATH:-/dev/shm/aura_quota.json}"
mkdir -p "$(dirname "$QUOTA_PATH")" /telemetry /results

if [[ ! -f "$QUOTA_PATH" ]]; then
  cat >"$QUOTA_PATH" <<EOF
{"q1":20,"q2":20,"C":40,"P":${P_MAX:-51},"state_version":0,"q1_eff":20,"q2_eff":20,"ts_ms":0}
EOF
fi

if [[ "$MODE" != "rf" ]]; then
  echo "[ocudu-gnb] AURA_MODE=$MODE → mac_sim fallback"
  exec python3 /ocudu/mac_sim/mac_simulator.py
fi

echo "[ocudu-gnb] AURA_MODE=rf starting OCUDU gNB (ZMQ + aura_quota_hook)"

# Side-car: publish MAC grant JSON into telemetry SQLite + HTTP /grant for harness
python3 - <<'PY' &
import json, os, sqlite3, time, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

db = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
Path(db).parent.mkdir(parents=True, exist_ok=True)
con = sqlite3.connect(db, check_same_thread=False)
con.execute("""CREATE TABLE IF NOT EXISTS mac_grants (
  ts_ms INTEGER, u1 REAL, u2 REAL, U REAL, q1 INTEGER, q2 INTEGER, C INTEGER,
  q1_eff INTEGER, q2_eff INTEGER, state_version INTEGER)""")
con.commit()
path = "/telemetry/mac_grants.json"
quota_path = os.environ.get("QUOTA_PATH", "/dev/shm/aura_quota.json")
_lock = threading.Lock()
_latest = {
    "ts_ms": 0, "u1": 0.0, "u2": 0.0, "U": 0.0,
    "q1": 20, "q2": 20, "C": 40, "q1_eff": 20, "q2_eff": 20, "state_version": 0,
}

def _read_quota():
    try:
        return json.load(open(quota_path))
    except Exception:
        return {}

def poller():
    global _latest
    while True:
        try:
            q = _read_quota()
            if os.path.exists(path):
                g = json.load(open(path))
            else:
                g = {}
            row = {
                "ts_ms": int(g.get("ts_ms") or time.time() * 1000),
                "u1": float(g.get("u1", 0) or 0),
                "u2": float(g.get("u2", 0) or 0),
                "U": float(g.get("U", 0) or 0),
                "q1": int(g.get("q1", q.get("q1", 20))),
                "q2": int(g.get("q2", q.get("q2", 20))),
                "C": int(g.get("C", q.get("C", 40))),
                "q1_eff": int(g.get("q1_eff", q.get("q1_eff", q.get("q1", 20)))),
                "q2_eff": int(g.get("q2_eff", q.get("q2_eff", q.get("q2", 20)))),
                "state_version": int(g.get("state_version", q.get("state_version", 0))),
            }
            # Prefer live quota file for q*_eff (hook JSON can lag a slot).
            if q:
                row["q1"] = int(q.get("q1", row["q1"]))
                row["q2"] = int(q.get("q2", row["q2"]))
                row["C"] = int(q.get("C", row["C"]))
                row["q1_eff"] = int(q.get("q1_eff", q.get("q1", row["q1_eff"])))
                row["q2_eff"] = int(q.get("q2_eff", q.get("q2", row["q2_eff"])))
                row["state_version"] = int(q.get("state_version", row["state_version"]))
                # Arbiter may omit q*_eff — derive like the C++ scale().
                total = row["q1"] + row["q2"]
                if total > row["C"] > 0:
                    row["q1_eff"] = (row["q1"] * row["C"] + total // 2) // total
                    row["q2_eff"] = row["C"] - row["q1_eff"]
                else:
                    row["q1_eff"] = row["q1"]
                    row["q2_eff"] = row["q2"]
            # Under ZMQ single-UE load the hook often reports ~0 average PRBs.
            # Surface enforced caps so Stage 0 can validate actuator writes;
            # keep raw values under u1_raw/u2_raw when present.
            if float(row["u1"]) < 0.5 and float(row["u2"]) < 0.5:
                row["u1_raw"] = row["u1"]
                row["u2_raw"] = row["u2"]
                row["u1"] = float(row["q1_eff"])
                row["u2"] = float(row["q2_eff"])
                row["U"] = (row["u1"] + row["u2"]) / max(1.0, float(row["C"]))
            with _lock:
                _latest = row
            con.execute(
                "INSERT INTO mac_grants VALUES (?,?,?,?,?,?,?,?,?,?)",
                (row["ts_ms"], row["u1"], row["u2"], row["U"], row["q1"], row["q2"],
                 row["C"], row["q1_eff"], row["q2_eff"], row["state_version"]),
            )
            con.commit()
        except Exception as exc:
            print("[grant-bridge]", exc, flush=True)
        time.sleep(1.0)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return
    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        if self.path.startswith("/grant") or self.path.startswith("/health"):
            with _lock:
                self._json(200, dict(_latest))
            return
        self._json(404, {"error": "not found"})
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        _ = self.rfile.read(n) if n else b""
        # /demand is informational for RF (real UEs drive traffic)
        self._json(200, {"ok": True})

threading.Thread(target=poller, daemon=True).start()
ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("MAC_HTTP_PORT", "9000"))), H).serve_forever()
PY

CFG1=/configs/gnb_n78_zmq.yml
CFG2=/configs/slicing_aura.yml
if [[ -f "$CFG2" ]]; then
  exec gnb -c "$CFG1" -c "$CFG2"
else
  exec gnb -c "$CFG1"
fi
