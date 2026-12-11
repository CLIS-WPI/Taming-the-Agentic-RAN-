"""Online Contextual Bandit efficiency agent (A_en_bandit) — LinUCB / epsilon-greedy."""
from __future__ import annotations

import os
from typing import Dict, List, Optional

import numpy as np

from base import BaseAgent, Telemetry

ACTIONS: List[int] = [-3, -2, -1, 0, 1, 2]


class LinUCBEfficiencyAgent(BaseAgent):
    """
    Discrete action space ΔC ∈ {-3,-2,-1,0,+1,+2}.
    Reward = (P - C) savings minus rejection penalty and U>U_hi penalty.
    """

    agent_id = "A_en_bandit"
    priority = "EFFICIENCY"

    def __init__(
        self,
        alpha: float = 0.6,
        epsilon: float = 0.08,
        use_linucb: bool = True,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.alpha = alpha
        self.epsilon = float(os.environ.get("BANDIT_EPSILON", epsilon))
        self.use_linucb = use_linucb
        self.P = int(os.environ.get("P_MAX", 51))
        self.U_hi = float(os.environ.get("U_HI", 0.92))
        self.U_tgt = float(os.environ.get("U_TGT", 0.70))
        self.aura_mode = os.environ.get("AURA_MODE", "sim").lower()
        self.L_max = float(os.environ.get("L_MAX_MS", 25.0))
        self.R_min = float(os.environ.get("R_MIN_MBPS", 12.0))
        # Context: [1, U, C/P, slack/P, r2_norm]
        self.d = 5
        self.A = {a: np.eye(self.d) for a in ACTIONS}
        self.b = {a: np.zeros(self.d) for a in ACTIONS}
        self._last_action: Optional[int] = None
        self._last_ctx: Optional[np.ndarray] = None
        self.rng = np.random.default_rng(42)

    def _context(self, tel: Telemetry) -> np.ndarray:
        slack = max(0, tel.C - tel.q1 - tel.q2)
        return np.array(
            [
                1.0,
                float(tel.U),
                tel.C / max(1, self.P),
                slack / max(1, self.P),
                min(tel.r2_mbps / 50.0, 1.5),
            ],
            dtype=float,
        )

    def _ucb(self, x: np.ndarray) -> int:
        best_a, best_val = 0, -1e18
        for a in ACTIONS:
            A_inv = np.linalg.inv(self.A[a])
            theta = A_inv @ self.b[a]
            p = float(theta @ x + self.alpha * np.sqrt(x @ A_inv @ x))
            if p > best_val:
                best_val, best_a = p, a
        return best_a

    def decide(self, tel: Telemetry) -> Optional[Dict[str, int]]:
        x = self._context(tel)
        if self.use_linucb and self.rng.random() > self.epsilon:
            action = self._ucb(x)
        else:
            action = int(self.rng.choice(ACTIONS))

        # Clip so C stays in [max(q1+q2, floors), P] soft preference
        new_C = tel.C + action
        if new_C > self.P:
            action = self.P - tel.C
        if new_C < max(tel.q1 + tel.q2, 1) and action < 0:
            # Still propose; arbiter INVARIANT may reject → learning signal
            pass

        # RF: peel spare slack in steady; freeze ALL efficiency moves when SLAs
        # are hot so A_sl composite owns C (avoids DWELL thrash). Cap -3→-2.
        if self.aura_mode == "rf":
            slack = tel.C - tel.q1 - tel.q2
            if tel.r2_mbps < self.R_min or tel.ell1_ms > self.L_max:
                action = 0
            elif action < 0 and slack <= 2:
                action = 0
            elif action == -3:
                action = -2
            elif action > 0 and slack > 6:
                action = 0  # don't inflate C while headroom remains

        self._last_action = action
        self._last_ctx = x
        if action == 0:
            return None
        return {"C": int(action)}

    def update_reward(self, tel_after: Telemetry, rejected: bool) -> float:
        """Call after propose() with post-decision telemetry / admission result."""
        if self._last_action is None or self._last_ctx is None:
            return 0.0
        savings = float(self.P - tel_after.C)
        reward = savings
        if rejected:
            reward -= 15.0
        if tel_after.U > self.U_hi:
            reward -= 10.0 * (tel_after.U - self.U_hi)
        if tel_after.U < self.U_tgt:
            reward += 2.0  # mild bonus for meeting efficiency target

        a = self._last_action
        x = self._last_ctx
        self.A[a] = self.A[a] + np.outer(x, x)
        self.b[a] = self.b[a] + reward * x
        return reward

    def propose(self, tel: Telemetry, ttl_ms: int = 2000):
        meta = super().propose(tel, ttl_ms=ttl_ms)
        rejected = bool(meta.get("response") and not meta["response"].get("admitted"))
        if meta.get("skipped"):
            rejected = False
        # Approximate post-state from response or current tel
        tel_after = tel
        if meta.get("response") and meta["response"].get("post_state"):
            ps = meta["response"]["post_state"]
            tel_after = Telemetry(
                ts_ms=tel.ts_ms,
                ell1_ms=tel.ell1_ms,
                r2_mbps=tel.r2_mbps,
                q1=int(ps.get("q1", tel.q1)),
                q2=int(ps.get("q2", tel.q2)),
                C=int(ps.get("C", tel.C)),
                u1=tel.u1,
                u2=tel.u2,
                U=tel.U,
                obs_version=tel.obs_version,
            )
        reward = self.update_reward(tel_after, rejected=rejected and not meta.get("skipped"))
        meta["bandit_reward"] = reward
        meta["bandit_action"] = self._last_action
        return meta


A_en_bandit = LinUCBEfficiencyAgent
