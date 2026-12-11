#!/usr/bin/env python3
"""Stamp host time into a UDP probe and send it toward UE1's PDU address.

The packet has to leave the core namespace so it crosses UPF, gNB, and srsUE
before the UE probe reads it. The UE and the core share the host clock.
"""
from __future__ import annotations

import os
import socket
import struct
import time

UE1 = os.environ.get("UE1_PDU_IP", "10.45.0.2")
PORT = int(os.environ.get("OWD_UDP_PORT", "9103"))
PERIOD_S = float(os.environ.get("OWD_PERIOD_S", "0.05"))


def main() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq = 0
    print(f"[owd-sender] {UE1}:{PORT} every {PERIOD_S:.3f}s", flush=True)
    while True:
        t = time.time()
        try:
            sock.sendto(struct.pack("!Id", seq & 0xFFFFFFFF, t), (UE1, PORT))
        except OSError:
            time.sleep(PERIOD_S)
            continue
        seq += 1
        time.sleep(PERIOD_S)


if __name__ == "__main__":
    main()
