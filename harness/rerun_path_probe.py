#!/usr/bin/env python3
"""Re-run the main tables on the tun_srsue one-way-delay probe.

Stage 1: 5 x 360 s for the six original regimes.
Stage 2: 3 x 360 s.
Direct-Clip: 5 x 360 s. Direct-MultiAI: 3 x 360 s.

Does not run Stage 0. Stops a regime when the latency window is missing.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from common import AURA_MODE, load_Lmax, log_run, run_regime
from metrics import load_decisions, load_telemetry, summarize_regime
from stages.stage1 import run_stage1, step_up_windows
from stages.stage2 import run_stage2

RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")
R_MIN = float(os.environ.get("R_MIN_MBPS", "9.0"))


def _archive(name: str) -> None:
    src = RESULTS / name
    dst = RESULTS / name.replace(".json", "_synthetic_owd.json")
    if src.exists() and not dst.exists():
        dst.write_text(src.read_text())
        print(f"[rerun] archived {src.name} -> {dst.name}")


def _extra(name: str, agents: list, cfg: dict, reps: int, duration_s: float, L_max: float, static_C: float) -> dict:
    reps_out = []
    for rep in range(reps):
        print(f"[rerun] → {name}/rep{rep}")
        bounds = run_regime(name, agents, duration_s, cfg, period_s=1.0)
        log_run("path-probe", name, rep, bounds["t0_ms"], bounds["t1_ms"], {"n": reps})
        tel = load_telemetry(TELEMETRY_DB, bounds["t0_ms"], bounds["t1_ms"])
        dec = [
            row
            for row in load_decisions(RESULTS_DB, name)
            if bounds["t0_ms"] <= int(row["ts_ms"]) < bounds["t1_ms"]
        ]
        summary = summarize_regime(
            name,
            tel,
            dec,
            L_max=L_max,
            R_min=R_MIN,
            static_mean_C=static_C,
            t0_ms=bounds["t0_ms"],
            step_up_ranges=step_up_windows(bounds["t0_ms"], duration_s),
        )
        print(
            f"    save={summary.prb_savings_pct:.1f} latStep={100*summary.lat_viol_step:.1f} "
            f"thrV={100*summary.thr_viol:.1f} ell_n={summary.n_ell} ell_miss={summary.n_ell_missing}"
        )
        if summary.n_ell == 0 or summary.n_ell_missing > summary.n_ell:
            print(
                f"    GAP {name} rep {rep}: ell_n={summary.n_ell} "
                f"ell_miss={summary.n_ell_missing} (kept, not imputed)"
            )
        reps_out.append({"rep": rep, "summary": summary.__dict__, "bounds": bounds})
    return {"regime": name, "reps": reps, "runs": reps_out}


def main() -> None:
    if os.environ.get("AURA_MODE", "sim").lower() != "rf":
        raise SystemExit("path-probe rerun requires AURA_MODE=rf")
    duration_s = 360.0
    L_max = load_Lmax()
    os.environ["L_MAX_MS"] = str(L_max)
    static_C = float(os.environ.get("RF_C_INIT", os.environ.get("C_NOMINAL", "48")))
    print(
        f"=== path-probe rerun mode={AURA_MODE} L_max={L_max:.2f} "
        f"static_C={static_C:.0f} ==="
    )
    RESULTS.mkdir(parents=True, exist_ok=True)
    _archive("stage1_report.json")
    _archive("stage2_report.json")
    stage1 = run_stage1(reps=5, duration_s=duration_s, quick=False)
    stage2 = run_stage2(reps=3, duration_s=duration_s, quick=False)
    extra = [
        _extra(
            "Direct-Clip",
            ["A_sl_rule", "A_en_rule"],
            {"bypass": True, "clip_physical": True},
            reps=5,
            duration_s=duration_s,
            L_max=L_max,
            static_C=static_C,
        ),
        _extra(
            "Direct-MultiAI",
            ["A_sl_llm", "A_en_bandit"],
            {"bypass": True, "clip_physical": False},
            reps=3,
            duration_s=duration_s,
            L_max=L_max,
            static_C=static_C,
        ),
    ]
    out = {
        "L_max_ms": L_max,
        "static_mean_C": static_C,
        "stage1": stage1["summaries"],
        "stage2": stage2.get("summaries"),
        "extra": extra,
    }
    path = RESULTS / "path_probe_rerun.json"
    path.write_text(json.dumps(out, indent=2, default=str))
    print(f"[rerun] wrote {path}")


if __name__ == "__main__":
    main()
