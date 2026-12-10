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


def one_proposal(client: httpx.Client, agent_i: int, obs_version: int) -> float:
    body = {
        "agent_id": f"sim_{agent_i}",
        "obs_version": obs_version,
        "req_ts_ms": int(time.time() * 1000),
        "ttl_ms": 5000,
        "priority": "EFFICIENCY",
        # Alternate tiny / zero / useful deltas to exercise gates
        "changes": {"C": (1 if agent_i % 3 else 0) or (-1 if agent_i % 5 == 0 else 1)},
    }
    if body["changes"]["C"] == 0:
        body["changes"]["C"] = 1
    t0 = time.perf_counter()
    r = client.post(f"{ARBITER}/propose", json=body, timeout=10.0)
    r.raise_for_status()
    return (time.perf_counter() - t0) * 1000.0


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
                    latencies.append(f.result())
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

    out = {"rows": rows}
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "stage3_report.json").write_text(json.dumps(out, indent=2))
    return out
