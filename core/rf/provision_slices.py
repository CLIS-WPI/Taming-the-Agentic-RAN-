#!/usr/bin/env python3
"""Attach SST/SD slice identities + static PDU IPs for AURA UE1/UE2.

Must fail (non-zero) until both IMSIs exist so the entrypoint retry loop
does not silently exit before add_users.py finishes.
"""
from __future__ import annotations

import os
import sys
import time

from pymongo import MongoClient

MONGODB_IP = os.environ.get("MONGODB_IP", "127.0.0.1")

UES = [
    {
        "imsi": "001010000000001",
        "ipv4": os.environ.get("UE1_PDU_IP", "10.45.0.2"),
        "sst": 1,
        "sd": "010203",
    },
    {
        "imsi": "001010000000002",
        "ipv4": os.environ.get("UE2_PDU_IP", "10.45.0.3"),
        "sst": 1,
        "sd": "010204",
    },
]


def main() -> None:
    client = MongoClient(f"mongodb://{MONGODB_IP}", serverSelectionTimeoutMS=2000)
    client.admin.command("ping")
    db = client["open5gs"]

    missing = []
    for ue in UES:
        if not db.subscribers.find_one({"imsi": ue["imsi"]}):
            missing.append(ue["imsi"])
    if missing:
        raise SystemExit(f"subscribers not ready yet: {missing}")

    for ue in UES:
        slice_doc = {
            "sst": ue["sst"],
            "sd": ue["sd"],
            "default_indicator": True,
            "session": [
                {
                    "name": "internet",
                    "type": 3,
                    "pcc_rule": [],
                    "ambr": {
                        "uplink": {"value": 1, "unit": 3},
                        "downlink": {"value": 1, "unit": 3},
                    },
                    "qos": {
                        "index": 9,
                        "arp": {
                            "priority_level": 8,
                            "pre_emption_capability": 1,
                            "pre_emption_vulnerability": 1,
                        },
                    },
                    "ue": {"ipv4": ue["ipv4"]},
                }
            ],
        }
        db.subscribers.update_one(
            {"imsi": ue["imsi"]},
            {"$set": {"slice": [slice_doc]}},
        )
        print(
            f"[provision] {ue['imsi']} → {ue['ipv4']} "
            f"sst={ue['sst']} sd={ue['sd']} dnn=internet",
            flush=True,
        )


if __name__ == "__main__":
    # Brief mongo wait; entrypoint also retries this whole script.
    for _ in range(15):
        try:
            main()
            sys.exit(0)
        except SystemExit as exc:
            msg = str(exc)
            if "not ready" in msg or "subscribers" in msg:
                time.sleep(1)
                continue
            raise
        except Exception as exc:  # noqa: BLE001
            print(f"[provision] retry: {exc}", flush=True)
            time.sleep(1)
    raise SystemExit("provision_slices failed")
