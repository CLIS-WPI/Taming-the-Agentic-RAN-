"""Proposal / response schemas for AURA v2."""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class Priority(str, Enum):
    SLA_RESTORE = "SLA_RESTORE"
    THROUGHPUT = "THROUGHPUT"
    EFFICIENCY = "EFFICIENCY"


PRIORITY_RANK = {
    Priority.SLA_RESTORE: 3,
    Priority.THROUGHPUT: 2,
    Priority.EFFICIENCY: 1,
}


class ResourceState(BaseModel):
    q1: int
    q2: int
    C: int

    def as_dict(self) -> Dict[str, int]:
        return {"q1": self.q1, "q2": self.q2, "C": self.C}


class Proposal(BaseModel):
    agent_id: str
    obs_version: int = Field(..., ge=0)
    req_ts_ms: int
    ttl_ms: int = Field(default=2000, gt=0)
    priority: Priority = Priority.EFFICIENCY
    # Absolute deltas applied to current state (e.g. {"q1": 2, "C": 2})
    changes: Dict[str, int]
    # Variables the agent read. A later write to any of them invalidates the proposal.
    read_vars: Optional[List[str]] = None

    @field_validator("changes")
    @classmethod
    def validate_changes(cls, v: Dict[str, int]) -> Dict[str, int]:
        if not v:
            raise ValueError("changes must be non-empty")
        allowed = {"q1", "q2", "C"}
        unknown = set(v) - allowed
        if unknown:
            raise ValueError(f"unknown change keys: {unknown}")
        return v

    @field_validator("read_vars")
    @classmethod
    def validate_read_vars(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        allowed = {"q1", "q2", "C"}
        unknown = set(v) - allowed
        if unknown:
            raise ValueError(f"unknown read_vars: {unknown}")
        return v


class AdmissionDecision(BaseModel):
    admitted: bool
    reason: Optional[str] = None
    new_version: Optional[int] = None
    current_state: Optional[Dict[str, Any]] = None
    post_state: Optional[Dict[str, int]] = None
    arbiter_ms: float = 0.0
    # now - req_ts at the TTL check, after the admit lock is held.
    proposal_age_ms: Optional[int] = None


class GateConfigOverride(BaseModel):
    """Runtime ablation overrides for Stage 1 Invariant-Only / Direct modes."""
    enable_freshness: Optional[bool] = None
    enable_deadband: Optional[bool] = None
    enable_dwell: Optional[bool] = None
    enable_invariant: Optional[bool] = None
    enable_priority: Optional[bool] = None
    epsilon_prb: Optional[float] = None
    tau_dwell_s: Optional[float] = None
    q1_floor: Optional[int] = None
    q2_floor: Optional[int] = None
    p_max: Optional[int] = None
    bypass: Optional[bool] = None  # Direct mode: admit all valid proposals
    clip_physical: Optional[bool] = None  # Direct-Clip: also reject qi > P
