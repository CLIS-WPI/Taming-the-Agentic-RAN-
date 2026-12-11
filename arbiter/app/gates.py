"""AURA v2 four admission gates — evaluated in strict order."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional, Tuple

from .config import ArbiterConfig
from .models import Proposal, ResourceState
from .state import ArbiterState


@dataclass
class GateResult:
    admitted: bool
    reason: Optional[str] = None
    post_state: Optional[ResourceState] = None
    # Age of req_ts at the TTL check, which runs after this lock is held.
    proposal_age_ms: Optional[int] = None


def apply_changes(current: ResourceState, changes: dict) -> ResourceState:
    """Apply relative deltas to produce post-state (composite atomic)."""
    return ResourceState(
        q1=current.q1 + int(changes.get("q1", 0)),
        q2=current.q2 + int(changes.get("q2", 0)),
        C=current.C + int(changes.get("C", 0)),
    )


def watched_vars(proposal: Proposal) -> set:
    """Variables whose version the proposal claims to have observed."""
    watched = set(proposal.changes)
    if proposal.read_vars:
        watched.update(proposal.read_vars)
    return watched


def gate_stale_state(
    proposal: Proposal,
    state: ArbiterState,
    cfg: ArbiterConfig,
    now_ms: Optional[int] = None,
) -> Optional[str]:
    """Gate 1 — STALE_STATE (Freshness + TTL)."""
    if not cfg.enable_freshness:
        return None
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    if (now - proposal.req_ts_ms) > proposal.ttl_ms:
        return "STALE_STATE"
    with state._lock:
        for var in watched_vars(proposal):
            if proposal.obs_version < state.last_write_version.get(var, 0):
                return "STALE_STATE"
    return None


def gate_deadband(proposal: Proposal, cfg: ArbiterConfig) -> Optional[str]:
    """Gate 2 — DEADBAND: reject if max|delta| < epsilon."""
    if not cfg.enable_deadband:
        return None
    if max(abs(int(d)) for d in proposal.changes.values()) < cfg.epsilon_prb:
        return "DEADBAND"
    return None


def gate_dwell(
    proposal: Proposal,
    state: ArbiterState,
    cfg: ArbiterConfig,
    now_s: Optional[float] = None,
) -> Optional[str]:
    """Gate 3 — DWELL: reject if any changed var written within tau_d."""
    if not cfg.enable_dwell:
        return None
    now = now_s if now_s is not None else time.time()
    with state._lock:
        for var in proposal.changes:
            last = state.last_write_ts.get(var, 0.0)
            if (now - last) < cfg.tau_dwell_s:
                return "DWELL"
    return None


def gate_invariant(
    post: ResourceState,
    cfg: ArbiterConfig,
) -> Optional[str]:
    """Gate 4 — INVARIANT: q1+q2 <= C, C <= P, qi >= floor."""
    if not cfg.enable_invariant:
        return None
    if post.q1 + post.q2 > post.C:
        return "INVARIANT"
    if post.C > cfg.p_max:
        return "INVARIANT"
    if post.q1 < cfg.q1_floor or post.q2 < cfg.q2_floor:
        return "INVARIANT"
    if post.q1 < 0 or post.q2 < 0 or post.C < 0:
        return "INVARIANT"
    return None


def evaluate_proposal(
    proposal: Proposal,
    state: ArbiterState,
    cfg: Optional[ArbiterConfig] = None,
    now_ms: Optional[int] = None,
    now_s: Optional[float] = None,
) -> GateResult:
    """
    Evaluate gates in order:
      1. STALE_STATE  2. DEADBAND  3. DWELL  4. INVARIANT
    Bypass mode (Direct regime): skip gates 1–3; still optionally check invariant
    unless fully bypassed.
    """
    cfg = cfg or state.cfg
    current = state.snapshot()
    post = apply_changes(current, proposal.changes)

    if state.bypass:
        # Direct mode: skip policy gates, but still enforce physical bounds
        # (non-negative, floors, and C <= P). Without C<=P, Efficiency can
        # inflate C without limit under load and erase Direct's thrV/latV story.
        if post.q1 < 0 or post.q2 < 0 or post.C < 0:
            return GateResult(False, "INVARIANT", post)
        if post.C > cfg.p_max:
            return GateResult(False, "INVARIANT", post)
        if post.q1 < cfg.q1_floor or post.q2 < cfg.q2_floor:
            return GateResult(False, "INVARIANT", post)
        # Direct-Clip only. Unclipped Direct may request qi above the cell cap.
        if cfg.clip_physical and (post.q1 > cfg.p_max or post.q2 > cfg.p_max):
            return GateResult(False, "INVARIANT", post)
        return GateResult(True, None, post)

    for check in (
        lambda: gate_stale_state(proposal, state, cfg, now_ms=now_ms),
        lambda: gate_deadband(proposal, cfg),
        lambda: gate_dwell(proposal, state, cfg, now_s=now_s),
        lambda: gate_invariant(post, cfg),
    ):
        reason = check()
        if reason:
            return GateResult(False, reason, post)

    return GateResult(True, None, post)


def admit(
    proposal: Proposal,
    state: ArbiterState,
    cfg: Optional[ArbiterConfig] = None,
    now_ms: Optional[int] = None,
    now_s: Optional[float] = None,
) -> Tuple[GateResult, Optional[int]]:
    """Evaluate and commit under one lock. Returns (result, new_version)."""
    cfg = cfg or state.cfg
    with state._lock:
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        result = evaluate_proposal(proposal, state, cfg, now_ms=now_ms, now_s=now_s)
        result.proposal_age_ms = now_ms - int(proposal.req_ts_ms)
        if not result.admitted or result.post_state is None:
            return result, None
        new_version = state.apply_absolute(result.post_state, set(proposal.changes.keys()))
        return result, new_version
