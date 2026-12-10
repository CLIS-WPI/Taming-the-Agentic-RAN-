#!/usr/bin/env python3
"""
AURA MAC / RRM quota actuator (sim mode).

Enforces per-UE quotas (q1, q2) and hard cap C <= P:
  if q1 + q2 > C, scale proportionally: qi_eff = round(qi * C / (q1+q2))
Grants u_i per slot under offered load, logs to SQLite, and exposes a ZMQ-like
UDP control plane for UE traffic demand.

This is the clean fallback when OCUDU's native RRM lacks a hard C cap; the C++
hook in ../quota_hook mirrors the same JSON contract for a real OCUDU MAC patch.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple

QUOTA_PATH = os.environ.get("QUOTA_PATH", "/dev/shm/aura_quota.json")
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
P_MAX = int(os.environ.get("P_MAX", 51))
SLOT_MS = float(os.environ.get("SLOT_MS", 1.0))  # accelerated slot for sim
HTTP_PORT = int(os.environ.get("MAC_HTTP_PORT", 9000))

# Offered demand in PRBs (driven by UE / harness traffic scripts)
_demand = {"1": 20.0, "2": 20.0}
_load_mbps = {"1": 15.0, "2": 15.0}
_lock = threading.Lock()
_last_grant = {"u1": 0.0, "u2": 0.0, "U": 0.0, "q1_eff": 0, "q2_eff": 0, "ts_ms": 0}


def ensure_db() -> None:
    Path(TELEMETRY_DB).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(TELEMETRY_DB)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS mac_grants (
            ts_ms INTEGER,
            u1 REAL, u2 REAL, U REAL,
            q1 INTEGER, q2 INTEGER, C INTEGER,
            q1_eff INTEGER, q2_eff INTEGER,
            state_version INTEGER
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS telemetry (
            ts_ms INTEGER,
            ell1_ms REAL, r2_mbps REAL,
            q1 INTEGER, q2 INTEGER, C INTEGER,
            u1 REAL, u2 REAL, U REAL,
            obs_version INTEGER
        )
        """
    )
    con.commit()
    con.close()


def read_quota() -> Dict[str, Any]:
    try:
        with open(QUOTA_PATH) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"q1": 20, "q2": 20, "C": 40, "P": P_MAX, "state_version": 0}


def effective_quotas(q1: int, q2: int, C: int) -> Tuple[int, int]:
    total = q1 + q2
    if total <= C or total == 0:
        return q1, q2
    e1 = max(0, int(round(q1 * C / total)))
    e2 = max(0, C - e1)  # exact sum to C
    return e1, e2


def grant_slot(quota: Dict[str, Any]) -> Dict[str, float]:
    q1, q2, C = int(quota["q1"]), int(quota["q2"]), int(quota["C"])
    C = min(C, int(quota.get("P", P_MAX)))
    e1, e2 = effective_quotas(q1, q2, C)
    with _lock:
        d1, d2 = _demand["1"], _demand["2"]
    u1 = float(min(d1, e1))
    u2 = float(min(d2, e2))
    # If residual capacity under C after mins, give leftover to hungry UE
    used = u1 + u2
    residual = max(0.0, C - used)
    if residual > 0:
        if d1 > u1 and e1 > u1:
            take = min(residual, e1 - u1, d1 - u1)
            u1 += take
            residual -= take
        if residual > 0 and d2 > u2 and e2 > u2:
            take = min(residual, e2 - u2, d2 - u2)
            u2 += take
    U = (u1 + u2) / max(1, C)
    return {
        "u1": u1,
        "u2": u2,
        "U": U,
        "q1": q1,
        "q2": q2,
        "C": C,
        "q1_eff": e1,
        "q2_eff": e2,
        "state_version": int(quota.get("state_version", 0)),
    }


def scheduler_loop() -> None:
    ensure_db()
    while True:
        quota = read_quota()
        g = grant_slot(quota)
        ts = int(time.time() * 1000)
        g["ts_ms"] = ts
        with _lock:
            _last_grant.update(g)
        con = sqlite3.connect(TELEMETRY_DB)
        con.execute(
            """
            INSERT INTO mac_grants (
                ts_ms, u1, u2, U, q1, q2, C, q1_eff, q2_eff, state_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                ts,
                g["u1"],
                g["u2"],
                g["U"],
                g["q1"],
                g["q2"],
                g["C"],
                g["q1_eff"],
                g["q2_eff"],
                g["state_version"],
            ),
        )
        con.commit()
        con.close()
        time.sleep(SLOT_MS / 1000.0)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: N802
        return

    def _json(self, code: int, obj: Any) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/grant"):
            with _lock:
                self._json(200, dict(_last_grant))
            return
        if self.path.startswith("/quota"):
            self._json(200, read_quota())
            return
        if self.path.startswith("/health"):
            self._json(200, {"status": "ok"})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode() or "{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "bad json"})
            return
        if self.path.startswith("/demand"):
            with _lock:
                if "ue1" in data:
                    _demand["1"] = float(data["ue1"])
                if "ue2" in data:
                    _demand["2"] = float(data["ue2"])
                if "load1_mbps" in data:
                    _load_mbps["1"] = float(data["load1_mbps"])
                if "load2_mbps" in data:
                    _load_mbps["2"] = float(data["load2_mbps"])
            self._json(200, {"ok": True, "demand": dict(_demand), "load": dict(_load_mbps)})
            return
        self._json(404, {"error": "not found"})


def main() -> None:
    # Seed quota file if arbiter hasn't written yet
    if not Path(QUOTA_PATH).exists():
        Path(QUOTA_PATH).parent.mkdir(parents=True, exist_ok=True)
        Path(QUOTA_PATH).write_text(
            json.dumps(
                {
                    "q1": 20,
                    "q2": 20,
                    "C": 40,
                    "P": P_MAX,
                    "state_version": 0,
                    "q1_eff": 20,
                    "q2_eff": 20,
                    "ts_ms": int(time.time() * 1000),
                }
            )
        )
    threading.Thread(target=scheduler_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Handler)
    print(f"[mac_sim] listening on :{HTTP_PORT}, quota={QUOTA_PATH}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
