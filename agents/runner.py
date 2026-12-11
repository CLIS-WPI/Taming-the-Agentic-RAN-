"""Simple closed-loop agent runner used by harness regimes."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from typing import List

from base import BaseAgent, read_latest_telemetry
from bandit_agent import LinUCBEfficiencyAgent
from llm_agent import LLMSLAAgent
from rule_agent import EfficiencyRuleAgent, SLARuleAgent

RESULTS_DB = os.environ.get("RESULTS_DB", "/results/aura_v2.sqlite")


def make_agents(names: List[str]) -> List[BaseAgent]:
    mapping = {
        "A_sl_rule": SLARuleAgent,
        "A_en_rule": EfficiencyRuleAgent,
        "A_sl_llm": LLMSLAAgent,
        "A_en_bandit": LinUCBEfficiencyAgent,
    }
    agents = []
    for n in names:
        if n not in mapping:
            raise SystemExit(f"unknown agent: {n}")
        agents.append(mapping[n]())
    return agents


def ensure_results_schema(db: str) -> None:
    os.makedirs(os.path.dirname(db) or ".", exist_ok=True)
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
            bandit_reward REAL,
            proposal_age_ms INTEGER
        )
        """
    )
    cols = [r[1] for r in con.execute("PRAGMA table_info(decisions)")]
    if "proposal_age_ms" not in cols:
        con.execute("ALTER TABLE decisions ADD COLUMN proposal_age_ms INTEGER")
    con.commit()
    con.close()


def log_decision(db: str, regime: str, tel, meta: dict) -> None:
    resp = meta.get("response") or {}
    con = sqlite3.connect(db)
    con.execute(
        """
        INSERT INTO decisions (
            ts_ms, regime, agent_id, obs_version, ell1_ms, r2_mbps,
            q1, q2, C, U, changes, admitted, reason,
            enforcement_ms, arbiter_ms, llm_inference_ms, bandit_reward,
            proposal_age_ms
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            int(time.time() * 1000),
            regime,
            meta.get("agent_id"),
            tel.obs_version,
            tel.ell1_ms,
            tel.r2_mbps,
            tel.q1,
            tel.q2,
            tel.C,
            tel.U,
            json.dumps(meta.get("changes")),
            1 if resp.get("admitted") else 0,
            resp.get("reason"),
            meta.get("enforcement_ms"),
            resp.get("arbiter_ms"),
            meta.get("llm_inference_ms"),
            meta.get("bandit_reward"),
            resp.get("proposal_age_ms"),
        ),
    )
    con.commit()
    con.close()


def run_loop(agents: List[BaseAgent], regime: str, duration_s: float, period_s: float = 1.0) -> None:
    ensure_results_schema(RESULTS_DB)
    t_end = time.time() + duration_s
    while time.time() < t_end:
        tel = read_latest_telemetry()
        if tel is None:
            time.sleep(0.2)
            continue
        for ag in agents:
            meta = ag.propose(tel)
            if not meta.get("skipped"):
                log_decision(RESULTS_DB, regime, tel, meta)
        time.sleep(period_s)


def main() -> None:
    ap = argparse.ArgumentParser(description="AURA v2 agent runner")
    ap.add_argument("--agents", nargs="+", required=True)
    ap.add_argument("--regime", default="adhoc")
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--period", type=float, default=1.0)
    args = ap.parse_args()
    agents = make_agents(args.agents)
    run_loop(agents, args.regime, args.duration, args.period)


if __name__ == "__main__":
    main()
