#!/usr/bin/env python3
"""
Strict lockstep REQ/REP multi-UE ZMQ IQ broker.

Do NOT continuously drain gNB TX (that causes RF overflow). Instead:
  DL: wait for UE REQ(s) → one REQ to gNB TX → fan-out same IQ to waiting UEs
  UL: on gNB RX REQ → REQ both UE TX sockets → complex-sum → reply
"""
from __future__ import annotations

import os
import struct
import threading
import time

import zmq

GNB_HOST = os.environ.get("GNB_HOST", "10.28.0.11")
UE1_HOST = os.environ.get("UE1_HOST", "10.28.0.21")
UE2_HOST = os.environ.get("UE2_HOST", "10.28.0.22")
GNB_TX = int(os.environ.get("GNB_TX_PORT", 2000))
GNB_RX = int(os.environ.get("GNB_RX_PORT", 2001))
UE1_TX = int(os.environ.get("UE1_TX_PORT", 2101))
UE1_RX = int(os.environ.get("UE1_RX_PORT", 2100))
UE2_TX = int(os.environ.get("UE2_TX_PORT", 2201))
UE2_RX = int(os.environ.get("UE2_RX_PORT", 2200))
UE_WAIT_MS = int(os.environ.get("UE_WAIT_MS", "5"))


def _sum_iq(a: bytes, b: bytes) -> bytes:
    if not a:
        return b
    if not b:
        return a
    n = min(len(a), len(b)) // 8 * 8
    if n <= 0:
        return a or b
    out = bytearray(n)
    for i in range(0, n, 8):
        i1, q1 = struct.unpack_from("<ff", a, i)
        i2, q2 = struct.unpack_from("<ff", b, i)
        struct.pack_into("<ff", out, i, i1 + i2, q1 + q2)
    return bytes(out)


def dl_loop(ctx: zmq.Context) -> None:
    req = ctx.socket(zmq.REQ)
    req.setsockopt(zmq.LINGER, 0)
    while True:
        try:
            req.connect(f"tcp://{GNB_HOST}:{GNB_TX}")
            break
        except Exception as exc:
            print(f"[broker] DL wait gNB: {exc}", flush=True)
            time.sleep(1)

    rep1 = ctx.socket(zmq.REP)
    rep2 = ctx.socket(zmq.REP)
    for sock, port in ((rep1, UE1_RX), (rep2, UE2_RX)):
        sock.setsockopt(zmq.LINGER, 0)
        sock.bind(f"tcp://0.0.0.0:{port}")
    print(f"[broker] DL lockstep gNB:{GNB_TX} → UEs :{UE1_RX},:{UE2_RX}", flush=True)

    poller = zmq.Poller()
    poller.register(rep1, zmq.POLLIN)
    poller.register(rep2, zmq.POLLIN)

    while True:
        try:
            # Block until at least one UE asks for DL IQ
            socks = dict(poller.poll())
            if not socks:
                continue
            waiting = []
            for rep in (rep1, rep2):
                if rep in socks:
                    rep.recv()
                    waiting.append(rep)
            # Opportunistically collect the other UE if it asks within UE_WAIT_MS
            if len(waiting) == 1:
                more = dict(poller.poll(UE_WAIT_MS))
                for rep in (rep1, rep2):
                    if rep in more and rep not in waiting:
                        rep.recv()
                        waiting.append(rep)

            req.send(b"")
            samples = req.recv()
            for rep in waiting:
                rep.send(samples)
        except Exception as exc:
            print("[broker] dl:", exc, flush=True)
            time.sleep(0.001)


def ul_loop(ctx: zmq.Context) -> None:
    req1 = ctx.socket(zmq.REQ)
    req2 = ctx.socket(zmq.REQ)
    for sock, host, port, name in (
        (req1, UE1_HOST, UE1_TX, "ue1"),
        (req2, UE2_HOST, UE2_TX, "ue2"),
    ):
        sock.setsockopt(zmq.LINGER, 0)
        sock.setsockopt(zmq.RCVTIMEO, 10)
        sock.setsockopt(zmq.SNDTIMEO, 10)
        while True:
            try:
                sock.connect(f"tcp://{host}:{port}")
                print(f"[broker] UL connect {name} {host}:{port}", flush=True)
                break
            except Exception as exc:
                print(f"[broker] UL wait {name}: {exc}", flush=True)
                time.sleep(1)

    rep = ctx.socket(zmq.REP)
    rep.setsockopt(zmq.LINGER, 0)
    rep.bind(f"tcp://0.0.0.0:{GNB_RX}")
    print(f"[broker] UL lockstep ← :{GNB_RX}", flush=True)

    def pull(sock: zmq.Socket) -> bytes:
        try:
            sock.send(b"")
            return sock.recv()
        except zmq.Again:
            return b""
        except Exception:
            # Reset REQ state after failure
            try:
                sock.setsockopt(zmq.REQ_RELAXED, 1)
                sock.setsockopt(zmq.REQ_CORRELATE, 1)
            except Exception:
                pass
            return b""

    while True:
        try:
            rep.recv()
            b1 = pull(req1)
            b2 = pull(req2)
            out = _sum_iq(b1, b2)
            if not out:
                # Keep gNB alive with a silent buffer matching last non-empty size if any
                out = b"\x00" * 15360  # ~1920 complex floats fallback
            rep.send(out)
        except Exception as exc:
            print("[broker] ul:", exc, flush=True)
            time.sleep(0.001)


def main() -> None:
    ctx = zmq.Context.instance()
    threading.Thread(target=dl_loop, args=(ctx,), daemon=True).start()
    threading.Thread(target=ul_loop, args=(ctx,), daemon=True).start()
    print("[broker] lockstep multi-UE running", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
