#!/usr/bin/env python3
"""Post-hoc report for the path-probe rerun. Does not start or alter a run.

Thresholds were fixed on 2026-12-11 while Static/rep0 was the only finished
repetition and no agent regime of this rerun had started. They are not to be
edited after agent results are seen.

Primary lock remains L_max=9.5. The other three are round steps above the idle
one-way delay, which already sits near 9.5 ms. Crossing 9.5 is therefore not,
by itself, evidence of an agent conflict.

ell_p50_ms and ell_p95_ms are percentiles of the 1-second window means stored
in telemetry (the series LatV uses). They are not percentiles of single packets.
Per-packet delay is the JSONL trace written by the UE probe.

A missing delay is not a violation and not a pass. A goodput of 0 with a
timestamp is a real zero. A null goodput is a missing measurement.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import numpy as np

# Frozen before agent regimes of the path-probe rerun.
THRESHOLDS_MS = (9.5, 12.0, 15.0, 20.0)
# Host ms when the UE probe was restarted onto the 1.0 s window.
WINDOW_SWITCH_MS = 1797023047808

TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")
RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
R_MIN = float(os.environ.get("R_MIN_MBPS", "9.0"))


def _pct(xs, p):
    if not xs:
        return None
    return float(np.percentile(np.asarray(xs, dtype=float), p))


def _gaps(rows, min_s=5.0):
    """Stretches with no delay sample while goodput is present."""
    gaps = []
    start = None
    last = None
    prev_ts = None
    for ts, ell, r2 in rows:
        hole = ell is None and r2 is not None
        if hole and start is None:
            start = prev_ts if prev_ts is not None else ts
        if not hole and start is not None:
            if (last - start) >= min_s * 1000:
                gaps.append({"t0_ms": start, "t1_ms": last, "dur_s": (last - start) / 1000.0})
            start = None
        if hole:
            last = ts
        prev_ts = ts
    if start is not None and last is not None and (last - start) >= min_s * 1000:
        gaps.append({"t0_ms": start, "t1_ms": last, "dur_s": (last - start) / 1000.0})
    return gaps


def report_rep(tel, decisions):
    ell = [r[1] for r in tel if r[1] is not None]
    r2 = [r[2] for r in tel if r[2] is not None]
    n_prop = len(decisions)
    n_acc = sum(1 for d in decisions if d["admitted"])
    reasons = {}
    for d in decisions:
        if d["admitted"]:
            continue
        reasons[d["reason"] or "NONE"] = reasons.get(d["reason"] or "NONE", 0) + 1
    viol = {}
    for thr in THRESHOLDS_MS:
        flags = [1.0 if e > thr else 0.0 for e in ell]
        viol[str(thr)] = None if not flags else float(np.mean(flags))
    return {
        "n_rows": len(tel),
        "n_ell": len(ell),
        "n_ell_missing": len(tel) - len(ell),
        "n_r2": len(r2),
        "n_r2_missing": sum(1 for r in tel if r[2] is None),
        "n_r2_zero": sum(1 for x in r2 if x == 0.0),
        "ell_p50_ms": _pct(ell, 50),
        "ell_p95_ms": _pct(ell, 95),
        "lat_viol": viol,
        "thr_viol": None if not r2 else float(np.mean([1.0 if x < R_MIN else 0.0 for x in r2])),
        "n_proposed": n_prop,
        "n_accepted": n_acc,
        "n_rejected_by_gate": reasons,
        "gaps_ell_while_r2_present": _gaps(tel),
        "window_note": (
            "1s window after switch"
            if tel and tel[0][0] >= WINDOW_SWITCH_MS
            else "overlaps the 2s window used before the probe restart"
        ),
    }


def main() -> None:
    tel_db = sqlite3.connect(TELEMETRY_DB)
    res = sqlite3.connect(RESULTS_DB)
    res.row_factory = sqlite3.Row
    split_path = Path(__file__).resolve().parent / "protocol_split.json"
    held_out = set()
    if split_path.exists():
        split = json.loads(split_path.read_text())
        for bucket in ("pilot", "transition", "after_window_change"):
            for row in split.get(bucket, []):
                if "run_id" in row:
                    held_out.add(int(row["run_id"]))
    runs = res.execute(
        "SELECT id, stage, regime, rep, t0_ms, t1_ms FROM runs WHERE stage IN ('stage1','stage2','path-probe') ORDER BY t0_ms"
    ).fetchall()
    # This rerun starts at the first stage1 row after the probe work. Keep runs
    # whose t0 is at or after the archived Static/rep0 of this campaign.
    if not runs:
        raise SystemExit("no runs logged")
    out = {
        "thresholds_ms": list(THRESHOLDS_MS),
        "primary_lmax_ms": 9.5,
        "window_switch_ms": WINDOW_SWITCH_MS,
        "r_min_mbps": R_MIN,
        "reps": [],
    }
    for run in runs:
        if run["id"] in held_out or run["t0_ms"] < WINDOW_SWITCH_MS - 600_000:
            continue
        tel = tel_db.execute(
            "SELECT ts_ms, ell1_ms, r2_mbps FROM telemetry WHERE ts_ms>=? AND ts_ms<? ORDER BY ts_ms",
            (run["t0_ms"], run["t1_ms"]),
        ).fetchall()
        dec = res.execute(
            "SELECT admitted, reason FROM decisions WHERE regime=? AND ts_ms>=? AND ts_ms<?",
            (run["regime"], run["t0_ms"], run["t1_ms"]),
        ).fetchall()
        out["reps"].append(
            {
                "stage": run["stage"],
                "regime": run["regime"],
                "rep": run["rep"],
                "t0_ms": run["t0_ms"],
                "t1_ms": run["t1_ms"],
                **report_rep(tel, dec),
            }
        )
    path = RESULTS / "path_probe_sensitivity.json"
    path.write_text(json.dumps(out, indent=2))
    print(f"wrote {path} reps={len(out['reps'])}")


if __name__ == "__main__":
    main()
