"""Shared helpers for AURA v2 harness stages."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

# Make agents importable when mounted at /agents
sys.path.insert(0, "/agents")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agents"))

ARBITER = os.environ.get("ARBITER_URL", "http://10.28.0.40:8080").rstrip("/")
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")
UE1 = os.environ.get("UE1_ADDR", "10.28.0.21")
UE2 = os.environ.get("UE2_ADDR", "10.28.0.22")
CORE = os.environ.get("CORE_ADDR", "10.28.0.10")
UE1_PDU = os.environ.get("UE1_PDU_IP", "10.45.0.2")
UE2_PDU = os.environ.get("UE2_PDU_IP", "10.45.0.3")
AURA_MODE = os.environ.get("AURA_MODE", "sim").lower()
RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))
# 10 MHz Band 3 cell ≈ 18–20 Mbps aggregate DL.
# Steady keeps headroom; step_up + R_min are tight enough that Direct
# over-shrinking C produces real thrV / latStep (AURA should not).
RF_STEADY_UE1_MBPS = float(os.environ.get("RF_STEADY_UE1_MBPS", os.environ.get("RF_STEADY_MBPS", "5.5")))
RF_STEADY_UE2_MBPS = float(os.environ.get("RF_STEADY_UE2_MBPS", "6.5"))
RF_STEP_UE1_MBPS = float(os.environ.get("RF_STEP_UE1_MBPS", "13.0"))
RF_STEP_UE2_MBPS = float(os.environ.get("RF_STEP_UE2_MBPS", "6.5"))
RF_Q1_INIT = int(os.environ.get("RF_Q1_INIT", "18"))
RF_Q2_INIT = int(os.environ.get("RF_Q2_INIT", "16"))
RF_C_INIT = int(os.environ.get("RF_C_INIT", "48"))
RF_QUICK_TRAFFIC = os.environ.get("RF_QUICK_TRAFFIC", "0").lower() in {"1", "true", "yes"}


def http_json(url: str, data: dict = None, timeout: float = 10.0):
    if data is None:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode())
    body = json.dumps(data).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


_rf_loads = {"ue1": 0.0, "ue2": 0.0}


def set_load(ue: str, mbps: float) -> None:
    addr = UE1 if ue == "ue1" else UE2
    http_json(f"http://{addr}:8088/load", {"mbps": mbps})
    # RF: also drive continuous UDP DL from the UPF/core onto tun_srsue.
    if AURA_MODE == "rf":
        _rf_loads[ue] = float(mbps)
        try:
            http_json(
                f"http://{CORE}:8081/udp_load",
                {
                    "ue1_mbps": _rf_loads["ue1"],
                    "ue2_mbps": _rf_loads["ue2"],
                    "ue1_dst": UE1_PDU,
                    "ue2_dst": UE2_PDU,
                    "port": int(os.environ.get("GOODPUT_UDP_PORT", "9105")),
                },
                timeout=2.0,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[traffic] core udp_load warn: {exc}")


def configure_arbiter(**kwargs) -> dict:
    return http_json(f"{ARBITER}/admin/config", kwargs)


def reset_state() -> dict:
    return http_json(f"{ARBITER}/admin/reset", {})


def force_quota(q1: int, q2: int, C: int) -> dict:
    return http_json(f"{ARBITER}/admin/force", {"q1": q1, "q2": q2, "C": C})


def load_Lmax(default: float = 25.0) -> float:
    # Hard lock wins (prevents Stage-0 RF collapse to ~6.5 ms).
    lock = os.environ.get("L_MAX_LOCK_MS") or os.environ.get("L_MAX_FIXED_MS")
    if lock:
        return float(lock)

    val: Optional[float] = None
    # Prefer Stage-0 calibration artifacts over the compose default.
    path = RESULTS / "stage0_calibration.json"
    if path.exists():
        try:
            val = float(json.loads(path.read_text())["L_max_ms"])
        except Exception:
            val = None
    if val is None:
        cal = RESULTS / "calibrated.env"
        if cal.exists():
            for line in cal.read_text().splitlines():
                if line.startswith("L_MAX_MS="):
                    val = float(line.split("=", 1)[1])
                    break
    if val is None:
        env = os.environ.get("L_MAX_MS")
        if env:
            val = float(env)
    if val is None:
        val = default

    # RF safety rail: never let auto-cal collapse into perpetual SLA panic.
    if AURA_MODE == "rf":
        lo = float(os.environ.get("L_MAX_RF_MIN_MS", "9.0"))
        hi = float(os.environ.get("L_MAX_RF_MAX_MS", "11.0"))
        if val < lo or val > hi:
            print(f"[L_max] clamp {val:.2f} → [{lo:.1f},{hi:.1f}] for RF")
            val = min(hi, max(lo, val))
    return val


# Traffic script: 2 load cycles over 360s
# cycle: 0-30 steady, 30-90 step_up, 90-150 steady, 150-180 settle;
# then repeat for cycle 2 (180-360)
# RF quick (90s): 0-20 steady, 20-50 step_up, 50-90 steady (step-down)
def traffic_profile(t_rel: float) -> Dict[str, float]:
    if AURA_MODE == "rf":
        if RF_QUICK_TRAFFIC:
            if 20.0 <= t_rel < 50.0:
                return {"ue1": RF_STEP_UE1_MBPS, "ue2": RF_STEP_UE2_MBPS}
            return {"ue1": RF_STEADY_UE1_MBPS, "ue2": RF_STEADY_UE2_MBPS}
        phase = t_rel % 180.0
        if 30 <= phase < 90:
            return {"ue1": RF_STEP_UE1_MBPS, "ue2": RF_STEP_UE2_MBPS}
        return {"ue1": RF_STEADY_UE1_MBPS, "ue2": RF_STEADY_UE2_MBPS}
    phase = t_rel % 180.0
    if 30 <= phase < 90:
        return {"ue1": 22.0, "ue2": 15.0}
    return {"ue1": 15.0, "ue2": 15.0}


def run_traffic(duration_s: float, stop_evt: threading.Event) -> None:
    t0 = time.time()
    while not stop_evt.is_set() and (time.time() - t0) < duration_s:
        loads = traffic_profile(time.time() - t0)
        try:
            set_load("ue1", loads["ue1"])
            set_load("ue2", loads["ue2"])
        except Exception as exc:  # noqa: BLE001
            print(f"[traffic] warn: {exc}")
        stop_evt.wait(1.0)


def ensure_results_db(db: str = RESULTS_DB) -> None:
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_ms INTEGER,
            regime TEXT,
            agent_id TEXT,
            obs_version INTEGER,
            ell1_ms REAL,
            r2_mbps REAL,
            q1 INTEGER,
            q2 INTEGER,
            C INTEGER,
            U REAL,
            changes TEXT,
            admitted INTEGER,
            reason TEXT,
            enforcement_ms REAL,
            arbiter_ms REAL,
            llm_inference_ms REAL,
            bandit_reward REAL
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stage TEXT,
            regime TEXT,
            rep INTEGER,
            t0_ms INTEGER,
            t1_ms INTEGER,
            meta TEXT
        )
        """
    )
    con.commit()
    con.close()


def log_run(stage: str, regime: str, rep: int, t0_ms: int, t1_ms: int, meta: dict = None):
    ensure_results_db()
    con = sqlite3.connect(RESULTS_DB)
    con.execute(
        "INSERT INTO runs (stage, regime, rep, t0_ms, t1_ms, meta) VALUES (?,?,?,?,?,?)",
        (stage, regime, rep, t0_ms, t1_ms, json.dumps(meta or {})),
    )
    con.commit()
    con.close()


def make_agents(names: List[str]):
    from bandit_agent import LinUCBEfficiencyAgent
    from llm_agent import LLMSLAAgent
    from rule_agent import EfficiencyRuleAgent, SLARuleAgent

    mapping = {
        "A_sl_rule": SLARuleAgent,
        "A_en_rule": EfficiencyRuleAgent,
        "A_sl_llm": LLMSLAAgent,
        "A_en_bandit": LinUCBEfficiencyAgent,
    }
    return [mapping[n]() for n in names]


def _agent_loop_one(
    ag,
    regime: str,
    duration_s: float,
    period_s: float,
    stop_evt: threading.Event,
) -> None:
    """One agent on its own cadence — LLM stalls must not block A_en peel."""
    from runner import log_decision
    from base import read_latest_telemetry

    t_end = time.time() + duration_s
    while not stop_evt.is_set() and time.time() < t_end:
        tel = read_latest_telemetry(TELEMETRY_DB)
        if tel is None:
            stop_evt.wait(0.2)
            continue
        try:
            meta = ag.propose(tel)
            if not meta.get("skipped"):
                log_decision(RESULTS_DB, regime, tel, meta)
        except Exception as exc:  # noqa: BLE001
            print(f"[agents] {ag.agent_id}: {exc}")
        stop_evt.wait(period_s)


def agent_loop(
    agents,
    regime: str,
    duration_s: float,
    period_s: float,
    stop_evt: threading.Event,
) -> None:
    from runner import ensure_results_schema

    ensure_results_schema(RESULTS_DB)
    # Parallel per-agent loops: A_sl_llm (~500ms, sometimes multi-second cold
    # start) used to run in the same loop as A_en_* and starved steady peel
    # (MultiAI logged its first decision at +23s with C stuck at 48).
    threads = [
        threading.Thread(
            target=_agent_loop_one,
            args=(ag, regime, duration_s, period_s, stop_evt),
            daemon=True,
            name=f"agent-{getattr(ag, 'agent_id', id(ag))}",
        )
        for ag in agents
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def write_run_meta(regime: str, arbiter_cfg: dict, period_s: float, duration_s: float, t0_ms: int) -> None:
    """Record the settings of this run. Missing git or Docker does not fail the run."""
    import subprocess

    def _out(cmd: list) -> str:
        try:
            return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=3).strip()
        except Exception:
            return ""

    digests = _out(["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}", "--filter", "reference=tamming*"])
    meta = {
        "regime": regime,
        "t0_ms": t0_ms,
        "duration_s": duration_s,
        "period_s": period_s,
        "arbiter_cfg": arbiter_cfg,
        "commit": _out(["git", "-C", "/workspace", "rev-parse", "HEAD"]) or _out(["git", "rev-parse", "HEAD"]),
        "ollama_model": os.environ.get("OLLAMA_MODEL", ""),
        "aura_mode": AURA_MODE,
        "p_max": os.environ.get("P_MAX", ""),
        "tau_dwell_s": os.environ.get("TAU_DWELL_S", ""),
        "l_max_ms": os.environ.get("L_MAX_MS", ""),
        "r_min_mbps": os.environ.get("R_MIN_MBPS", ""),
        "image_ids": digests,
    }
    try:
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / "run_meta.json"
        rows = []
        if path.exists():
            try:
                rows = json.loads(path.read_text())
            except Exception:
                rows = []
        if not isinstance(rows, list):
            rows = [rows]
        rows.append(meta)
        path.write_text(json.dumps(rows, indent=2))
    except Exception as exc:  # noqa: BLE001
        print(f"[run_meta] skip: {exc}")


def run_regime(
    regime: str,
    agents: List[str],
    duration_s: float,
    arbiter_cfg: dict,
    period_s: float = 1.0,
    static: bool = False,
) -> Dict[str, int]:
    """Execute one regime: configure arbiter, reset quotas, run traffic+agents."""
    configure_arbiter(**arbiter_cfg)
    reset_state()
    if AURA_MODE == "rf":
        # Headroom: q1+q2 < C so A_en can save PRBs under AURA without INV deadlock.
        force_quota(RF_Q1_INIT, RF_Q2_INIT, RF_C_INIT)
    else:
        force_quota(20, 20, 40)
    stop = threading.Event()
    t0_ms = int(time.time() * 1000)
    write_run_meta(regime, arbiter_cfg, period_s, duration_s, t0_ms)
    traffic_t = threading.Thread(target=run_traffic, args=(duration_s, stop), daemon=True)
    traffic_t.start()
    agent_t = None
    if not static and agents:
        ags = make_agents(agents)
        agent_t = threading.Thread(
            target=agent_loop, args=(ags, regime, duration_s, period_s, stop), daemon=True
        )
        agent_t.start()
    time.sleep(duration_s)
    stop.set()
    traffic_t.join(timeout=5)
    if agent_t:
        agent_t.join(timeout=5)
    t1_ms = int(time.time() * 1000)
    return {"t0_ms": t0_ms, "t1_ms": t1_ms}
