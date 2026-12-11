"""Stage 1 — Core matrix & ablation (6 regimes × N reps × 360s)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

from common import load_Lmax, log_run, run_regime
from metrics import load_decisions, load_telemetry, print_summary_table, summarize_regime

RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")
R_MIN = float(os.environ.get("R_MIN_MBPS", 12.0))

REGIMES = {
    "Static": {
        "agents": [],
        "static": True,
        "cfg": {
            "bypass": False,
            "enable_freshness": True,
            "enable_deadband": True,
            "enable_dwell": True,
            "enable_invariant": True,
        },
    },
    "Single-SL": {
        "agents": ["A_sl_rule"],
        "static": False,
        "cfg": {
            "bypass": False,
            "enable_freshness": True,
            "enable_deadband": True,
            "enable_dwell": True,
            "enable_invariant": True,
        },
    },
    "Single-EN": {
        "agents": ["A_en_rule"],
        "static": False,
        "cfg": {
            "bypass": False,
            "enable_freshness": True,
            "enable_deadband": True,
            "enable_dwell": True,
            "enable_invariant": True,
        },
    },
    "Direct": {
        "agents": ["A_sl_rule", "A_en_rule"],
        "static": False,
        "cfg": {"bypass": True},
    },
    "Invariant-Only": {
        "agents": ["A_sl_rule", "A_en_rule"],
        "static": False,
        "cfg": {
            "bypass": False,
            "enable_freshness": False,
            "enable_deadband": False,
            "enable_dwell": False,
            "enable_invariant": True,
            "enable_priority": False,
        },
    },
    "AURA-Full": {
        "agents": ["A_sl_rule", "A_en_rule"],
        "static": False,
        "cfg": {
            "bypass": False,
            "enable_freshness": True,
            "enable_deadband": True,
            "enable_dwell": True,
            "enable_invariant": True,
            "enable_priority": True,
        },
    },
}


def step_up_windows(t0_ms: int, duration_s: float) -> List[tuple]:
    """Absolute ms windows for step_up phases in the traffic script."""
    import os

    windows = []
    if os.environ.get("AURA_MODE", "sim").lower() == "rf" and os.environ.get(
        "RF_QUICK_TRAFFIC", "0"
    ).lower() in {"1", "true", "yes"}:
        # Compressed 90s RF quick: step_up in [20, 50)
        windows.append((t0_ms + 20_000, t0_ms + 50_000))
        return windows
    t = 0.0
    while t < duration_s:
        # within each 180s cycle: [30,90)
        windows.append((t0_ms + int((t + 30) * 1000), t0_ms + int((t + 90) * 1000)))
        t += 180.0
    return windows


def run_stage1(reps: int = 5, duration_s: float = 360.0, quick: bool = False) -> Dict[str, Any]:
    aura_mode = os.environ.get("AURA_MODE", "sim").lower()
    if quick:
        reps = min(reps, 1)
        # RF quick needs steady→step_up→step_down (~90s), same as Stage 2.
        duration_s = min(duration_s, 90.0 if aura_mode == "rf" else 60.0)
        if aura_mode == "rf":
            os.environ["RF_QUICK_TRAFFIC"] = "1"
    L_max = load_Lmax()
    os.environ["L_MAX_MS"] = str(L_max)
    print(f"=== Stage 1: Core Matrix ({reps} reps × {duration_s}s) L_max={L_max:.2f} ===")

    # Establish Static mean C baseline from first Static rep (or nominal 40)
    static_mean_C = 40.0
    all_summaries = []
    details = []

    for regime, spec in REGIMES.items():
        rep_summaries = []
        for rep in range(reps):
            tag = f"{regime}/rep{rep}"
            print(f"[stage1] → {tag}")
            bounds = run_regime(
                regime=regime,
                agents=spec["agents"],
                duration_s=duration_s,
                arbiter_cfg=spec["cfg"],
                static=spec.get("static", False),
            )
            log_run("stage1", regime, rep, bounds["t0_ms"], bounds["t1_ms"])
            tel = load_telemetry(TELEMETRY_DB, bounds["t0_ms"], bounds["t1_ms"])
            dec = load_decisions(RESULTS_DB, regime)
            # Filter decisions to this window
            dec = [d for d in dec if bounds["t0_ms"] <= d["ts_ms"] < bounds["t1_ms"]]
            if regime == "Static" and rep == 0 and tel:
                static_mean_C = float(sum(r[5] for r in tel) / len(tel))
            summary = summarize_regime(
                regime,
                tel,
                dec,
                L_max,
                R_MIN,
                static_mean_C,
                bounds["t0_ms"],
                step_up_ranges=step_up_windows(bounds["t0_ms"], duration_s),
            )
            rep_summaries.append(summary)
            details.append({"regime": regime, "rep": rep, "summary": summary.__dict__})
            print(
                f"    meanC={summary.mean_C:.2f} save={summary.prb_savings_pct:.1f}% "
                f"latV={100*summary.lat_viol_all:.1f}% thrV={100*summary.thr_viol:.1f}% "
                f"ell_n={summary.n_ell} ell_miss={summary.n_ell_missing}"
            )
            if summary.n_ell == 0 or summary.n_ell_missing > summary.n_ell:
                # Keep the repetition. Dropping it would hide a gap the
                # controller may have caused. Missing samples stay missing.
                print(
                    f"    GAP {regime} rep {rep}: ell_n={summary.n_ell} "
                    f"ell_miss={summary.n_ell_missing} (kept, not imputed)"
                )
        # Average across reps for table
        if rep_summaries:
            import numpy as np
            from metrics import RegimeSummary

            avg = RegimeSummary(
                regime=regime,
                mean_C=float(np.mean([s.mean_C for s in rep_summaries])),
                prb_savings_pct=float(np.mean([s.prb_savings_pct for s in rep_summaries])),
                lat_viol_all=float(np.mean([s.lat_viol_all for s in rep_summaries])),
                lat_viol_all_std=float(np.mean([s.lat_viol_all_std for s in rep_summaries])),
                lat_viol_step=float(np.mean([s.lat_viol_step for s in rep_summaries])),
                lat_viol_step_std=float(np.mean([s.lat_viol_step_std for s in rep_summaries])),
                thr_viol=float(np.mean([s.thr_viol for s in rep_summaries])),
                thr_viol_std=float(np.mean([s.thr_viol_std for s in rep_summaries])),
                amp_q1_full=float(np.mean([s.amp_q1_full for s in rep_summaries])),
                amp_C_full=float(np.mean([s.amp_C_full for s in rep_summaries])),
                amp_q1_settled=float(np.mean([s.amp_q1_settled for s in rep_summaries])),
                amp_C_settled=float(np.mean([s.amp_C_settled for s in rep_summaries])),
                amp_q1_c2=float(np.mean([s.amp_q1_c2 for s in rep_summaries])),
                amp_C_c2=float(np.mean([s.amp_C_c2 for s in rep_summaries])),
                rejections={
                    k: int(np.mean([s.rejections.get(k, 0) for s in rep_summaries]))
                    for k in ("INVARIANT", "DWELL", "DEADBAND", "STALE_STATE")
                },
            )
            all_summaries.append(avg)

    print_summary_table(all_summaries)
    out = {
        "L_max_ms": L_max,
        "static_mean_C": static_mean_C,
        "summaries": [s.__dict__ for s in all_summaries],
        "details": details,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "stage1_report.json").write_text(json.dumps(out, indent=2, default=str))
    return out
