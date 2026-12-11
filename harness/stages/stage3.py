"""Stage 3 — Arbiter scalability microbenchmark (standalone concurrent agents)."""
from __future__ import annotations

import concurrent.futures
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List

import httpx
import numpy as np

from metrics import latency_cdf

ARBITER = os.environ.get("ARBITER_URL", "http://10.28.0.40:8080").rstrip("/")
RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))


def one_proposal(client: httpx.Client, agent_i: int, obs_version: int) -> Dict[str, Any]:
    body = {
        "agent_id": f"sim_{agent_i}",
        "obs_version": obs_version,
        "req_ts_ms": int(time.time() * 1000),
        "ttl_ms": 5000,
        "priority": "EFFICIENCY",
        # Alternate tiny / zero / useful deltas to exercise gates
        "changes": {"C": (1 if agent_i % 3 else 0) or (-1 if agent_i % 5 == 0 else 1)},
        "read_vars": ["q1", "q2", "C"],
    }
    if body["changes"]["C"] == 0:
        body["changes"]["C"] = 1
    t0 = time.perf_counter()
    r = client.post(f"{ARBITER}/propose", json=body, timeout=10.0)
    r.raise_for_status()
    data = r.json()
    return {
        "ms": (time.perf_counter() - t0) * 1000.0,
        "admitted": bool(data.get("admitted")),
        "changes": body["changes"],
    }


def bench_N(N: int, bursts: int = 3) -> Dict[str, Any]:
    # Reset + generous dwell off for pure admission latency
    with httpx.Client(timeout=10.0) as client:
        client.post(
            f"{ARBITER}/admin/config",
            json={
                "bypass": False,
                "enable_freshness": True,
                "enable_deadband": True,
                "enable_dwell": False,  # isolate admission path latency
                "enable_invariant": True,
                "tau_dwell_s": 0.0,
            },
        )
        client.post(f"{ARBITER}/admin/reset")
        st = client.get(f"{ARBITER}/state").json()
        obs = int(st.get("state_version", 0))

        latencies: List[float] = []
        for _ in range(bursts):
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(N, 256)) as pool:
                futs = [pool.submit(one_proposal, client, i, obs) for i in range(N)]
                for f in concurrent.futures.as_completed(futs):
                    latencies.append(f.result()["ms"])
            # refresh obs
            st = client.get(f"{ARBITER}/state").json()
            obs = int(st.get("state_version", 0))
            time.sleep(0.05)

    cdf = latency_cdf(latencies)
    return {
        "N": N,
        "samples": len(latencies),
        "mean_ms": float(np.mean(latencies)),
        **cdf,
    }


def check_no_lost_updates(n_pairs: int = 16) -> Dict[str, Any]:
    """Concurrent q1+=2 and q2+=2 must not drop an accepted write."""
    with httpx.Client(timeout=10.0) as client:
        client.post(
            f"{ARBITER}/admin/config",
            json={
                "bypass": True,
                "clip_physical": False,
                "enable_dwell": False,
                "tau_dwell_s": 0.0,
            },
        )
        client.post(f"{ARBITER}/admin/force", json={"q1": 18, "q2": 16, "C": 48})
        st = client.get(f"{ARBITER}/state").json()
        obs = int(st["state_version"])
        bodies = []
        for i in range(n_pairs):
            bodies.append({"agent_id": f"q1_{i}", "changes": {"q1": 2}})
            bodies.append({"agent_id": f"q2_{i}", "changes": {"q2": 2}})

        def post_one(spec: dict) -> bool:
            body = {
                "agent_id": spec["agent_id"],
                "obs_version": obs,
                "req_ts_ms": int(time.time() * 1000),
                "ttl_ms": 5000,
                "priority": "EFFICIENCY",
                "changes": spec["changes"],
            }
            with httpx.Client(timeout=10.0) as one:
                r = one.post(f"{ARBITER}/propose", json=body)
            r.raise_for_status()
            return bool(r.json().get("admitted"))

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(bodies), 32)) as pool:
            admitted = list(pool.map(post_one, bodies))
        final = client.get(f"{ARBITER}/state").json()

    n_q1 = sum(1 for spec, ok in zip(bodies, admitted) if ok and "q1" in spec["changes"])
    n_q2 = sum(1 for spec, ok in zip(bodies, admitted) if ok and "q2" in spec["changes"])
    # Bypass skips freshness, so every request is admitted and each delta must stick.
    ok = (
        final["q1"] == 18 + 2 * n_q1
        and final["q2"] == 16 + 2 * n_q2
        and final["C"] == 48
        and n_q1 == n_pairs
        and n_q2 == n_pairs
    )
    return {
        "ok": ok,
        "n_pairs": n_pairs,
        "admitted_q1": n_q1,
        "admitted_q2": n_q2,
        "final": {"q1": final["q1"], "q2": final["q2"], "C": final["C"]},
    }


def run_stage3(
    Ns: List[int] = None,
    quick: bool = False,
) -> Dict[str, Any]:
    Ns = Ns or ([10, 50, 100] if quick else [10, 50, 100, 500, 1000])
    print("=== Stage 3: Arbiter Scalability Microbenchmark ===")
    rows = []
    for N in Ns:
        print(f"[stage3] N={N} …")
        row = bench_N(N, bursts=2 if quick else 3)
        rows.append(row)
        print(
            f"    mean={row['mean_ms']:.3f} ms  "
            f"p50={row['p50']:.3f}  p95={row['p95']:.3f}  p99={row['p99']:.3f}"
        )

    print(f"\n{'N':>6} {'mean':>8} {'p50':>8} {'p95':>8} {'p99':>8}")
    for r in rows:
        print(
            f"{r['N']:6d} {r['mean_ms']:8.3f} {r['p50']:8.3f} {r['p95']:8.3f} {r['p99']:8.3f}"
        )

    print("[stage3] concurrent correctness …")
    correctness = check_no_lost_updates()
    print(
        f"    ok={correctness['ok']} final={correctness['final']} "
        f"admitted q1={correctness['admitted_q1']} q2={correctness['admitted_q2']}"
    )
    out = {"rows": rows, "correctness": correctness}
    RESULTS.mkdir(parents=True, exist_ok=True)
    # Keep the pre-lock stage3_report.json until this run is accepted into the paper.
    (RESULTS / "stage3_postlock_report.json").write_text(json.dumps(out, indent=2))
    return out
