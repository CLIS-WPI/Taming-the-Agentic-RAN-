"""Runtime configuration for AURA v2 arbiter."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _b(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ArbiterConfig:
    quota_path: str = "/dev/shm/aura_quota.json"
    p_max: int = 51
    q1_floor: int = 8
    q2_floor: int = 8
    epsilon_prb: float = 1.0
    tau_dwell_s: float = 2.0
    q1_nominal: int = 20
    q2_nominal: int = 20
    c_nominal: int = 40
    composite_mode: bool = True
    host: str = "0.0.0.0"
    port: int = 8080
    # Ablation: when False, skip gates 1–3 (freshness/deadband/dwell)
    enable_freshness: bool = True
    enable_deadband: bool = True
    enable_dwell: bool = True
    enable_invariant: bool = True
    enable_priority: bool = True
    # Direct-Clip baseline only. The reported Direct regime leaves this off.
    clip_physical: bool = False

    @classmethod
    def from_env(cls) -> "ArbiterConfig":
        return cls(
            quota_path=os.environ.get("QUOTA_PATH", "/dev/shm/aura_quota.json"),
            p_max=_i("P_MAX", 51),
            q1_floor=_i("Q1_FLOOR", 8),
            q2_floor=_i("Q2_FLOOR", 8),
            epsilon_prb=_f("EPSILON_PRB", 1.0),
            tau_dwell_s=_f("TAU_DWELL_S", 2.0),
            q1_nominal=_i("Q1_NOMINAL", 20),
            q2_nominal=_i("Q2_NOMINAL", 20),
            c_nominal=_i("C_NOMINAL", 40),
            composite_mode=_b("COMPOSITE_MODE", True),
            host=os.environ.get("ARBITER_HOST", "0.0.0.0"),
            port=_i("ARBITER_PORT", 8080),
            enable_freshness=_b("ENABLE_FRESHNESS", True),
            enable_deadband=_b("ENABLE_DEADBAND", True),
            enable_dwell=_b("ENABLE_DWELL", True),
            enable_invariant=_b("ENABLE_INVARIANT", True),
            enable_priority=_b("ENABLE_PRIORITY", True),
            clip_physical=_b("CLIP_PHYSICAL", False),
        )
