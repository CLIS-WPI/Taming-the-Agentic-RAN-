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


def one_proposal(agent_i: int, obs_version: int, delta: int) -> Dict[str, Any]:
    body = {
        "agent_id": f"sim_{agent_i}",
        "obs_version": obs_version,
        "req_ts_ms": int(time.time() * 1000),
        "ttl_ms": 5000,
        "priority": "EFFICIENCY",
        "changes": {"C": delta},
        "read_vars": ["q1", "q2", "C"],
    }
    t0 = time.perf_counter()
    with httpx.Client(timeout=10.0) as client:
        r = client.post(f"{ARBITER}/propose", json=body)
    r.raise_for_status()
    data = r.json()
    return {
        "ms": (time.perf_counter() - t0) * 1000.0,
        "admitted": bool(data.get("admitted")),
        "reason": data.get("reason"),
    }


def _cdf_split(samples: List[float]) -> Dict[str, Any]:
    if not samples:
        return {"n": 0, "mean_ms": None, "p50": None, "p95": None, "p99": None}
    return {
        "n": len(samples),
        "mean_ms": float(np.mean(samples)),
        **latency_cdf(samples),
    }


def _burst(N: int, obs: int, delta_of) -> List[Dict[str, Any]]:
    # One thread per request. N is in flight, not a queue behind a worker cap.
    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as pool:
        futs = [pool.submit(one_proposal, i, obs, delta_of(i)) for i in range(N)]
        return [f.result() for f in concurrent.futures.as_completed(futs)]


def bench_N(N: int, bursts: int = 3) -> Dict[str, Any]:
    """Accept path uses |ΔC|=2. Deadband path uses |ΔC|=1 at ε=1.5.

    Freshness is off for this microbenchmark so a commit does not relabel the
    rest of the burst as stale, and so more than one request can commit.
    Dwell is off. The invariant gate stays on. P is widened only so the accept
    sample is not truncated by the cell cap after a few steps; the caller
    restores the RF configuration afterwards.
    """
    accepted: List[float] = []
    rejected: List[float] = []
    deadband: List[float] = []
    with httpx.Client(timeout=10.0) as client:
        client.post(
            f"{ARBITER}/admin/config",
            json={
                "bypass": False,
                "enable_freshness": False,
                "enable_deadband": True,
                "enable_dwell": False,
                "enable_invariant": True,
                "epsilon_prb": 1.5,
                "tau_dwell_s": 0.0,
                "p_max": 800,
                "q1_floor": 0,
                "q2_floor": 0,
            },
        )
        for _ in range(bursts):
            client.post(
                f"{ARBITER}/admin/force",
                json={"q1": 100, "q2": 100, "C": 250},
            )
            st = client.get(f"{ARBITER}/state").json()
            obs = int(st.get("state_version", 0))
            for row in _burst(N, obs, lambda i: 2 if i % 2 == 0 else -2):
                (accepted if row["admitted"] else rejected).append(row["ms"])
            client.post(
                f"{ARBITER}/admin/force",
                json={"q1": 100, "q2": 100, "C": 250},
            )
            st = client.get(f"{ARBITER}/state").json()
            obs = int(st.get("state_version", 0))
            for row in _burst(N, obs, lambda i: 1 if i % 2 == 0 else -1):
                deadband.append(row["ms"])

    return {
        "N": N,
        "in_flight": N,
        "epsilon_prb": 1.5,
        "freshness": False,
        "accepted": _cdf_split(accepted),
        "rejected": _cdf_split(rejected),
        "deadband": _cdf_split(deadband),
    }


def check_no_lost_updates(n_pairs: int = 16) -> Dict[str, Any]:
    """Serialization with the policy gates bypassed.

    This does not check invariant preservation. With bypass on, q1 and q2 can
    both climb until q1+q2 > C. The check is that every accepted write lands.
    """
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
        "measures": "serialization_with_gates_bypassed",
        "invariant_preserved": (final["q1"] + final["q2"] <= final["C"]),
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
    print("=== Stage 3: accept path vs deadband, gates restored after ===")
    with httpx.Client(timeout=10.0) as client:
        saved = client.post(f"{ARBITER}/admin/config", json={}).json()
        st = client.get(f"{ARBITER}/state").json()
        saved_q = {"q1": st["q1"], "q2": st["q2"], "C": st["C"]}
    rows = []
    try:
        for N in Ns:
            print(f"[stage3] N={N} …")
            row = bench_N(N, bursts=2 if quick else 3)
            rows.append(row)
            acc, dead = row["accepted"], row["deadband"]
            print(
                f"    accept n={acc['n']} p50={acc['p50']} p95={acc['p95']}  "
                f"deadband n={dead['n']} p50={dead['p50']}  "
                f"other-reject n={row['rejected']['n']}"
            )
        print("[stage3] bypass serialization (not an invariant check) …")
        correctness = check_no_lost_updates()
        print(
            f"    ok={correctness['ok']} final={correctness['final']} "
            f"invariant_preserved={correctness['invariant_preserved']} "
            f"admitted q1={correctness['admitted_q1']} q2={correctness['admitted_q2']}"
        )
    finally:
        with httpx.Client(timeout=10.0) as client:
            cfg = dict(saved.get("cfg") or {})
            cfg["bypass"] = saved.get("bypass", False)
            client.post(f"{ARBITER}/admin/config", json=cfg)
            client.post(f"{ARBITER}/admin/force", json=saved_q)
            print(f"[stage3] restored cfg p_max={cfg.get('p_max')} state={saved_q}")
    out = {"rows": rows, "correctness": correctness}
    RESULTS.mkdir(parents=True, exist_ok=True)
    # Keep the pre-lock stage3_report.json until this run is accepted into the paper.
    (RESULTS / "stage3_postlock_report.json").write_text(json.dumps(out, indent=2))
    return out
