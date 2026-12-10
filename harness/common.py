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
RESULTS = Path(os.environ.get("RESULTS_DIR", "/results"))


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


def set_load(ue: str, mbps: float) -> None:
    addr = UE1 if ue == "ue1" else UE2
    http_json(f"http://{addr}:8088/load", {"mbps": mbps})


def configure_arbiter(**kwargs) -> dict:
    return http_json(f"{ARBITER}/admin/config", kwargs)


def reset_state() -> dict:
    return http_json(f"{ARBITER}/admin/reset", {})


def force_quota(q1: int, q2: int, C: int) -> dict:
    return http_json(f"{ARBITER}/admin/force", {"q1": q1, "q2": q2, "C": C})


def load_Lmax(default: float = 25.0) -> float:
    # Prefer Stage-0 calibration artifacts over the compose default.
    path = RESULTS / "stage0_calibration.json"
    if path.exists():
        try:
            return float(json.loads(path.read_text())["L_max_ms"])
        except Exception:
            pass
    cal = RESULTS / "calibrated.env"
    if cal.exists():
        for line in cal.read_text().splitlines():
            if line.startswith("L_MAX_MS="):
                return float(line.split("=", 1)[1])
    env = os.environ.get("L_MAX_MS")
    if env:
        return float(env)
    return default


# Traffic script: 2 load cycles over 360s
# cycle: 0-30 steady, 30-90 step_up, 90-150 steady, 150-180 settle;
# then repeat for cycle 2 (180-360)
def traffic_profile(t_rel: float) -> Dict[str, float]:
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


def agent_loop(
    agents,
    regime: str,
    duration_s: float,
    period_s: float,
    stop_evt: threading.Event,
) -> None:
    from runner import ensure_results_schema, log_decision
    from base import read_latest_telemetry

    ensure_results_schema(RESULTS_DB)
    t_end = time.time() + duration_s
    while not stop_evt.is_set() and time.time() < t_end:
        tel = read_latest_telemetry(TELEMETRY_DB)
        if tel is None:
            stop_evt.wait(0.2)
            continue
        for ag in agents:
            try:
                meta = ag.propose(tel)
                if not meta.get("skipped"):
                    log_decision(RESULTS_DB, regime, tel, meta)
            except Exception as exc:  # noqa: BLE001
                print(f"[agents] {ag.agent_id}: {exc}")
        stop_evt.wait(period_s)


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
    force_quota(20, 20, 40)
    stop = threading.Event()
    t0_ms = int(time.time() * 1000)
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
