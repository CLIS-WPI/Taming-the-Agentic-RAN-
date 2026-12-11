"""Shared Proposal API client and telemetry helpers for AURA v2 agents."""
from __future__ import annotations

import os
import sqlite3
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

ARBITER_URL = os.environ.get("ARBITER_URL", "http://10.28.0.40:8080")
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
COMPOSITE_MODE = os.environ.get("COMPOSITE_MODE", "true").lower() in {"1", "true", "yes"}


@dataclass
class Telemetry:
    ts_ms: int
    ell1_ms: float
    r2_mbps: float
    q1: int
    q2: int
    C: int
    u1: float
    u2: float
    U: float
    obs_version: int


@dataclass
class ArbiterFeedback:
    admitted: bool
    reason: Optional[str]
    arbiter_ms: float
    message: str


@dataclass
class AgentContext:
    feedback: List[ArbiterFeedback] = field(default_factory=list)

    def push(self, fb: ArbiterFeedback, keep: int = 3) -> None:
        self.feedback.append(fb)
        self.feedback = self.feedback[-keep:]


class BaseAgent(ABC):
    agent_id: str
    priority: str = "EFFICIENCY"

    def __init__(self, arbiter_url: str = ARBITER_URL):
        self.arbiter_url = arbiter_url.rstrip("/")
        self.ctx = AgentContext()
        self._client = httpx.Client(timeout=30.0)

    @abstractmethod
    def decide(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        """Return relative changes dict or None (no-op)."""

    def propose(self, tel: Telemetry, ttl_ms: int = 2000) -> Dict[str, Any]:
        changes = self.decide(tel)
        meta: Dict[str, Any] = {
            "agent_id": self.agent_id,
            "changes": changes,
            "llm_inference_ms": getattr(self, "last_inference_ms", None),
        }
        if not changes:
            meta["skipped"] = True
            return meta

        body = {
            "agent_id": self.agent_id,
            "obs_version": tel.obs_version,
            # TTL starts at the KPI sample, so inference time counts against it.
            "req_ts_ms": int(tel.ts_ms),
            "ttl_ms": ttl_ms,
            "priority": self.priority,
            "changes": changes,
            "read_vars": ["q1", "q2", "C"],
        }
        t0 = time.perf_counter()
        resp = self._client.post(f"{self.arbiter_url}/propose", json=body)
        roundtrip_ms = (time.perf_counter() - t0) * 1000.0
        data = resp.json()
        fb = ArbiterFeedback(
            admitted=bool(data.get("admitted")),
            reason=data.get("reason"),
            arbiter_ms=float(data.get("arbiter_ms", 0.0)),
            message=(
                f"{'admitted' if data.get('admitted') else 'rejected'}"
                + (f" ({data.get('reason')})" if data.get("reason") else "")
            ),
        )
        self.ctx.push(fb)
        meta.update(
            {
                "response": data,
                "enforcement_ms": roundtrip_ms,
                "proposal": body,
            }
        )
        return meta


def read_latest_telemetry(db_path: str = TELEMETRY_DB) -> Optional[Telemetry]:
    if not os.path.exists(db_path):
        return None
    con = sqlite3.connect(db_path)
    try:
        row = con.execute(
            """
            SELECT ts_ms, ell1_ms, r2_mbps, q1, q2, C, u1, u2, U, obs_version
            FROM telemetry ORDER BY ts_ms DESC LIMIT 1
            """
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        con.close()
    if not row or row[1] is None or row[2] is None:
        # A missing KPI is not a fresh zero. The agent waits for a real window.
        return None
    return Telemetry(*row)


def read_quota_file(path: str = None) -> Dict[str, Any]:
    import json

    path = path or os.environ.get("QUOTA_PATH", "/dev/shm/aura_quota.json")
    with open(path) as f:
        return json.load(f)
