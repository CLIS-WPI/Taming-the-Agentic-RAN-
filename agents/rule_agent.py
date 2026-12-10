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

    def decide(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        # Latency SLA breach on slice-1
        if tel.ell1_ms > self.L_max:
            if self.composite and (tel.q1 + tel.q2) >= tel.C:
                return {"q1": 2, "C": 2}
            return {"q1": 2}

        # Throughput SLA breach on slice-2
        if tel.r2_mbps < self.R_min:
            if self.composite and (tel.q1 + tel.q2) >= tel.C:
                return {"q2": 2, "C": 2}
            return {"q2": 2}

        # Decay toward nominal when SLAs are healthy
        changes: Dict[str, int] = {}
        if tel.q1 > self.q1_nominal:
            changes["q1"] = -1
        elif tel.q1 < self.q1_nominal:
            changes["q1"] = 1
        if tel.q2 > self.q2_nominal:
            changes["q2"] = -1
        elif tel.q2 < self.q2_nominal:
            changes["q2"] = 1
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

    def decide(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        if tel.U < self.U_tgt and tel.C > 0:
            # Shrink cap; keep invariant q1+q2 <= C if possible via single-var change
            return {"C": -2}
        if tel.U > self.U_hi and tel.C < self.P:
            return {"C": 2}
        return None


# Aliases matching the paper naming
A_sl_rule = SLARuleAgent
A_en_rule = EfficiencyRuleAgent
