#!/usr/bin/env python3
"""Near-RT RIC / E2 collector: unifies MAC grants + UE metrics into telemetry SQLite."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.request
from pathlib import Path

GNB = os.environ.get("GNB_ADDR", "10.28.0.11")
UE1 = os.environ.get("UE1_ADDR", "10.28.0.21")
UE2 = os.environ.get("UE2_ADDR", "10.28.0.22")
TELEMETRY_DB = os.environ.get("TELEMETRY_DB", "/telemetry/telemetry.sqlite")
QUOTA_PATH = os.environ.get("QUOTA_PATH", "/dev/shm/aura_quota.json")
POLL_MS = int(os.environ.get("POLL_MS", 50))
MAC_PORT = int(os.environ.get("MAC_HTTP_PORT", 9000))
AURA_MODE = os.environ.get("AURA_MODE", "sim")
MAC_GRANTS_JSON = os.environ.get("MAC_GRANTS_JSON", "/telemetry/mac_grants.json")


def ensure_db() -> None:
    Path(TELEMETRY_DB).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(TELEMETRY_DB)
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
    con.execute("CREATE INDEX IF NOT EXISTS idx_tel_ts ON telemetry(ts_ms)")
    con.commit()
    con.close()


def http_json(url: str, timeout: float = 0.5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def read_quota():
    try:
        with open(QUOTA_PATH) as f:
            return json.load(f)
    except Exception:
        return {"q1": 20, "q2": 20, "C": 40, "state_version": 0}


def read_mac_grants_file() -> dict:
    try:
        with open(MAC_GRANTS_JSON) as f:
            return json.load(f)
    except Exception:
        return {}


def loop() -> None:
    ensure_db()
    print(f"[ric] collecting → {TELEMETRY_DB} mode={AURA_MODE}", flush=True)
    while True:
        # Quota version first, so a KPI is never paired with a newer write.
        q = read_quota()
        grant = http_json(f"http://{GNB}:{MAC_PORT}/grant") or {}
        if AURA_MODE == "rf" and not grant:
            grant = read_mac_grants_file()
        # In RF mode UE probes bind on PDU IPs (10.45.0.x)
        ue1 = os.environ.get("UE1_ADDR", UE1)
        ue2 = os.environ.get("UE2_ADDR", UE2)
        m1 = http_json(f"http://{ue1}:8088/metrics") or {}
        m2 = http_json(f"http://{ue2}:8088/metrics") or {}
        # TTL and the row timestamp cover the oldest sample either UE used.
        starts = [
            m1.get("ell_window_start_ms") or m1.get("sample_ts_ms"),
            m2.get("r2_window_start_ms") or m2.get("sample_ts_ms"),
        ]
        starts = [int(s) for s in starts if s]
        ts = min(starts) if starts else int(time.time() * 1000)
        ell = m1.get("ell1_ms")
        r2 = m2.get("r2_mbps")
        row = (
            ts,
            None if ell is None else float(ell),
            None if r2 is None else float(r2),
            int(q.get("q1", grant.get("q1", 20))),
            int(q.get("q2", grant.get("q2", 20))),
            int(q.get("C", grant.get("C", 40))),
            float(grant.get("u1", 0.0)),
            float(grant.get("u2", 0.0)),
            float(grant.get("U", 0.0)),
            int(q.get("state_version", grant.get("state_version", 0))),
        )
        con = sqlite3.connect(TELEMETRY_DB)
        con.execute(
            """
            INSERT INTO telemetry (
                ts_ms, ell1_ms, r2_mbps, q1, q2, C, u1, u2, U, obs_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            row,
        )
        con.commit()
        con.close()
        time.sleep(POLL_MS / 1000.0)


if __name__ == "__main__":
    loop()
