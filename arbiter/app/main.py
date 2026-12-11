"""AURA v2 FastAPI arbiter service — sole writer of /dev/shm/aura_quota.json."""
from __future__ import annotations

import time
from typing import Any, Dict

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .config import ArbiterConfig
from .gates import admit
from .models import AdmissionDecision, GateConfigOverride, Proposal
from .state import ArbiterState

cfg = ArbiterConfig.from_env()
state = ArbiterState(cfg)

app = FastAPI(title="AURA v2 Arbiter", version="2.0.0")


@app.get("/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "state_version": state.version(), "quota_path": cfg.quota_path}


@app.get("/state")
def get_state() -> Dict[str, Any]:
    return state.to_public()


@app.post("/propose", response_model=AdmissionDecision)
def propose(proposal: Proposal) -> AdmissionDecision:
    t0 = time.perf_counter()
    result, new_version = admit(proposal, state)
    arbiter_ms = (time.perf_counter() - t0) * 1000.0
    if result.admitted:
        return AdmissionDecision(
            admitted=True,
            new_version=new_version,
            current_state=state.to_public(),
            post_state=result.post_state.as_dict() if result.post_state else None,
            arbiter_ms=arbiter_ms,
            proposal_age_ms=result.proposal_age_ms,
        )
    return AdmissionDecision(
        admitted=False,
        reason=result.reason,
        current_state=state.to_public(),
        post_state=result.post_state.as_dict() if result.post_state else None,
        arbiter_ms=arbiter_ms,
        proposal_age_ms=result.proposal_age_ms,
    )


@app.post("/admin/reset")
def reset() -> Dict[str, Any]:
    v = state.reset_to_nominal()
    return {"ok": True, "new_version": v, "state": state.to_public()}


@app.post("/admin/force")
def force(body: Dict[str, int]) -> Dict[str, Any]:
    q1 = int(body.get("q1", state.q1))
    q2 = int(body.get("q2", state.q2))
    C = int(body.get("C", state.C))
    v = state.force_set(q1, q2, C)
    return {"ok": True, "new_version": v, "state": state.to_public()}


@app.post("/admin/config")
def set_config(body: GateConfigOverride) -> Dict[str, Any]:
    """Ablation / Direct-mode control used by the experiment harness."""
    overrides = body.model_dump(exclude_none=True)
    bypass = overrides.pop("bypass", None)
    if bypass is not None:
        state.bypass = bool(bypass)
    if overrides:
        state.update_cfg(**overrides)
    return {
        "ok": True,
        "bypass": state.bypass,
        "cfg": {
            "enable_freshness": state.cfg.enable_freshness,
            "enable_deadband": state.cfg.enable_deadband,
            "enable_dwell": state.cfg.enable_dwell,
            "enable_invariant": state.cfg.enable_invariant,
            "enable_priority": state.cfg.enable_priority,
            "epsilon_prb": state.cfg.epsilon_prb,
            "tau_dwell_s": state.cfg.tau_dwell_s,
            "q1_floor": state.cfg.q1_floor,
            "q2_floor": state.cfg.q2_floor,
            "p_max": state.cfg.p_max,
            "clip_physical": state.cfg.clip_physical,
        },
    }


@app.get("/")
def root() -> JSONResponse:
    return JSONResponse(
        {
            "service": "aura-arbiter",
            "version": "2.0.0",
            "gates": ["STALE_STATE", "DEADBAND", "DWELL", "INVARIANT"],
            "priority": ["SLA_RESTORE", "THROUGHPUT", "EFFICIENCY"],
        }
    )
