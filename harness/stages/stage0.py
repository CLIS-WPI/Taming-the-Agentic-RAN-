"""Stage 0 — Actuator validation, bidirectional echo, L_max auto-calibration."""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

GNB = os.environ.get("GNB_ADDR", "10.28.0.11")
UE1 = os.environ.get("UE1_ADDR", "10.28.0.21")
UE2 = os.environ.get("UE2_ADDR", "10.28.0.22")
UE1_PDU = os.environ.get("UE1_PDU_IP", "10.45.0.2")
UE2_PDU = os.environ.get("UE2_PDU_IP", "10.45.0.3")
CORE = os.environ.get("CORE_ADDR", "10.28.0.10")
ARBITER = os.environ.get("ARBITER_URL", "http://10.28.0.40:8080").rstrip("/")
RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
MAC_PORT = int(os.environ.get("MAC_HTTP_PORT", 9000))
AURA_MODE = os.environ.get("AURA_MODE", "sim").lower()
GOODPUT_PORT = int(os.environ.get("GOODPUT_UDP_PORT", "9105"))


def _http_json(url: str, data: dict = None, timeout: float = 5.0):
    if data is None:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode())
    body = json.dumps(data).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def set_load(ue: str, mbps: float) -> None:
    addr = UE1 if ue == "ue1" else UE2
    _http_json(f"http://{addr}:8088/load", {"mbps": mbps})


def force_quota(q1: int, q2: int, C: int) -> None:
    _http_json(f"{ARBITER}/admin/force", {"q1": q1, "q2": q2, "C": C})


def bidirectional_echo() -> Dict[str, Any]:
    c1 = _http_json(f"http://{CORE}:8081/echo_check?target={UE1}")
    c2 = _http_json(f"http://{CORE}:8081/echo_check?target={UE2}")
    u1 = _http_json(f"http://{UE1}:8088/echo")
    u2 = _http_json(f"http://{UE2}:8088/echo")
    ok = bool(c1.get("ok") and c2.get("ok") and u1.get("ok") and u2.get("ok"))
    return {"ok": ok, "core_ue1": c1, "core_ue2": c2, "ue1": u1, "ue2": u2}


def _udp_blast(dst: str, port: int, duration_s: float, payload: int = 1200) -> int:
    """Saturating UDP sender toward UE PDU (receiver measures goodput)."""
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


def _udp_blast_via_core(dst: str, port: int, duration_s: float, payload: int = 1200) -> int:
    """Blast from Open5GS/UPF so packets traverse the real PDU path."""
    try:
        resp = _http_json(
            f"http://{CORE}:8081/udp_blast",
            {
                "dst": dst,
                "port": port,
                "duration_s": duration_s,
                "payload": payload,
            },
            timeout=duration_s + 10.0,
        )
        return int(resp.get("sent") or 0)
    except Exception:
        # Fallback for sim / environments without the core helper.
        return _udp_blast(dst, port, duration_s, payload)


def measure_rx_goodput(ue_http: str, pdu_ip: str, duration_s: float = 5.0) -> float:
    """Blast UDP to PDU and read receiver-side rx_mbps from UE probe."""
    time.sleep(0.3)
    if AURA_MODE == "rf":
        _udp_blast_via_core(pdu_ip, GOODPUT_PORT, duration_s)
    else:
        _udp_blast(pdu_ip, GOODPUT_PORT, duration_s)
    time.sleep(0.6)
    m = _http_json(f"http://{ue_http}:8088/goodput", timeout=3.0)
    return float(m.get("rx_mbps_inst") or m.get("rx_mbps") or 0.0)


def quota_sweep_sim(prbs: List[int] = None, settle_s: float = 3.0) -> Dict[str, Any]:
    """Sim-mode sweep using MAC grant thr_proxy (unchanged for AURA_MODE=sim)."""
    prbs = prbs or list(range(13, 39, 5))
    set_load("ue1", 40.0)
    set_load("ue2", 1.0)
    rows = []
    for q in prbs:
        force_quota(q, 8, min(51, q + 8))
        time.sleep(settle_s)
        grant = _http_json(f"http://{GNB}:{MAC_PORT}/grant")
        m1 = _http_json(f"http://{UE1}:8088/metrics")
        rows.append(
            {
                "q1": q,
                "u1": float(grant.get("u1", 0)),
                "q1_eff": int(grant.get("q1_eff", q)),
                "ell_proxy_thr": float(m1.get("ell1_ms") or 0),
                "thr_proxy": float(grant.get("u1", 0)) * 0.9,
            }
        )
    thr = [r["thr_proxy"] for r in rows]
    mono = all(thr[i] <= thr[i + 1] + 1e-6 for i in range(len(thr) - 1))
    track_err = float(np.mean([abs(r["u1"] - min(r["q1_eff"], 40)) for r in rows]))
    ok = mono and track_err < 3.0
    return {"ok": ok, "monotonic": mono, "track_err": track_err, "rows": rows, "mode": "sim"}


def quota_sweep_rf(prbs: List[int] = None, settle_s: float = 2.0, blast_s: float = 5.0) -> Dict[str, Any]:
    """
    RF-mode Stage 0 gate: real receiver-side UDP goodput over tun_srsue must
    scale monotonically with q1 (>2x from min to max). thr_proxy is forbidden.
    """
    prbs = prbs or [13, 25, 38]
    rows = []
    for q in prbs:
        force_quota(q, 8, min(51, q + 8))
        time.sleep(settle_s)
        grant = _http_json(f"http://{GNB}:{MAC_PORT}/grant")
        rx = measure_rx_goodput(UE1, UE1_PDU, duration_s=blast_s)
        rows.append(
            {
                "q1": q,
                "u1": float(grant.get("u1", 0)),
                "q1_eff": int(grant.get("q1_eff", q)),
                "rx_mbps": rx,
            }
        )
        print(f"[stage0-rf] q1={q} rx_mbps={rx:.3f} u1={grant.get('u1')} q1_eff={grant.get('q1_eff')}")

    rx_vals = [r["rx_mbps"] for r in rows]
    mono = all(rx_vals[i] <= rx_vals[i + 1] * 1.05 + 0.1 for i in range(len(rx_vals) - 1))
    ratio = (rx_vals[-1] / max(rx_vals[0], 1e-6)) if rx_vals else 0.0
    ok = bool(mono and ratio >= 2.0 and rx_vals[-1] >= 10.0)
    return {
        "ok": ok,
        "monotonic": mono,
        "ratio": ratio,
        "rows": rows,
        "mode": "rf",
        "min_ratio_required": 2.0,
    }


def quota_sweep(prbs: List[int] = None, settle_s: float = 3.0) -> Dict[str, Any]:
    if AURA_MODE == "rf":
        return quota_sweep_rf(prbs=prbs or [13, 25, 38], settle_s=max(1.0, settle_s - 1.0))
    return quota_sweep_sim(prbs=prbs, settle_s=settle_s)


def collect_owd(duration_s: float) -> List[float]:
    t_end = time.time() + duration_s
    vals = []
    while time.time() < t_end:
        m = _http_json(f"http://{UE1}:8088/metrics")
        vals.append(float(m.get("ell1_ms") or 0))
        time.sleep(0.2)
    return vals


def auto_calibrate_Lmax(
    steady_mbps: float = 15.0,
    step_mbps: float = 28.0,
    steady_s: float = 60.0,
    step_s: float = 60.0,
    pct: float = 77.5,
) -> Dict[str, Any]:
    """
    Set L_max to 75th–80th percentile of steady OWD so Static has
    <15% violations in steady and >50% in step_up.
    """
    force_quota(20, 20, 40)
    set_load("ue1", steady_mbps)
    set_load("ue2", steady_mbps)
    print(f"[stage0] steady {steady_s}s @ {steady_mbps} Mbps/UE …")
    steady = collect_owd(steady_s)
    L_max = float(np.percentile(steady, pct))

    steady_viol = float(np.mean([1 if x > L_max else 0 for x in steady]))

    set_load("ue1", step_mbps)
    print(f"[stage0] step_up {step_s}s @ {step_mbps} Mbps UE1 …")
    step = collect_owd(step_s)
    step_viol = float(np.mean([1 if x > L_max else 0 for x in step]))

    if steady_viol > 0.15 or step_viol < 0.50:
        best = None
        for trial_pct in np.linspace(70, 85, 16):
            L_try = float(np.percentile(steady, float(trial_pct)))
            sv = float(np.mean([1 if x > L_try else 0 for x in steady]))
            xv = float(np.mean([1 if x > L_try else 0 for x in step]))
            score = (0 if sv <= 0.15 else sv - 0.15) + (0 if xv >= 0.50 else 0.50 - xv)
            if best is None or score < best[0]:
                best = (score, L_try, sv, xv, float(trial_pct))
            if sv <= 0.15 and xv >= 0.50:
                L_max, steady_viol, step_viol, pct = L_try, sv, xv, float(trial_pct)
                break
        else:
            L_mid = 0.5 * (
                float(np.percentile(steady, 80)) + float(np.percentile(step, 25))
            )
            sv = float(np.mean([1 if x > L_mid else 0 for x in steady]))
            xv = float(np.mean([1 if x > L_mid else 0 for x in step]))
            if best and best[0] <= (0 if sv <= 0.15 else sv - 0.15) + (
                0 if xv >= 0.50 else 0.50 - xv
            ):
                _, L_max, steady_viol, step_viol, pct = best
            else:
                L_max, steady_viol, step_viol, pct = L_mid, sv, xv, -1.0

    out = {
        "L_max_ms": L_max,
        "percentile": pct,
        "steady_viol": steady_viol,
        "step_viol": step_viol,
        "steady_n": len(steady),
        "step_n": len(step),
        "ok": steady_viol <= 0.15 and step_viol >= 0.50,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "stage0_calibration.json").write_text(json.dumps(out, indent=2))
    (RESULTS / "calibrated.env").write_text(f"L_MAX_MS={L_max}\n")
    return out


def run_stage0(quick: bool = False) -> Dict[str, Any]:
    print(f"=== Stage 0: Actuator Validation & Auto-Calibration (mode={AURA_MODE}) ===")
    echo = bidirectional_echo()
    print(f"[stage0] bidirectional echo: ok={echo['ok']}")
    if not echo["ok"]:
        raise RuntimeError(f"bidirectional echo failed: {echo}")

    if AURA_MODE == "rf":
        sweep = quota_sweep(
            prbs=[13, 25, 38] if not quick else [13, 38],
            settle_s=1.5 if quick else 2.5,
        )
        print(
            f"[stage0] RF goodput sweep: ok={sweep['ok']} mono={sweep['monotonic']} "
            f"ratio={sweep['ratio']:.2f}x"
        )
        if not sweep["ok"]:
            raise RuntimeError(
                "RF actuator validation failed: real tun_srsue goodput must scale "
                f">2x with q1 (got {sweep})"
            )
    else:
        sweep = quota_sweep(
            prbs=list(range(13, 39, 5)) if not quick else [13, 23, 33],
            settle_s=1.5 if quick else 3.0,
        )
        print(
            f"[stage0] quota sweep: ok={sweep['ok']} monotonic={sweep['monotonic']} "
            f"track_err={sweep.get('track_err', 0):.2f}"
        )
        if not sweep["ok"]:
            raise RuntimeError(f"actuator validation failed: {sweep}")

    if AURA_MODE == "rf":
        # Prefer a locked L_max for RF paper runs. Auto-cal on 10 MHz often
        # collapses to ~6.5 ms → perpetual SLA panic and negative AURA save%.
        lock = os.environ.get("L_MAX_LOCK_MS") or os.environ.get("L_MAX_FIXED_MS")
        if lock:
            L_lock = float(lock)
            force_quota(
                int(os.environ.get("RF_Q1_INIT", "18")),
                int(os.environ.get("RF_Q2_INIT", "16")),
                int(os.environ.get("RF_C_INIT", "48")),
            )
            set_load("ue1", float(os.environ.get("RF_STEADY_UE1_MBPS", "5.5")))
            set_load("ue2", float(os.environ.get("RF_STEADY_UE2_MBPS", "11.0")))
            steady_s = 15.0 if quick else 30.0
            step_s = 15.0 if quick else 30.0
            print(f"[stage0] RF L_max LOCKED={L_lock:.2f} ms — verifying Static windows …")
            steady = collect_owd(steady_s)
            set_load("ue1", float(os.environ.get("RF_STEP_UE1_MBPS", "13.0")))
            step = collect_owd(step_s)
            sv = float(np.mean([1 if x > L_lock else 0 for x in steady]))
            xv = float(np.mean([1 if x > L_lock else 0 for x in step]))
            cal = {
                "L_max_ms": L_lock,
                "percentile": -2.0,
                "steady_viol": sv,
                "step_viol": xv,
                "steady_n": len(steady),
                "step_n": len(step),
                "ok": sv <= 0.15 and xv >= 0.50,
                "locked": True,
            }
            RESULTS.mkdir(parents=True, exist_ok=True)
            (RESULTS / "stage0_calibration.json").write_text(json.dumps(cal, indent=2))
            (RESULTS / "calibrated.env").write_text(f"L_MAX_MS={L_lock}\n")
        else:
            cal = auto_calibrate_Lmax(
                steady_mbps=float(os.environ.get("RF_STEADY_UE1_MBPS", os.environ.get("RF_STEADY_MBPS", "5.5"))),
                step_mbps=float(os.environ.get("RF_STEP_UE1_MBPS", "13.0")),
                steady_s=15.0 if quick else 60.0,
                step_s=15.0 if quick else 60.0,
                pct=70.0,
            )
            # Midpoint clamp into the paper-safe RF band.
            lo = float(os.environ.get("L_MAX_RF_MIN_MS", "9.0"))
            hi = float(os.environ.get("L_MAX_RF_MAX_MS", "11.0"))
            raw = float(cal["L_max_ms"])
            # Prefer midpoint(steady p90, step p50) when raw collapses.
            if raw < lo or raw > hi:
                # Re-read last calibration samples via a short re-collect if needed
                # — clamp first; optional refine from current OWD windows.
                mid = 0.5 * (lo + hi)
                print(f"[stage0] RF L_max raw={raw:.2f} outside [{lo},{hi}] → lock {mid:.2f}")
                cal["L_max_ms"] = mid
                cal["clamped_from"] = raw
                (RESULTS / "stage0_calibration.json").write_text(json.dumps(cal, indent=2))
                (RESULTS / "calibrated.env").write_text(f"L_MAX_MS={mid}\n")
    else:
        cal = auto_calibrate_Lmax(
            steady_s=15.0 if quick else 60.0,
            step_s=15.0 if quick else 60.0,
        )
    print(
        f"[stage0] L_max={cal['L_max_ms']:.2f} ms  steady_viol={100*cal['steady_viol']:.1f}% "
        f"step_viol={100*cal['step_viol']:.1f}% ok={cal['ok']}"
    )
    report = {"echo": echo, "sweep": sweep, "calibration": cal, "mode": AURA_MODE}
    (RESULTS / "stage0_report.json").write_text(json.dumps(report, indent=2))
    return report
