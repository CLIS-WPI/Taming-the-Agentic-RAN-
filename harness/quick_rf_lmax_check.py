#!/usr/bin/env python3
"""90s RF gate check after locking L_max — do NOT use for paper numbers."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "/harness")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import force_quota, load_Lmax, log_run, run_regime, set_load
from metrics import load_decisions, load_telemetry, print_summary_table, summarize_regime
from stages.stage1 import REGIMES, step_up_windows
from stages.stage2 import REGIMES as S2_REGIMES

RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")
R_MIN = float(os.environ.get("R_MIN_MBPS", 9.0))

CHECK_S1 = ["Static", "Direct", "Invariant-Only", "AURA-Full"]
CHECK_S2 = ["AURA-MultiAI"]


def _steady_latv(tel, L_max: float, t0_ms: int) -> float:
    """Fraction of ell1 > L_max in relative [0,20)s (RF quick steady)."""
    vals = [e for ts, e, *_ in tel if t0_ms <= ts < t0_ms + 20_000]
    if not vals:
        return float("nan")
    return float(np.mean([1.0 if e > L_max else 0.0 for e in vals]))


def main() -> None:
    os.environ["AURA_MODE"] = "rf"
    os.environ["RF_QUICK_TRAFFIC"] = "1"
    os.environ.setdefault("L_MAX_LOCK_MS", "9.5")
    L_max = load_Lmax()
    os.environ["L_MAX_MS"] = str(L_max)
    duration_s = 90.0
    static_mean_C = float(os.environ.get("RF_C_INIT", "48"))

    print(
        f"=== RF 90s L_max gate check  L_max={L_max:.2f}  "
        f"static_C={static_mean_C:.0f} R_min={R_MIN} ==="
    )

    # Static SLA window sanity at locked L_max (q1=18,q2=16,C=48).
    force_quota(18, 16, 48)
    set_load("ue1", float(os.environ.get("RF_STEADY_UE1_MBPS", "5.5")))
    set_load("ue2", float(os.environ.get("RF_STEADY_UE2_MBPS", "11.0")))

    summaries = []
    details = []

    for name in CHECK_S1:
        spec = REGIMES[name]
        print(f"[check] → {name}")
        bounds = run_regime(
            regime=name,
            agents=spec["agents"],
            duration_s=duration_s,
            arbiter_cfg=spec["cfg"],
            static=spec.get("static", False),
        )
        log_run("quick_lmax", name, 0, bounds["t0_ms"], bounds["t1_ms"])
        tel = load_telemetry(TELEMETRY_DB, bounds["t0_ms"], bounds["t1_ms"])
        dec = [
            d
            for d in load_decisions(RESULTS_DB, name)
            if bounds["t0_ms"] <= d["ts_ms"] < bounds["t1_ms"]
        ]
        summary = summarize_regime(
            name,
            tel,
            dec,
            L_max,
            R_MIN,
            static_mean_C,
            bounds["t0_ms"],
            step_up_ranges=step_up_windows(bounds["t0_ms"], duration_s),
        )
        steady = _steady_latv(tel, L_max, bounds["t0_ms"])
        print(
            f"    steady_latV={100*steady:.1f}%  "
            f"latStep={100*summary.lat_viol_step:.1f}%  "
            f"save={summary.prb_savings_pct:.1f}% thrV={100*summary.thr_viol:.1f}%  "
            f"ampC_set={summary.amp_C_settled:.1f} ampC_c2={summary.amp_C_c2:.1f}  "
            f"INV={summary.rejections.get('INVARIANT',0)} "
            f"DB={summary.rejections.get('DEADBAND',0)} "
            f"ST={summary.rejections.get('STALE_STATE',0)}"
        )
        summaries.append(summary)
        details.append({"regime": name, "summary": summary.__dict__, "steady_latV": steady})

    for name in CHECK_S2:
        spec = S2_REGIMES[name]
        print(f"[check] → {name}")
        cfg = dict(spec["cfg"])
        cfg["epsilon_prb"] = float(os.environ.get("EPSILON_PRB", "1.5"))
        bounds = run_regime(
            regime=name,
            agents=spec["agents"],
            duration_s=duration_s,
            arbiter_cfg=cfg,
        )
        log_run("quick_lmax", name, 0, bounds["t0_ms"], bounds["t1_ms"])
        tel = load_telemetry(TELEMETRY_DB, bounds["t0_ms"], bounds["t1_ms"])
        dec = [
            d
            for d in load_decisions(RESULTS_DB, name)
            if bounds["t0_ms"] <= d["ts_ms"] < bounds["t1_ms"]
        ]
        summary = summarize_regime(
            name,
            tel,
            dec,
            L_max,
            R_MIN,
            static_mean_C,
            bounds["t0_ms"],
            step_up_ranges=step_up_windows(bounds["t0_ms"], duration_s),
        )
        summaries.append(summary)
        details.append({"regime": name, "summary": summary.__dict__})

    print_summary_table(summaries)
    out = {
        "L_max_ms": L_max,
        "summaries": [s.__dict__ for s in summaries],
        "details": details,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "quick_rf_lmax_check.json").write_text(json.dumps(out, indent=2, default=str))
    print("[check] wrote /results/quick_rf_lmax_check.json")
    print("WAITING for approval before full Stage 1 & 2.")


if __name__ == "__main__":
    main()
