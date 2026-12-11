"""Unit tests for AURA v2 admission gates (all four, strict order)."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from app.config import ArbiterConfig
from app.gates import admit, apply_changes, evaluate_proposal
from app.models import Priority, Proposal
from app.state import ArbiterState


@pytest.fixture
def cfg(tmp_path: Path) -> ArbiterConfig:
    return ArbiterConfig(
        quota_path=str(tmp_path / "aura_quota.json"),
        p_max=51,
        q1_floor=8,
        q2_floor=8,
        epsilon_prb=1,
        tau_dwell_s=2.0,
        q1_nominal=15,
        q2_nominal=15,
        c_nominal=40,  # slack = 10 so non-composite +q works
        composite_mode=True,
        enable_freshness=True,
        enable_deadband=True,
        enable_dwell=True,
        enable_invariant=True,
    )


@pytest.fixture
def state(cfg: ArbiterConfig) -> ArbiterState:
    s = ArbiterState(cfg)
    past = time.time() - 10.0
    for var in ("q1", "q2", "C"):
        s.last_write_ts[var] = past
    return s


def _prop(
    changes,
    obs_version=0,
    req_ts_ms=None,
    ttl_ms=2000,
    priority=Priority.SLA_RESTORE,
    agent="A_test",
    read_vars=None,
):
    return Proposal(
        agent_id=agent,
        obs_version=obs_version,
        req_ts_ms=req_ts_ms if req_ts_ms is not None else int(time.time() * 1000),
        ttl_ms=ttl_ms,
        priority=priority,
        changes=changes,
        read_vars=read_vars,
    )


def _fresh(state: ArbiterState) -> None:
    """Backdate dwell clocks and sync obs to current version."""
    past = time.time() - 10.0
    for var in ("q1", "q2", "C"):
        state.last_write_ts[var] = past


# ---------------------------------------------------------------------------
# Gate 1 — STALE_STATE
# ---------------------------------------------------------------------------
class TestStaleState:
    def test_reject_expired_ttl(self, state):
        p = _prop({"q1": 2}, req_ts_ms=int(time.time() * 1000) - 5000, ttl_ms=2000)
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "STALE_STATE"

    def test_reject_obs_version_behind_last_write(self, state):
        ok, ver = admit(_prop({"q1": 2}, obs_version=0), state)
        assert ok.admitted and ver == 1
        _fresh(state)
        p = _prop({"q1": 2}, obs_version=0)  # behind last_write_version[q1]=1
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "STALE_STATE"

    def test_accept_fresh(self, state):
        p = _prop({"q1": 2}, obs_version=0)
        r = evaluate_proposal(p, state)
        assert r.admitted is True


# ---------------------------------------------------------------------------
# Gate 2 — DEADBAND
# ---------------------------------------------------------------------------
class TestDeadband:
    def test_reject_zero_delta(self, state):
        p = _prop({"q1": 0})
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "DEADBAND"

    def test_reject_below_epsilon(self, state):
        state.update_cfg(epsilon_prb=3)
        p = _prop({"q1": 2})
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "DEADBAND"

    def test_accept_at_epsilon(self, state):
        p = _prop({"C": -1})
        r = evaluate_proposal(p, state)
        assert r.admitted is True


# ---------------------------------------------------------------------------
# Gate 3 — DWELL
# ---------------------------------------------------------------------------
class TestDwell:
    def test_reject_within_tau(self, state):
        ok, _ = admit(_prop({"q1": 2}), state)
        assert ok.admitted
        p = _prop({"q1": 2}, obs_version=state.version())
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "DWELL"

    def test_accept_after_tau(self, state):
        ok, _ = admit(_prop({"q1": 2}), state)
        assert ok.admitted
        _fresh(state)
        p = _prop({"q1": 2}, obs_version=state.version())
        r = evaluate_proposal(p, state)
        assert r.admitted is True

    def test_dwell_only_checks_changed_vars(self, state):
        ok, _ = admit(_prop({"q1": 2}), state)
        assert ok.admitted
        p = _prop({"q2": 2}, obs_version=state.version())
        r = evaluate_proposal(p, state)
        assert r.admitted is True


# ---------------------------------------------------------------------------
# Gate 4 — INVARIANT
# ---------------------------------------------------------------------------
class TestInvariant:
    def test_reject_sum_q_gt_C(self, state):
        state.force_set(20, 20, 40)
        _fresh(state)
        p = _prop({"q1": 2}, obs_version=state.version())
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "INVARIANT"

    def test_reject_C_gt_P(self, state):
        state.force_set(10, 10, 50)
        _fresh(state)
        p = _prop({"C": 2}, obs_version=state.version())  # 52 > 51
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "INVARIANT"

    def test_reject_below_floor(self, state):
        state.force_set(8, 20, 40)
        _fresh(state)
        p = _prop({"q1": -1}, obs_version=state.version())
        r = evaluate_proposal(p, state)
        assert r.admitted is False
        assert r.reason == "INVARIANT"

    def test_composite_escapes_zero_slack(self, state):
        """A_sl composite {q1:+2, C:+2} escapes sum qi == C deadlock."""
        state.force_set(20, 20, 40)
        _fresh(state)
        r1 = evaluate_proposal(_prop({"q1": 2}, obs_version=state.version()), state)
        assert r1.admitted is False and r1.reason == "INVARIANT"
        r2, ver = admit(_prop({"q1": 2, "C": 2}, obs_version=state.version()), state)
        assert r2.admitted is True
        assert ver is not None
        snap = state.snapshot()
        assert snap.q1 == 22 and snap.C == 42 and snap.q1 + snap.q2 <= snap.C


# ---------------------------------------------------------------------------
# Gate order & apply helper
# ---------------------------------------------------------------------------
class TestOrderAndApply:
    def test_apply_changes(self):
        from app.models import ResourceState

        cur = ResourceState(q1=20, q2=20, C=40)
        post = apply_changes(cur, {"q1": 2, "C": -3})
        assert post.q1 == 22 and post.q2 == 20 and post.C == 37

    def test_stale_checked_before_invariant(self, state):
        p = _prop({"q1": 100}, req_ts_ms=int(time.time() * 1000) - 99999, ttl_ms=1)
        r = evaluate_proposal(p, state)
        assert r.reason == "STALE_STATE"

    def test_deadband_before_dwell(self, state):
        ok, _ = admit(_prop({"q1": 2}), state)
        assert ok.admitted
        p = _prop({"q1": 0}, obs_version=state.version())
        r = evaluate_proposal(p, state)
        assert r.reason == "DEADBAND"

    def test_ablation_invariant_only(self, state):
        state.update_cfg(
            enable_freshness=False,
            enable_deadband=False,
            enable_dwell=False,
            enable_invariant=True,
        )
        ok, _ = admit(_prop({"C": -2}), state)
        assert ok.admitted
        r = evaluate_proposal(_prop({"C": -2}, obs_version=state.version()), state)
        assert r.admitted is True

    def test_bypass_direct_mode(self, state):
        state.bypass = True
        state.force_set(20, 20, 40)
        r, ver = admit(_prop({"q1": 5}, obs_version=state.version()), state)
        assert r.admitted is True
        assert state.snapshot().q1 == 25

    def test_quota_file_written(self, state, cfg):
        admit(_prop({"C": -2}), state)
        data = Path(cfg.quota_path).read_text()
        assert '"q1"' in data and '"C"' in data


class TestSerialization:
    def test_concurrent_commits_do_not_drop_an_accepted_write(self, state):
        """Both q1+=2 and q2+=2 accepted must land on (20, 18, 48), not a lost update."""
        state.force_set(18, 16, 48)
        _fresh(state)
        obs = state.version()
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()

        def worker(changes, agent):
            barrier.wait()
            result, _ver = admit(_prop(changes, obs_version=obs, agent=agent), state)
            with lock:
                results.append(result.admitted)

        threads = [
            threading.Thread(target=worker, args=({"q1": 2}, "A")),
            threading.Thread(target=worker, args=({"q2": 2}, "B")),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        snap = state.snapshot()
        n_ok = sum(1 for ok in results if ok)
        if n_ok == 2:
            assert (snap.q1, snap.q2, snap.C) == (20, 18, 48)
        elif n_ok == 1:
            assert snap.q1 + snap.q2 == 36 and snap.C == 48
        else:
            assert (snap.q1, snap.q2, snap.C) == (18, 16, 48)
        assert not (n_ok == 2 and (snap.q1, snap.q2) in {(20, 16), (18, 18)})

    def test_read_set_rejects_q1_proposal_after_c_write(self, state):
        state.force_set(18, 16, 48)
        _fresh(state)
        obs = state.version()
        ok, _ = admit(_prop({"C": -2}, obs_version=obs), state)
        assert ok.admitted
        _fresh(state)
        stale = _prop({"q1": 2}, obs_version=obs, read_vars=["q1", "q2", "C"])
        r = evaluate_proposal(stale, state)
        assert r.admitted is False
        assert r.reason == "STALE_STATE"

    def test_alternating_q1_returns_to_start(self, state):
        """Freshness, dwell, and the invariant do not force termination."""
        state.force_set(18, 16, 48)
        for i in range(20):
            _fresh(state)
            delta = 2 if i % 2 == 0 else -2
            result, _ver = admit(
                _prop({"q1": delta}, obs_version=state.version()),
                state,
            )
            assert result.admitted is True
        snap = state.snapshot()
        assert (snap.q1, snap.q2, snap.C) == (18, 16, 48)

    def test_direct_clip_rejects_qi_above_p(self, state):
        state.bypass = True
        state.force_set(18, 16, 48)
        _fresh(state)
        state.update_cfg(clip_physical=False)
        open_q = evaluate_proposal(
            _prop({"q1": 130}, obs_version=state.version()), state
        )
        assert open_q.admitted is True
        state.update_cfg(clip_physical=True)
        clipped = evaluate_proposal(
            _prop({"q1": 130}, obs_version=state.version()), state
        )
        assert clipped.admitted is False
        assert clipped.reason == "INVARIANT"


class TestDelayInjection:
    def test_stale_ttl_and_dwell_fire(self, state):
        state.update_cfg(tau_dwell_s=1.0)
        expired = _prop(
            {"q1": 2},
            obs_version=state.version(),
            req_ts_ms=int(time.time() * 1000) - 5000,
            ttl_ms=1000,
        )
        stale = evaluate_proposal(expired, state)
        assert stale.admitted is False and stale.reason == "STALE_STATE"

        ok, _ver = admit(_prop({"q1": 2}, obs_version=state.version()), state)
        assert ok.admitted
        rapid = _prop({"q1": 2}, obs_version=state.version())
        dwell = evaluate_proposal(rapid, state)
        assert dwell.admitted is False and dwell.reason == "DWELL"
