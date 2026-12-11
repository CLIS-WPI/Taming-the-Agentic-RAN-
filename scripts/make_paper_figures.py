#!/usr/bin/env python3
"""Publication figures for the L_max=9.5 Stage 1–3 run. Does not re-run experiments.

Phase windows are the ones harness/common.py actually applied (not the
prose draft): within each 180 s cycle, step_up is [30, 90) and the rest is
steady. Plotted series are 1-second means. Sign-reversal counts use the raw
~18 Hz telemetry, skipping zero steps.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
FIG = ROOT / "figures"


@contextmanager
def style_context(*_args, **_kwargs):
    """IEEE-column defaults. No dependency on a machine-local style package."""
    with plt.rc_context(
        {
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "font.family": "sans-serif",
            "font.sans-serif": ["DejaVu Sans", "Arial", "Helvetica"],
            "font.size": 8,
            "axes.linewidth": 0.6,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "figure.facecolor": "white",
            "savefig.facecolor": "white",
            "savefig.dpi": 300,
            "savefig.bbox": "standard",
        }
    ):
        yield

CLEAN_T0 = 1_796_970_084_000  # 2026-12-11 01:21:24-05:00
L_MAX = 9.5
# Executed RF schedule, t_rel % 180.
STEP = ((30.0, 90.0), (210.0, 270.0))
STEADY = ((0.0, 30.0), (90.0, 180.0), (180.0, 210.0), (270.0, 360.0))

OKABE = {
    "Static": "#000000",
    "Direct": "#D55E00",
    "Invariant-Only": "#E69F00",
    "AURA-Full": "#0072B2",
    "Direct-LLM": "#CC79A7",
    "AURA-LLM": "#009E73",
    "AURA-MultiAI": "#56B4E9",
}
BAR_ORDER = [
    "Static",
    "Direct",
    "Invariant-Only",
    "AURA-Full",
    "Direct-LLM",
    "AURA-LLM",
    "AURA-MultiAI",
]
SHORT = {
    "Static": "Static",
    "Direct": "Direct",
    "Invariant-Only": "Inv-Only",
    "AURA-Full": "AURA-Full",
    "Direct-LLM": "Direct-LLM",
    "AURA-LLM": "AURA-LLM",
    "AURA-MultiAI": "MultiAI",
}


def _runs(con: sqlite3.Connection, stage: str, regime: str):
    return con.execute(
        """
        select id, rep, t0_ms, t1_ms from runs
        where stage=? and regime=? and t0_ms>=?
        order by rep
        """,
        (stage, regime, CLEAN_T0),
    ).fetchall()


def _phase_masks(t_rel: np.ndarray):
    out = []
    for name, windows in (("steady", STEADY), ("step", STEP)):
        for a, b in windows:
            m = (t_rel >= a) & (t_rel < b)
            out.append((name, a, b, m))
    return out


def sign_reversals(values: np.ndarray) -> int:
    """Count direction flips between successive nonzero steps."""
    if len(values) < 3:
        return 0
    d = np.diff(values.astype(float))
    d = d[d != 0]
    if len(d) < 2:
        return 0
    return int(np.sum(d[1:] * d[:-1] < 0))


def chatter(results_db: str, tel_db: str) -> dict:
    rcon = sqlite3.connect(f"file:{results_db}?mode=ro", uri=True)
    tcon = sqlite3.connect(f"file:{tel_db}?mode=ro", uri=True)
    report = {}
    for regime in ("Direct", "Invariant-Only", "AURA-Full"):
        per = []
        for run_id, rep, t0, t1 in _runs(rcon, "stage1", regime):
            rows = tcon.execute(
                """
                select ts_ms, q1, C from telemetry
                where ts_ms>=? and ts_ms<? order by ts_ms
                """,
                (t0, t1),
            ).fetchall()
            if not rows:
                continue
            ts = np.array([r[0] for r in rows], dtype=float)
            q1 = np.array([r[1] for r in rows], dtype=float)
            C = np.array([r[2] for r in rows], dtype=float)
            t_rel = (ts - t0) / 1000.0
            segs = []
            for name, a, b, m in _phase_masks(t_rel):
                if m.sum() < 3:
                    continue
                dur = (b - a) / 60.0
                rq, rc = sign_reversals(q1[m]), sign_reversals(C[m])
                segs.append(
                    {
                        "phase": name,
                        "t0_s": a,
                        "t1_s": b,
                        "q1_reversals": rq,
                        "C_reversals": rc,
                        "q1_per_min": rq / dur,
                        "C_per_min": rc / dur,
                    }
                )
            per.append({"run_id": run_id, "rep": rep, "segments": segs})
        report[regime] = _summarize_chatter(per)
    rcon.close()
    tcon.close()
    return report


def _summarize_chatter(reps: list) -> dict:
    out = {"n_reps": len(reps), "reps": reps}
    for phase in ("steady", "step"):
        q, c, qm, cm = [], [], [], []
        for rep in reps:
            for s in rep["segments"]:
                if s["phase"] != phase:
                    continue
                q.append(s["q1_reversals"])
                c.append(s["C_reversals"])
                qm.append(s["q1_per_min"])
                cm.append(s["C_per_min"])
        def pack(xs):
            a = np.array(xs, dtype=float)
            return {
                "n_segments": int(a.size),
                "mean": float(a.mean()) if a.size else None,
                "sd": float(a.std(ddof=1)) if a.size > 1 else 0.0,
            }
        out[phase] = {
            "q1_reversals": pack(q),
            "C_reversals": pack(c),
            "q1_per_min": pack(qm),
            "C_per_min": pack(cm),
        }
    return out


def series_1hz(tel_db: str, t0: int, t1: int) -> dict:
    tcon = sqlite3.connect(f"file:{tel_db}?mode=ro", uri=True)
    rows = tcon.execute(
        """
        select ts_ms, ell1_ms, q1, C from telemetry
        where ts_ms>=? and ts_ms<? order by ts_ms
        """,
        (t0, t1),
    ).fetchall()
    tcon.close()
    ts = np.array([r[0] for r in rows], dtype=float)
    ell = np.array([r[1] for r in rows], dtype=float)
    q1 = np.array([r[2] for r in rows], dtype=float)
    C = np.array([r[3] for r in rows], dtype=float)
    t_rel = (ts - t0) / 1000.0
    sec = np.floor(t_rel).astype(int)
    xs, e, q, c = [], [], [], []
    for s in range(0, 360):
        m = sec == s
        if not np.any(m):
            continue
        xs.append(s + 0.5)
        e.append(float(np.mean(ell[m])))
        q.append(float(np.mean(q1[m])))
        c.append(float(np.mean(C[m])))
    return {"t_s": xs, "ell1_ms": e, "q1": q, "C": c}


def pick_rep(report: dict, regime: str) -> dict:
    target = next(s["mean_C"] for s in report["summaries"] if s["regime"] == regime)
    best = None
    for d in report["details"]:
        if d["regime"] != regime:
            continue
        err = abs(d["summary"]["mean_C"] - target)
        if best is None or err < best[0]:
            best = (err, d)
    return {"rep": best[1]["rep"], "mean_C": best[1]["summary"]["mean_C"], "target_mean_C": target}


def across_rep(report: dict) -> dict:
    from collections import defaultdict
    g = defaultdict(list)
    for d in report["details"]:
        g[d["regime"]].append(d["summary"])
    out = {}
    for regime, rows in g.items():
        def msd(key, scale=1.0):
            a = np.array([scale * r[key] for r in rows], dtype=float)
            sd = float(a.std(ddof=1)) if a.size > 1 else 0.0
            return {"mean": float(a.mean()), "sd": sd, "n": int(a.size)}
        out[regime] = {
            "save_pct": msd("prb_savings_pct"),
            "lat_step_pct": msd("lat_viol_step", 100.0),
            "thr_pct": msd("thr_viol", 100.0),
        }
    return out


def _shade_steps(ax):
    for a, b in STEP:
        ax.axvspan(a, b, color="#000000", alpha=0.06, lw=0, zorder=0)


def plot_trajectories(traces: dict, path: Path) -> None:
    with style_context("default", palette_name="okabe_ito_on_white"):
        fig, axes = plt.subplots(
            2, 2, figsize=(3.5, 4.15), sharex=True, layout="constrained"
        )
        panels = [("Direct-LLM", axes[:, 0]), ("AURA-MultiAI", axes[:, 1])]
        q_max = max(max(traces[k]["q1"]) for k in traces)
        c_max = max(max(traces[k]["C"]) for k in traces)
        y_hi = max(q_max, c_max) * 1.05
        e_hi = max(max(traces[k]["ell1_ms"]) for k in traces)
        e_hi = max(e_hi * 1.08, L_MAX * 1.4)
        for name, (ax_top, ax_bot) in panels:
            tr = traces[name]
            t = tr["t_s"]
            _shade_steps(ax_top)
            _shade_steps(ax_bot)
            ax_top.plot(t, tr["q1"], color="#D55E00", lw=1.0, label=r"$q_1$")
            ax_top.plot(t, tr["C"], color="#0072B2", lw=1.0, ls="--", label=r"$C$")
            ax_top.set_ylim(0, y_hi)
            ax_top.set_title(f"{name}\nrep {tr['rep']}", fontsize=8)
            ax_bot.plot(t, tr["ell1_ms"], color="#000000", lw=0.7, label=r"$\ell_1$")
            ax_bot.axhline(L_MAX, color="#009E73", lw=0.8, ls=":", label=r"$L_{max}$")
            ax_bot.set_ylim(0, e_hi)
            ax_bot.set_xlim(0, 360)
            ax_bot.set_xlabel("Time (s)")
        axes[0, 0].set_ylabel("PRB")
        axes[1, 0].set_ylabel(r"UE1 OWD (ms)")
        axes[0, 1].legend(loc="upper right", fontsize=6)
        axes[1, 1].legend(loc="upper right", fontsize=6)
        fig.savefig(path)
        plt.close(fig)


def plot_bars(stats: dict, path: Path) -> None:
    metrics = [
        ("save_pct", "PRB savings (%)"),
        ("lat_step_pct", r"Latency violations in step (%)"),
        ("thr_pct", "Throughput violations (%)"),
    ]
    with style_context("default", palette_name="okabe_ito_on_white"):
        fig, axes = plt.subplots(3, 1, figsize=(3.5, 4.7), layout="constrained")
        y = np.arange(len(BAR_ORDER))
        for ax, (key, title) in zip(axes, metrics):
            means = [stats[r][key]["mean"] for r in BAR_ORDER]
            sds = [stats[r][key]["sd"] for r in BAR_ORDER]
            colors = [OKABE[r] for r in BAR_ORDER]
            ax.barh(
                y, means, xerr=sds, color=colors, edgecolor="black",
                linewidth=0.4, height=0.72, capsize=2,
                error_kw={"elinewidth": 0.6, "ecolor": "black"},
            )
            ax.set_yticks(y, [SHORT[r] for r in BAR_ORDER])
            ax.set_xlabel(title)
            ax.set_xlim(0, max(m + s for m, s in zip(means, sds)) * 1.12 + 1)
            ax.invert_yaxis()
        fig.savefig(path)
        plt.close(fig)


def _lat(row: dict, bucket: str, key: str) -> float:
    if isinstance(row.get(bucket), dict):
        return float(row[bucket][key])
    return float(row[key])


def plot_scale(rows: list, path: Path) -> None:
    n = np.array([r["N"] for r in rows], dtype=float)
    series = (
        ("accepted", "p50", "o", "-", "#0072B2", "accept p50"),
        ("accepted", "p95", "s", "--", "#D55E00", "accept p95"),
        ("deadband", "p50", "^", ":", "#009E73", "deadband p50"),
    )
    # Older pooled rows have no accept/reject split.
    if not isinstance(rows[0].get("accepted"), dict):
        series = (
            ("p50", "p50", "o", "-", "#0072B2", "p50"),
            ("p95", "p95", "s", "--", "#D55E00", "p95"),
            ("p99", "p99", "^", ":", "#000000", "p99"),
        )
    with style_context("default", palette_name="okabe_ito_on_white"):
        fig, ax = plt.subplots(figsize=(3.5, 2.45), layout="constrained")
        ys = []
        for bucket, key, marker, ls, color, label in series:
            if bucket in ("p50", "p95", "p99"):
                y = [float(r[bucket]) for r in rows]
            else:
                y = [_lat(r, bucket, key) for r in rows]
            ys.append(max(y))
            ax.plot(n, y, marker=marker, ls=ls, color=color, lw=1.1, ms=4.5, label=label)
        ax.set_xscale("log")
        ax.set_xticks(n, [str(int(v)) for v in n])
        ax.set_xlim(8, 1300)
        ax.set_ylim(0, max(ys) * 1.08)
        ax.set_xlabel("In-flight requests N")
        ax.set_ylabel("Admission latency (ms)")
        ax.legend(loc="upper left")
        fig.savefig(path)
        plt.close(fig)


def main() -> None:
    FIG.mkdir(parents=True, exist_ok=True)
    results_db = sys.argv[1]
    tel_db = sys.argv[2]
    chatter_doc = {
        "definition": (
            "A sign reversal is a pair of successive nonzero first differences "
            "with opposite signs. Zero steps are skipped. Counts use raw telemetry. "
            "Phases follow harness/common.py: step_up is t%180 in [30, 90); "
            "all other time in the 360 s run is steady. per_min divides by the "
            "phase duration in minutes."
        ),
        "regimes": chatter(results_db, tel_db),
    }
    (FIG / "chatter_stage1.json").write_text(json.dumps(chatter_doc, indent=2))

    s1 = json.loads((RESULTS / "stage1_report.json").read_text())
    s2 = json.loads((RESULTS / "stage2_report.json").read_text())
    s3_path = RESULTS / "stage3_postlock_report.json"
    if not s3_path.exists():
        s3_path = RESULTS / "stage3_report.json"
    s3 = json.loads(s3_path.read_text())
    bars = {}
    bars.update(across_rep(s1))
    bars.update(across_rep(s2))

    rcon = sqlite3.connect(f"file:{results_db}?mode=ro", uri=True)
    traces = {}
    picks = {}
    for regime in ("Direct-LLM", "AURA-MultiAI"):
        choice = pick_rep(s2, regime)
        row = rcon.execute(
            """
            select t0_ms, t1_ms from runs
            where stage='stage2' and regime=? and rep=? and t0_ms>=?
            """,
            (regime, choice["rep"], CLEAN_T0),
        ).fetchone()
        tr = series_1hz(tel_db, row[0], row[1])
        tr["rep"] = choice["rep"]
        tr["mean_C"] = choice["mean_C"]
        traces[regime] = tr
        picks[regime] = choice
    rcon.close()

    plot_trajectories(traces, FIG / "fig_trajectories.pdf")
    plot_bars(bars, FIG / "fig_sla_savings.pdf")
    plot_scale(s3["rows"], FIG / "fig_scalability.pdf")

    # 1 Hz source table for the two plotted runs.
    lines = ["regime,rep,t_s,q1,C,ell1_ms"]
    for regime, tr in traces.items():
        for i, t in enumerate(tr["t_s"]):
            lines.append(
                f"{regime},{tr['rep']},{t:.1f},{tr['q1'][i]:.4f},{tr['C'][i]:.4f},{tr['ell1_ms'][i]:.4f}"
            )
    (FIG / "fig_trajectories_1hz.csv").write_text("\n".join(lines) + "\n")
    meta = {
        "L_max_ms": L_MAX,
        "trajectory_aggregation": "1-second mean of ~18 Hz telemetry",
        "error_bars": "sample SD across repetitions (n=5 stage 1, n=3 stage 2)",
        "representative_runs": picks,
        "step_windows_s": list(STEP),
        "bar_stats": bars,
        "stage3": s3["rows"],
        "figure_width_in": 3.5,
        "dpi": 300,
        "pdf_fonttype": 42,
    }
    (FIG / "figure_data.json").write_text(json.dumps(meta, indent=2))
    print("wrote", FIG)


if __name__ == "__main__":
    main()
