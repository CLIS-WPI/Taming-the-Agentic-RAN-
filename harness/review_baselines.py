#!/usr/bin/env python3
"""One 360s repetition of the review baselines. Does not rerun Stage 1 or 2.

Regimes:
  Direct-Clip       both rule agents, bypass, qi clipped at P
  Single-SL-Bypass  SLA rule agent only, bypass
  Single-EN-Bypass  efficiency rule agent only, bypass
  Direct-MultiAI    LLM SLA agent + LinUCB, bypass
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from common import AURA_MODE, load_Lmax, log_run, run_regime
from metrics import load_decisions, load_telemetry, summarize_regime
from stages.stage1 import step_up_windows

RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")
R_MIN = float(os.environ.get("R_MIN_MBPS", "9.0"))

REGIMES = {
    "Direct-Clip": {
        "agents": ["A_sl_rule", "A_en_rule"],
        "cfg": {"bypass": True, "clip_physical": True},
    },
    "Single-SL-Bypass": {
        "agents": ["A_sl_rule"],
        "cfg": {"bypass": True, "clip_physical": False},
    },
    "Single-EN-Bypass": {
        "agents": ["A_en_rule"],
        "cfg": {"bypass": True, "clip_physical": False},
    },
    "Direct-MultiAI": {
        "agents": ["A_sl_llm", "A_en_bandit"],
        "cfg": {"bypass": True, "clip_physical": False},
    },
}


def main() -> None:
    duration_s = float(os.environ.get("REVIEW_DURATION_S", "360"))
    L_max = load_Lmax()
    os.environ["L_MAX_MS"] = str(L_max)
    static_C = float(os.environ.get("RF_C_INIT", os.environ.get("C_NOMINAL", "48")))
    print(
        f"=== review baselines ({duration_s:.0f}s × 1) "
        f"mode={AURA_MODE} L_max={L_max:.2f} static_C={static_C:.0f} ==="
    )
    summaries = []
    for name, spec in REGIMES.items():
        print(f"[review] → {name}")
        bounds = run_regime(
            name,
            spec["agents"],
            duration_s,
            spec["cfg"],
            period_s=1.0,
        )
        log_run("review", name, 0, bounds["t0_ms"], bounds["t1_ms"], {"n": 1})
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
        summaries.append({"regime": name, "summary": summary.__dict__, "bounds": bounds})
        print(
            f"    save={summary.prb_savings_pct:.2f} latStep={100*summary.lat_viol_step:.1f} "
            f"thrV={100*summary.thr_viol:.1f}"
        )
    out = {"duration_s": duration_s, "n": 1, "L_max_ms": L_max, "runs": summaries}
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "review_baselines.json"
    path.write_text(json.dumps(out, indent=2))
    print(f"[review] wrote {path}")


if __name__ == "__main__":
    main()
