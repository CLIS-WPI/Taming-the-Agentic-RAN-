"""Mutable arbiter state with monotonic versioning and quota file I/O."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, Optional

from .config import ArbiterConfig
from .models import ResourceState


class ArbiterState:
    """Thread-safe shared RRM state x = (q1, q2, C) with per-variable metadata."""

    def __init__(self, cfg: ArbiterConfig):
        self.cfg = cfg
        self._lock = threading.RLock()
        self.state_version: int = 0
        self.q1 = cfg.q1_nominal
        self.q2 = cfg.q2_nominal
        self.C = cfg.c_nominal
        now = time.time()
        self.last_write_ts: Dict[str, float] = {"q1": now, "q2": now, "C": now}
        self.last_write_version: Dict[str, int] = {"q1": 0, "q2": 0, "C": 0}
        self.bypass = False
        self._ensure_quota_file()

    def snapshot(self) -> ResourceState:
        with self._lock:
            return ResourceState(q1=self.q1, q2=self.q2, C=self.C)

    def version(self) -> int:
        with self._lock:
            return self.state_version

    def to_public(self) -> Dict:
        with self._lock:
            return {
                "state_version": self.state_version,
                "q1": self.q1,
                "q2": self.q2,
                "C": self.C,
                "last_write_ts": dict(self.last_write_ts),
                "last_write_version": dict(self.last_write_version),
                "bypass": self.bypass,
            }

    def apply_absolute(self, post: ResourceState, changed_vars: set[str]) -> int:
        """Commit post-state; increment state_version; update per-var metadata; write quota."""
        with self._lock:
            self.q1 = post.q1
            self.q2 = post.q2
            self.C = post.C
            self.state_version += 1
            now = time.time()
            for var in changed_vars:
                self.last_write_ts[var] = now
                self.last_write_version[var] = self.state_version
            self._write_quota_unlocked()
            return self.state_version

    def reset_to_nominal(self) -> int:
        with self._lock:
            self.q1 = self.cfg.q1_nominal
            self.q2 = self.cfg.q2_nominal
            self.C = self.cfg.c_nominal
            self.state_version += 1
            now = time.time()
            for var in ("q1", "q2", "C"):
                self.last_write_ts[var] = now
                self.last_write_version[var] = self.state_version
            self._write_quota_unlocked()
            return self.state_version

    def force_set(self, q1: int, q2: int, C: int) -> int:
        with self._lock:
            self.q1 = q1
            self.q2 = q2
            self.C = C
            self.state_version += 1
            now = time.time()
            for var in ("q1", "q2", "C"):
                self.last_write_ts[var] = now
                self.last_write_version[var] = self.state_version
            self._write_quota_unlocked()
            return self.state_version

    def _ensure_quota_file(self) -> None:
        path = Path(self.cfg.quota_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._write_quota_unlocked()

    def _write_quota_unlocked(self) -> None:
        """Atomic write of quota JSON for MAC scheduler / sim actuator."""
        payload = {
            "q1": self.q1,
            "q2": self.q2,
            "C": self.C,
            "P": self.cfg.p_max,
            "state_version": self.state_version,
            "ts_ms": int(time.time() * 1000),
            # Effective quotas after proportional scale-down if sum > C
            "q1_eff": self._scaled(self.q1),
            "q2_eff": self._scaled(self.q2),
        }
        path = Path(self.cfg.quota_path)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".aura_quota_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(payload, f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _scaled(self, qi: int) -> int:
        total = self.q1 + self.q2
        if total <= self.C or total == 0:
            return qi
        return max(0, int(round(qi * self.C / total)))

    def update_cfg(self, **kwargs) -> None:
        # Rebuild frozen dataclass with overrides (used for ablation)
        data = {
            "quota_path": self.cfg.quota_path,
            "p_max": self.cfg.p_max,
            "q1_floor": self.cfg.q1_floor,
            "q2_floor": self.cfg.q2_floor,
            "epsilon_prb": self.cfg.epsilon_prb,
            "tau_dwell_s": self.cfg.tau_dwell_s,
            "q1_nominal": self.cfg.q1_nominal,
            "q2_nominal": self.cfg.q2_nominal,
            "c_nominal": self.cfg.c_nominal,
            "composite_mode": self.cfg.composite_mode,
            "host": self.cfg.host,
            "port": self.cfg.port,
            "enable_freshness": self.cfg.enable_freshness,
            "enable_deadband": self.cfg.enable_deadband,
            "enable_dwell": self.cfg.enable_dwell,
            "enable_invariant": self.cfg.enable_invariant,
            "enable_priority": self.cfg.enable_priority,
            "clip_physical": self.cfg.clip_physical,
        }
        data.update({k: v for k, v in kwargs.items() if v is not None and k in data})
        self.cfg = ArbiterConfig(**data)
