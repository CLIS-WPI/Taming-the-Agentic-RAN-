"""Stage 2 — Heterogeneous agentic matrix (LLM + bandit)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

import numpy as np

from common import load_Lmax, log_run, run_regime
from metrics import RegimeSummary, load_decisions, load_telemetry, print_summary_table, summarize_regime
from stages.stage1 import step_up_windows

RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")
R_MIN = float(os.environ.get("R_MIN_MBPS", 12.0))

REGIMES = {
    "Direct-LLM": {
        "agents": ["A_sl_llm", "A_en_rule"],
        "cfg": {"bypass": True},
    },
    "AURA-LLM": {
        "agents": ["A_sl_llm", "A_en_rule"],
        "cfg": {
            "bypass": False,
            "enable_freshness": True,
            "enable_deadband": True,
            "enable_dwell": True,
            "enable_invariant": True,
        },
    },
    "AURA-MultiAI": {
        "agents": ["A_sl_llm", "A_en_bandit"],
        "cfg": {
            "bypass": False,
            "enable_freshness": True,
            "enable_deadband": True,
            "enable_dwell": True,
            "enable_invariant": True,
        },
    },
}


def run_stage2(reps: int = 3, duration_s: float = 360.0, quick: bool = False) -> Dict[str, Any]:
    aura_mode = os.environ.get("AURA_MODE", "sim").lower()
    if quick:
        reps = min(reps, 1)
        # RF quick needs steady→step_up→step_down (~90s); sim stays short.
        duration_s = min(duration_s, 90.0 if aura_mode == "rf" else 45.0)
        if aura_mode == "rf":
            os.environ["RF_QUICK_TRAFFIC"] = "1"
    L_max = load_Lmax()
    # Agents read L_MAX_MS from env; keep it aligned with calibrated metrics.
    os.environ["L_MAX_MS"] = str(L_max)
    static_mean_C = float(os.environ.get("C_NOMINAL", "40"))
    if aura_mode == "rf":
        static_mean_C = float(os.environ.get("RF_C_INIT", os.environ.get("C_NOMINAL", "48")))
    cal = RESULTS / "stage1_report.json"
    if cal.exists() and aura_mode != "rf":
        static_mean_C = float(json.loads(cal.read_text()).get("static_mean_C", static_mean_C))

    print(
        f"=== Stage 2: Heterogeneous Agentic Matrix ({reps}×{duration_s}s) "
        f"L_max={L_max:.2f} static_C={static_mean_C:.0f} R_min={R_MIN} ==="
    )
    all_summaries = []
    details = []
    llm_stats: Dict[str, Any] = {}

    for regime, spec in REGIMES.items():
        rep_summaries = []
        regime_llm_ms: list = []
        for rep in range(reps):
            print(f"[stage2] → {regime}/rep{rep}")
            cfg = dict(spec["cfg"])
            if aura_mode == "rf":
                # Ensure DEADBAND epsilon is active for AURA regimes.
                if not cfg.get("bypass"):
                    cfg["epsilon_prb"] = float(os.environ.get("EPSILON_PRB", "1.5"))
            bounds = run_regime(
                regime=regime,
                agents=spec["agents"],
                duration_s=duration_s,
                arbiter_cfg=cfg,
            )
            log_run("stage2", regime, rep, bounds["t0_ms"], bounds["t1_ms"])
            tel = load_telemetry(TELEMETRY_DB, bounds["t0_ms"], bounds["t1_ms"])
            dec = [
                d
                for d in load_decisions(RESULTS_DB, regime)
                if bounds["t0_ms"] <= d["ts_ms"] < bounds["t1_ms"]
            ]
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
                f"    ell_n={summary.n_ell} ell_miss={summary.n_ell_missing} "
                f"latStep={100*summary.lat_viol_step:.1f}% thrV={100*summary.thr_viol:.1f}%"
            )
            if summary.n_ell == 0 or summary.n_ell_missing > summary.n_ell:
                print(
                    f"    GAP {regime} rep {rep}: ell_n={summary.n_ell} "
                    f"ell_miss={summary.n_ell_missing} (kept, not imputed)"
                )

            # LLM latency CDF snippet
            llm_ms = [d["llm_inference_ms"] for d in dec if d["llm_inference_ms"] is not None]
            regime_llm_ms.extend(llm_ms)
            if llm_ms:
                print(
                    f"    llm_inference_ms mean={float(np.mean(llm_ms)):.1f} "
                    f"p50={np.percentile(llm_ms,50):.1f} "
                    f"p95={np.percentile(llm_ms,95):.1f}"
                )

        if regime_llm_ms:
            llm_stats[regime] = {
                "n": len(regime_llm_ms),
                "mean_ms": float(np.mean(regime_llm_ms)),
                "p50_ms": float(np.percentile(regime_llm_ms, 50)),
                "p95_ms": float(np.percentile(regime_llm_ms, 95)),
            }
            print(
                f"[stage2] {regime} llm_inference_ms "
                f"mean={llm_stats[regime]['mean_ms']:.1f} "
                f"p95={llm_stats[regime]['p95_ms']:.1f} n={llm_stats[regime]['n']}"
            )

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
        "summaries": [s.__dict__ for s in all_summaries],
        "llm_inference_ms": llm_stats,
        "details": details,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "stage2_report.json").write_text(json.dumps(out, indent=2, default=str))
    return out
