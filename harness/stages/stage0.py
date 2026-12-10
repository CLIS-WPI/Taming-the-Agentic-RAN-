"""Stage 0 — Actuator validation, bidirectional echo, L_max auto-calibration."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

GNB = os.environ.get("GNB_ADDR", "10.28.0.11")
UE1 = os.environ.get("UE1_ADDR", "10.28.0.21")
UE2 = os.environ.get("UE2_ADDR", "10.28.0.22")
CORE = os.environ.get("CORE_ADDR", "10.28.0.10")
ARBITER = os.environ.get("ARBITER_URL", "http://10.28.0.40:8080").rstrip("/")
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
MAC_PORT = int(os.environ.get("MAC_HTTP_PORT", 9000))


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


def quota_sweep(prbs: List[int] = None, settle_s: float = 3.0) -> Dict[str, Any]:
    """Single-UE quota sweep 13→38 under saturating UDP load; assert monotonic + MAC track."""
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
                # Throughput proxy from grant
                "thr_proxy": float(grant.get("u1", 0)) * 0.9,
            }
        )
    thr = [r["thr_proxy"] for r in rows]
    u1s = [r["u1"] for r in rows]
    mono = all(thr[i] <= thr[i + 1] + 1e-6 for i in range(len(thr) - 1))
    track_err = float(np.mean([abs(r["u1"] - min(r["q1_eff"], 40)) for r in rows]))
    ok = mono and track_err < 3.0
    return {"ok": ok, "monotonic": mono, "track_err": track_err, "rows": rows}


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

    # Evaluate steady violation under chosen L_max
    steady_viol = float(np.mean([1 if x > L_max else 0 for x in steady]))

    set_load("ue1", step_mbps)
    print(f"[stage0] step_up {step_s}s @ {step_mbps} Mbps UE1 …")
    step = collect_owd(step_s)
    step_viol = float(np.mean([1 if x > L_max else 0 for x in step]))

    # Nudge percentile / midpoint search if targets not met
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
            # Midpoint between steady p80 and step p25 as last resort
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
    # Persist for later stages
    env_line = f"L_MAX_MS={L_max}\n"
    (RESULTS / "calibrated.env").write_text(env_line)
    return out


def run_stage0(quick: bool = False) -> Dict[str, Any]:
    print("=== Stage 0: Actuator Validation & Auto-Calibration ===")
    echo = bidirectional_echo()
    print(f"[stage0] bidirectional echo: ok={echo['ok']}")
    if not echo["ok"]:
        raise RuntimeError(f"bidirectional echo failed: {echo}")

    sweep = quota_sweep(
        prbs=list(range(13, 39, 5)) if not quick else [13, 23, 33],
        settle_s=1.5 if quick else 3.0,
    )
    print(
        f"[stage0] quota sweep: ok={sweep['ok']} monotonic={sweep['monotonic']} "
        f"track_err={sweep['track_err']:.2f}"
    )
    if not sweep["ok"]:
        raise RuntimeError(f"actuator validation failed: {sweep}")

    cal = auto_calibrate_Lmax(
        steady_s=15.0 if quick else 60.0,
        step_s=15.0 if quick else 60.0,
    )
    print(
        f"[stage0] L_max={cal['L_max_ms']:.2f} ms  steady_viol={100*cal['steady_viol']:.1f}% "
        f"step_viol={100*cal['step_viol']:.1f}% ok={cal['ok']}"
    )
    report = {"echo": echo, "sweep": sweep, "calibration": cal}
    (RESULTS / "stage0_report.json").write_text(json.dumps(report, indent=2))
    return report
