#!/usr/bin/env python3
"""
AURA v2 automated evaluation harness — Stages 0–3.

Examples:
  python /harness/run_experiments.py --stage 0
  python /harness/run_experiments.py --stage 1 --quick
  python /harness/run_experiments.py --all
  python /harness/run_experiments.py --stage 3
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Ensure imports work inside the harness container
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, "/agents")
sys.path.insert(0, str(ROOT.parent / "agents"))

from stages.stage0 import run_stage0
from stages.stage1 import run_stage1
from stages.stage2 import run_stage2
from stages.stage3 import run_stage3


def main() -> None:
    ap = argparse.ArgumentParser(description="AURA v2 experiment harness")
    ap.add_argument("--stage", type=int, choices=[0, 1, 2, 3], help="Run a single stage")
    ap.add_argument("--all", action="store_true", help="Run stages 0→3 sequentially")
    ap.add_argument("--quick", action="store_true", help="Shortened durations for smoke tests")
    ap.add_argument("--reps", type=int, default=None, help="Override repetition count")
    ap.add_argument("--duration", type=float, default=None, help="Override regime duration (s)")
    args = ap.parse_args()

    if not args.all and args.stage is None:
        ap.error("specify --stage N or --all")

    stages = [0, 1, 2, 3] if args.all else [args.stage]
    reports = {}

    for s in stages:
        if s == 0:
            reports["stage0"] = run_stage0(quick=args.quick)
            # Propagate calibrated L_max into process env for later stages
            cal = reports["stage0"]["calibration"]["L_max_ms"]
            os.environ["L_MAX_MS"] = str(cal)
        elif s == 1:
            kw = {"quick": args.quick}
            if args.reps is not None:
                kw["reps"] = args.reps
            if args.duration is not None:
                kw["duration_s"] = args.duration
            reports["stage1"] = run_stage1(**kw)
        elif s == 2:
            kw = {"quick": args.quick}
            if args.reps is not None:
                kw["reps"] = args.reps
            if args.duration is not None:
                kw["duration_s"] = args.duration
            reports["stage2"] = run_stage2(**kw)
        elif s == 3:
            reports["stage3"] = run_stage3(quick=args.quick)

    out = Path(os.environ.get("RESULTS_DIR", "/results")) / "harness_summary.json"
    out.write_text(json.dumps(reports, indent=2, default=str))
    print(f"\n[harness] wrote {out}")


if __name__ == "__main__":
    main()
