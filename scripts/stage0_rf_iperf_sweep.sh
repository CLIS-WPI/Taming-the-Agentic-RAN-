#!/usr/bin/env bash
# Real iperf3 UDP DL sweep for AURA_MODE=rf Stage 0 reporting (does not modify harness).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-results/stage0_rf_iperf_sweep.json}"
mkdir -p "$(dirname "$OUT")"

python3 - <<'PY' | tee "$OUT"
import json, subprocess, time, os

def sh(cmd):
    return subprocess.check_output(cmd, shell=True, text=True)

def force(q1, q2, C):
    body = json.dumps({"q1": q1, "q2": q2, "C": C})
    sh(f"curl -sf -X POST http://10.28.0.40:8080/admin/force -H 'Content-Type: application/json' -d '{body}'")

def iperf_dl(mbps_offer=80, t=8):
    # from UPF (core) toward UE1 PDU
    out = sh(
        f"docker exec aura-core-5g iperf3 -c 10.45.0.2 -u -b {mbps_offer}M -t {t} -p 5201 -i 1 2>&1 || true"
    )
    rx = None
    for line in out.splitlines():
        if "receiver" in line and "Mbits/sec" in line:
            parts = line.split()
            for i, p in enumerate(parts):
                if p == "Mbits/sec" and i > 0:
                    try:
                        rx = float(parts[i - 1])
                    except Exception:
                        pass
    return rx, out

rows = []
for q in (13, 38):
    force(q, 8, min(51, q + 8))
    time.sleep(2)
    rx, raw = iperf_dl()
    grant = json.loads(sh("curl -sf http://10.28.0.11:9000/grant"))
    rows.append({"q1": q, "iperf_rx_mbps": rx, "grant": grant})
    print(json.dumps(rows[-1]))

# OWD sample from UE1 probe
try:
    m = json.loads(sh("curl -sf http://10.28.0.21:8088/metrics"))
except Exception as exc:
    m = {"error": str(exc)}

report = {
    "rows": rows,
    "ratio": (rows[1]["iperf_rx_mbps"] or 0) / max(1e-6, (rows[0]["iperf_rx_mbps"] or 1e-6)),
    "ue1_metrics": m,
}
print(json.dumps(report, indent=2))
open(os.environ.get("OUT", "results/stage0_rf_iperf_sweep.json"), "w").write(json.dumps(report, indent=2))
PY
