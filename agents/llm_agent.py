"""LLM-based SLA agent (A_sl_llm) via existing Ollama — structured JSON proposals."""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Optional

import httpx

from base import COMPOSITE_MODE, BaseAgent, Telemetry

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://ollama:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "nemotron-3-nano:4b")

PROPOSAL_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "changes": {
            "type": "object",
            "properties": {
                "q1": {"type": "integer"},
                "q2": {"type": "integer"},
                "C": {"type": "integer"},
            },
            "additionalProperties": False,
        },
        "rationale": {"type": "string"},
        "noop": {"type": "boolean"},
    },
    "required": ["noop"],
}


SYSTEM_PROMPT = """You are A_sl_llm, an O-RAN slice SLA agent in the AURA v2 testbed.
You propose discrete PRB quota deltas for q1 (latency slice), q2 (throughput slice), and optionally C (total PRB cap).
Rules:
- Prefer ±2 PRB steps for SLA restore so proposals clear DEADBAND (epsilon≈1.5). Use ±1 only for gentle healthy decay.
- Raise C ONLY when the last arbiter feedback was INVARIANT (composite escape). Otherwise adjust q1/q2 alone.
- If last feedback was INVARIANT and q1+q2>=C, emit a COMPOSITE proposal updating q1 (or q2) AND C together (+2,+2).
- If ell1 < 0.8*L_max AND r2 >= R_min, decay q1/q2 toward nominal with ±2 steps (clear deadband); never raise C while healthy.
- Output MUST match the JSON schema. Set noop=true when no change is needed.
- Never propose changes that leave q1 or q2 below floor=8 or C above P.
Priority of this agent is always SLA_RESTORE.
"""


class LLMSLAAgent(BaseAgent):
    agent_id = "A_sl_llm"
    priority = "SLA_RESTORE"

    def __init__(
        self,
        ollama_base_url: str = OLLAMA_BASE_URL,
        model: str = OLLAMA_MODEL,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.ollama_base_url = ollama_base_url.rstrip("/")
        self.model = model
        self.L_max = float(os.environ.get("L_MAX_MS", 25.0))
        self.R_min = float(os.environ.get("R_MIN_MBPS", 12.0))
        self.P = int(os.environ.get("P_MAX", 51))
        self.composite = COMPOSITE_MODE
        self.last_inference_ms: float = 0.0
        self._ollama = httpx.Client(timeout=120.0)

    def _had_invariant(self) -> bool:
        return any("INVARIANT" in (f.message or "").upper() for f in self.ctx.feedback)

    def _build_user_prompt(self, tel: Telemetry) -> str:
        fb_lines = [f"- {f.message}" for f in self.ctx.feedback] or ["- (none)"]
        intent = (
            f"Operator intent: keep slice-1 one-way delay ell1 <= {self.L_max} ms "
            f"and slice-2 throughput r2 >= {self.R_min} Mbps while not wasting PRBs. "
            f"Composite mode={'ON' if self.composite else 'OFF'}. P={self.P}. "
            f"INV_feedback={'yes' if self._had_invariant() else 'no'}."
        )
        return (
            f"{intent}\n"
            f"Telemetry: ell1={tel.ell1_ms:.2f} ms, r2={tel.r2_mbps:.2f} Mbps, "
            f"q1={tel.q1}, q2={tel.q2}, C={tel.C}, U={tel.U:.3f}, "
            f"obs_version={tel.obs_version}, slack={tel.C - tel.q1 - tel.q2}\n"
            f"Last 3 arbiter feedback messages:\n" + "\n".join(fb_lines) + "\n"
            "Propose the next changes (or noop)."
        )

    def decide(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        payload = {
            "model": self.model,
            "stream": False,
            "keep_alive": -1,
            "options": {"temperature": 0.1, "num_predict": 128},
            "format": PROPOSAL_SCHEMA,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": self._build_user_prompt(tel)},
            ],
        }
        t0 = time.perf_counter()
        try:
            resp = self._ollama.post(f"{self.ollama_base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "{}")
            parsed = json.loads(content) if isinstance(content, str) else content
        except Exception as exc:  # noqa: BLE001 — log via fallback
            self.last_inference_ms = (time.perf_counter() - t0) * 1000.0
            # Safe fallback: rule-like composite on SLA breach
            return self._fallback(tel, err=str(exc))
        self.last_inference_ms = (time.perf_counter() - t0) * 1000.0

        if parsed.get("noop", False):
            # Still decay under RF when healthy so A_en can peel after step_down.
            return self._healthy_decay(tel)
        changes = parsed.get("changes") or {}
        clean = {k: int(v) for k, v in changes.items() if k in {"q1", "q2", "C"} and int(v) != 0}
        # Hard guard: never raise C unless recovering from INVARIANT.
        if clean.get("C", 0) > 0 and not self._had_invariant():
            clean.pop("C", None)
        # SLA breaches / RF steps need |Δ|≥2 to clear DEADBAND (ε=1.5).
        if (
            tel.ell1_ms > self.L_max
            or tel.r2_mbps < self.R_min
            or os.environ.get("AURA_MODE", "").lower() == "rf"
        ):
            for k, v in list(clean.items()):
                if abs(v) == 1:
                    clean[k] = 2 if v > 0 else -2
        return clean or self._healthy_decay(tel)

    def _healthy_decay(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        if tel.ell1_ms >= 0.8 * self.L_max or tel.r2_mbps < self.R_min:
            return None
        q1n = int(os.environ.get("Q1_NOMINAL", "18"))
        q2n = int(os.environ.get("Q2_NOMINAL", "16"))
        step = 2 if os.environ.get("AURA_MODE", "").lower() == "rf" else 1
        changes: Dict[str, int] = {}
        if tel.q1 > q1n:
            changes["q1"] = -step
        if tel.q2 > q2n:
            changes["q2"] = -step
        # Never raise C while healthy.
        return changes or None

    def _fallback(self, tel: Telemetry, err: str = "") -> Optional[Dict[str, int]]:
        # Keep experiment running if Ollama briefly unavailable
        self._last_error = err
        allow_composite = self.composite and self._had_invariant()
        if tel.ell1_ms > self.L_max:
            if allow_composite and tel.q1 + tel.q2 >= tel.C:
                return {"q1": 2, "C": 2}
            return {"q1": 2}
        if tel.r2_mbps < self.R_min:
            if allow_composite and tel.q1 + tel.q2 >= tel.C:
                return {"q2": 2, "C": 2}
            return {"q2": 2}
        return self._healthy_decay(tel)


A_sl_llm = LLMSLAAgent
