#!/usr/bin/env bash
# Dual-UE RF verification: attach, ping, q1 sweep, concurrent quotas
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p results
echo "=== Dual-UE RF verification ==="

echo "[1] Attachment"
for c in aura-ue1 aura-ue2; do
  echo "--- $c ---"
  docker exec "$c" ip -4 addr show tun_srsue || true
done

echo "[2] Concurrent bidirectional ping"
docker exec aura-core-5g ping -c 3 -W 2 10.45.0.2
docker exec aura-core-5g ping -c 3 -W 2 10.45.0.3
docker exec aura-ue1 ping -c 2 -W 2 10.45.0.1
docker exec aura-ue2 ping -c 2 -W 2 10.45.0.1

echo "[3] Real UDP DL sweep q1=13/25/38 (UE1 only)"
python3 - <<'PY'
import json, socket, subprocess, time, urllib.request, threading

def force(q1,q2,C):
    body=json.dumps({"q1":q1,"q2":q2,"C":C}).encode()
    req=urllib.request.Request("http://10.28.0.40:8080/admin/force", data=body,
                               headers={"Content-Type":"application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=5).read()

def blast(dst, port, dur, payload=1200):
    s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4*1024*1024)
    data=b"x"*payload; t0=time.time(); n=0
    while time.time()-t0<dur:
        try:
            s.sendto(data,(dst,port)); n+=1
        except OSError:
            time.sleep(0.001)
    s.close(); return n

def rx(ue_http):
    with urllib.request.urlopen(f"http://{ue_http}:8088/goodput", timeout=3) as r:
        return json.loads(r.read().decode())

def grant():
    with urllib.request.urlopen("http://10.28.0.11:9000/grant", timeout=3) as r:
        return json.loads(r.read().decode())

rows=[]
for q in (13,25,38):
    force(q,8,min(51,q+8)); time.sleep(2)
    # Warm receiver counters, then measure during blast window
    blast("10.45.0.2",9105,5)
    time.sleep(0.5)
    m=rx("10.28.0.21"); g=grant()
    # Second short blast + immediate read for instantaneous rate
    t=threading.Thread(target=blast, args=("10.45.0.2",9105,3))
    t.start(); time.sleep(1.5); m=rx("10.28.0.21"); g=grant(); t.join()
    row={"q1":q,"rx_mbps":m.get("rx_mbps_inst") or m.get("rx_mbps"),
         "u1":g.get("u1"),"u2":g.get("u2"),"q1_eff":g.get("q1_eff"),"q2_eff":g.get("q2_eff")}
    rows.append(row); print(row)

r0=rows[0]["rx_mbps"] or 1e-9
r2=rows[-1]["rx_mbps"] or 0
print("ratio_38/13", r2/max(1e-9,r0))

print("[4] Concurrent 25:25 vs 13:38 (true parallel blasts)")
conc=[]
for q1,q2,C in ((25,25,50),(13,38,51)):
    force(q1,q2,C); time.sleep(2)
    # Parallel UDP to both UEs
    t1=threading.Thread(target=blast, args=("10.45.0.2",9105,5))
    t2=threading.Thread(target=blast, args=("10.45.0.3",9105,5))
    t1.start(); t2.start()
    time.sleep(2.5)
    m1=rx("10.28.0.21"); m2=rx("10.28.0.22"); g=grant()
    t1.join(); t2.join()
    row={"q":(q1,q2,C),
         "ue1":m1.get("rx_mbps_inst") or m1.get("rx_mbps"),
         "ue2":m2.get("rx_mbps_inst") or m2.get("rx_mbps"),
         "u1":g.get("u1"),"u2":g.get("u2")}
    conc.append(row); print(row)

out={"sweep":rows,"concurrent":conc,
     "ratio_38_13": (rows[-1]["rx_mbps"] or 0)/max(1e-9, rows[0]["rx_mbps"] or 1e-9)}
open("results/rf_dual_verify.json","w").write(json.dumps(out, indent=2))
print(json.dumps(out, indent=2))
PY

echo "=== done ==="
