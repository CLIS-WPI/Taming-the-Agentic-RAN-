"""Rule-based SLA (A_sl_rule) and Efficiency (A_en_rule) agents."""
from __future__ import annotations

import os
from typing import Dict, Optional

from base import COMPOSITE_MODE, BaseAgent, Telemetry


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


class SLARuleAgent(BaseAgent):
    """A_sl_rule — latency / throughput SLA restoration."""

    agent_id = "A_sl_rule"
    priority = "SLA_RESTORE"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.L_max = _f("L_MAX_MS", 25.0)
        self.R_min = _f("R_MIN_MBPS", 12.0)
        self.q1_nominal = int(os.environ.get("Q1_NOMINAL", 20))
        self.q2_nominal = int(os.environ.get("Q2_NOMINAL", 20))
        self.composite = COMPOSITE_MODE

    def _had_invariant(self) -> bool:
        return any("INVARIANT" in (f.message or "").upper() for f in self.ctx.feedback)

    def decide(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        # Only composite-raise C after an INV rejection. Under Direct (no INV)
        # SLA grows qi alone so Efficiency can starve the cell — the paper gap.
        allow_composite = self.composite and self._had_invariant()

        # Latency SLA breach on slice-1
        if tel.ell1_ms > self.L_max:
            if allow_composite and (tel.q1 + tel.q2) >= tel.C:
                return {"q1": 2, "C": 2}
            return {"q1": 2}

        # Throughput SLA breach on slice-2
        if tel.r2_mbps < self.R_min:
            if allow_composite and (tel.q1 + tel.q2) >= tel.C:
                return {"q2": 2, "C": 2}
            return {"q2": 2}

        # Decay toward nominal only with latency hysteresis, so step_down /
        # steady let A_en peel C. Use |Δ|=2 on RF to clear ε=1.5 DEADBAND
        # (Δ=±1 was silently rejected → q1 stuck high → save% negative).
        if tel.ell1_ms >= 0.8 * self.L_max:
            return None
        aura_mode = os.environ.get("AURA_MODE", "sim").lower()
        step = 2 if aura_mode == "rf" else 1
        changes: Dict[str, int] = {}
        if tel.q1 > self.q1_nominal:
            changes["q1"] = -step
        elif tel.q1 < self.q1_nominal:
            changes["q1"] = step
        if tel.q2 > self.q2_nominal:
            changes["q2"] = -step
        elif tel.q2 < self.q2_nominal:
            changes["q2"] = step
        return changes or None


class EfficiencyRuleAgent(BaseAgent):
    """A_en_rule — PRB cap efficiency control."""

    agent_id = "A_en_rule"
    priority = "EFFICIENCY"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.U_tgt = _f("U_TGT", 0.70)
        self.U_hi = _f("U_HI", 0.92)
        self.P = int(os.environ.get("P_MAX", 51))
        self.aura_mode = os.environ.get("AURA_MODE", "sim").lower()
        self.L_max = _f("L_MAX_MS", 25.0)
        self.R_min = _f("R_MIN_MBPS", 12.0)

    def decide(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        slack = tel.C - tel.q1 - tel.q2

        # RF dual-UE saturation keeps U≈1, so U-based shrink never fires.
        # Peel via quota slack with |ΔC|≥2 so ε=1.5 DEADBAND does not
        # deadlock A_en. Yield while SLAs are hot so SLA composite can own C
        # without DWELL fights. INV stops under-sum; Direct admits it → thrV.
        if self.aura_mode == "rf":
            if tel.ell1_ms > self.L_max or tel.r2_mbps < self.R_min:
                return None
            if slack > 4 and tel.C > 0:
                return {"C": -2}
            # Direct under-sum pressure when healthy-looking but C already tight.
            if slack <= 0 and tel.C > max(16, tel.q1 + tel.q2 - 8):
                return {"C": -2}
            return None

        if tel.U < self.U_tgt and tel.C > 0:
            delta = -1 if slack <= 4 else -2
            return {"C": delta}
        if tel.U > self.U_hi and tel.C < self.P:
            room = self.P - tel.C
            if room <= 0:
                return None
            delta = 1 if slack <= 4 or room == 1 else min(2, room)
            return {"C": delta}
        return None


# Aliases matching the paper naming
A_sl_rule = SLARuleAgent
A_en_rule = EfficiencyRuleAgent
