"""Metric computation for AURA v2 evaluation stages."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


@dataclass
class RegimeSummary:
    regime: str
    mean_C: float
    prb_savings_pct: float
    lat_viol_all: float
    lat_viol_all_std: float
    lat_viol_step: float
    lat_viol_step_std: float
    thr_viol: float
    thr_viol_std: float
    amp_q1_full: float
    amp_C_full: float
    amp_q1_settled: float
    amp_C_settled: float
    amp_q1_c2: float
    amp_C_c2: float
    rejections: Dict[str, int]
    n_ell: int = 0
    n_ell_missing: int = 0
    n_r2: int = 0
    n_r2_missing: int = 0


def amplitude(xs: List[float]) -> float:
    if not xs:
        return 0.0
    return float(np.max(xs) - np.min(xs))


def load_telemetry(db: str, t0_ms: int, t1_ms: int) -> List[Tuple]:
    con = sqlite3.connect(db)
    rows = con.execute(
        """
        SELECT ts_ms, ell1_ms, r2_mbps, q1, q2, C, u1, u2, U, obs_version
        FROM telemetry WHERE ts_ms >= ? AND ts_ms < ? ORDER BY ts_ms
        """,
        (t0_ms, t1_ms),
    ).fetchall()
    con.close()
    return rows


def load_decisions(db: str, regime: str) -> List[sqlite3.Row]:
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT * FROM decisions WHERE regime = ? ORDER BY ts_ms", (regime,)
    ).fetchall()
    con.close()
    return rows


def summarize_regime(
    regime: str,
    tel_rows: List[Tuple],
    decisions: List[Any],
    L_max: float,
    R_min: float,
    static_mean_C: float,
    t0_ms: int,
    step_up_ranges: Optional[List[Tuple[int, int]]] = None,
) -> RegimeSummary:
    if not tel_rows:
        return RegimeSummary(
            regime, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, {}
        )

    Cs = [r[5] for r in tel_rows]
    q1s = [r[3] for r in tel_rows]
    # A missing probe sample is neither a violation nor a pass.
    ell_rows = [r for r in tel_rows if r[1] is not None]
    r2_rows = [r for r in tel_rows if r[2] is not None]
    ell = [r[1] for r in ell_rows]
    r2 = [r[2] for r in r2_rows]
    mean_C = float(np.mean(Cs))
    savings = 100.0 * (static_mean_C - mean_C) / max(static_mean_C, 1e-9)

    lat_v = [1.0 if e > L_max else 0.0 for e in ell]
    thr_v = [1.0 if x < R_min else 0.0 for x in r2]

    lat_step = []
    for r in ell_rows:
        ts = r[0]
        if step_up_ranges and any(a <= ts < b for a, b in step_up_ranges):
            lat_step.append(1.0 if r[1] > L_max else 0.0)
    if not lat_step:
        lat_step = [0.0]

    # Settled t>=40s, cycle2 t>=210s
    settled_q1, settled_C, c2_q1, c2_C = [], [], [], []
    for r in tel_rows:
        t_rel = (r[0] - t0_ms) / 1000.0
        if t_rel >= 40:
            settled_q1.append(r[3])
            settled_C.append(r[5])
        if t_rel >= 210:
            c2_q1.append(r[3])
            c2_C.append(r[5])

    rej: Dict[str, int] = {"INVARIANT": 0, "DWELL": 0, "DEADBAND": 0, "STALE_STATE": 0}
    for d in decisions:
        reason = d["reason"] if isinstance(d, sqlite3.Row) else d.get("reason")
        admitted = d["admitted"] if isinstance(d, sqlite3.Row) else d.get("admitted")
        if not admitted and reason in rej:
            rej[reason] += 1

    def _mean_std(xs: List[float]) -> Tuple[float, float]:
        if not xs:
            return 0.0, 0.0
        return float(np.mean(xs)), float(np.std(xs))

    lat_m, lat_s = _mean_std(lat_v)
    step_m, step_s = _mean_std(lat_step)
    thr_m, thr_s = _mean_std(thr_v)
    return RegimeSummary(
        regime=regime,
        mean_C=mean_C,
        prb_savings_pct=savings,
        lat_viol_all=lat_m,
        lat_viol_all_std=lat_s,
        lat_viol_step=step_m,
        lat_viol_step_std=step_s,
        thr_viol=thr_m,
        thr_viol_std=thr_s,
        amp_q1_full=amplitude(q1s),
        amp_C_full=amplitude(Cs),
        amp_q1_settled=amplitude(settled_q1),
        amp_C_settled=amplitude(settled_C),
        amp_q1_c2=amplitude(c2_q1),
        amp_C_c2=amplitude(c2_C),
        rejections=rej,
        n_ell=len(ell_rows),
        n_ell_missing=len(tel_rows) - len(ell_rows),
        n_r2=len(r2_rows),
        n_r2_missing=len(tel_rows) - len(r2_rows),
    )


def print_summary_table(rows: List[RegimeSummary]) -> None:
    hdr = (
        f"{'regime':16s} {'meanC':>6s} {'save%':>6s} "
        f"{'latV±σ':>13s} {'latStep±σ':>15s} {'thrV±σ':>13s} "
        f"{'ampC':>6s} {'INV':>4s} {'DWL':>4s} {'DB':>4s} {'ST':>4s}"
    )
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(
            f"{r.regime:16s} {r.mean_C:6.2f} {r.prb_savings_pct:6.2f} "
            f"{100*r.lat_viol_all:5.1f}±{100*r.lat_viol_all_std:4.1f}% "
            f"{100*r.lat_viol_step:6.1f}±{100*r.lat_viol_step_std:4.1f}% "
            f"{100*r.thr_viol:5.1f}±{100*r.thr_viol_std:4.1f}% "
            f"{r.amp_C_full:6.2f} "
            f"{r.rejections.get('INVARIANT',0):4d} {r.rejections.get('DWELL',0):4d} "
            f"{r.rejections.get('DEADBAND',0):4d} {r.rejections.get('STALE_STATE',0):4d}"
        )


def latency_cdf(values: List[float], ps=(50, 95, 99)) -> Dict[str, float]:
    if not values:
        return {f"p{p}": float("nan") for p in ps}
    arr = np.array(values, dtype=float)
    return {f"p{p}": float(np.percentile(arr, p)) for p in ps}
