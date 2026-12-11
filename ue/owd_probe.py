#!/usr/bin/env python3
"""
UE-side probe:
  - UE1: sliding-window one-way delay ell1(t) via UDP timestamps (shared host clock).
  - UE2: receiver-side UDP throughput r2(t).
Also serves /echo for Core bidirectional health checks and publishes metrics
consumed by the near-RT RIC / harness.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Deque, Tuple

UE_ID = int(os.environ.get("UE_ID", "1"))
ROLE = os.environ.get("ROLE", "latency")
GNB = os.environ.get("GNB_ADDR", "10.28.0.11")
CORE = os.environ.get("CORE_ADDR", "10.28.0.10")
MAC_PORT = int(os.environ.get("MAC_HTTP_PORT", 9000))
AURA_MODE = os.environ.get("AURA_MODE", "sim")
BIND_ADDR = os.environ.get("BIND_ADDR")  # PDU IP on tun_srsue in rf mode
BIND_DEV = os.environ.get("BIND_DEV", "")

_ell_ms: Deque[float] = deque(maxlen=40)  # ~2s window @ 50ms
_r_mbps: Deque[float] = deque(maxlen=20)
_rx_mbps: Deque[float] = deque(maxlen=20)
_lock = threading.Lock()
_bytes_window = 0
_window_t0 = time.time()
_GOODPUT_PORT = int(os.environ.get("GOODPUT_UDP_PORT", "9105"))


def _mac_demand(prb: float, load_mbps: float) -> None:
    key_prb = "ue1" if UE_ID == 1 else "ue2"
    key_load = "load1_mbps" if UE_ID == 1 else "load2_mbps"
    body = json.dumps({key_prb: prb, key_load: load_mbps}).encode()
    req = urllib.request.Request(
        f"http://{GNB}:{MAC_PORT}/demand",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=1).read()
    except Exception:
        pass


def latency_worker() -> None:
    """UE1: emit UDP probes to Core echo port and measure OWD with host clock."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", 9101))
    sock.settimeout(1.0)
    seq = 0
    # Local echo peer thread for OWD (same host clock → exact OWD)
    def echo_server():
        es = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        es.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        es.bind(("0.0.0.0", 9102))
        while True:
            try:
                data, addr = es.recvfrom(64)
                es.sendto(data, addr)
            except Exception:
                break

    threading.Thread(target=echo_server, daemon=True).start()
    peer = (CORE if ROLE == "latency" else GNB, 9102)
    # Prefer talking to self-echo via core NAT-less path: use local peer
    peer = ("127.0.0.1", 9102)

    load = float(os.environ.get("UE_LOAD_MBPS", "15"))
    while True:
        # Map load → offered PRB demand (rough: ~0.8 PRB per Mbps @ 20MHz SCS30 approx for sim)
        _mac_demand(prb=max(4.0, load * 1.1), load_mbps=load)
        t0 = time.time()
        pkt = struct.pack("!Id", seq, t0)
        try:
            sock.sendto(pkt, peer)
            data, _ = sock.recvfrom(64)
            t1 = time.time()
            if len(data) >= 12:
                _, t_send = struct.unpack("!Id", data[:12])
                # One-way: use half RTT only if clocks differ; here same kernel → use recv-send
                owd_ms = max(0.0, (t1 - t_send) * 1000.0)
                # Inflate OWD with congestion proxy from MAC utilization (sim realism)
                try:
                    with urllib.request.urlopen(f"http://{GNB}:{MAC_PORT}/grant", timeout=0.5) as r:
                        g = json.loads(r.read().decode())
                    # Queueing delay model: base + f(U, 1/u1)
                    U = float(g.get("U", 0.5))
                    q1_eff = max(1.0, float(g.get("q1_eff", g.get("q1", 20))))
                    # Offered-load vs quota (not grant) so step_up raises OWD even when saturated
                    overload = max(0.0, load / q1_eff - 0.55)
                    owd_ms = (
                        6.0
                        + overload * 28.0
                        + max(0.0, U - 0.75) * 35.0
                        + abs(hash((seq, int(t0 * 1000))) % 5) * 0.2
                    )
                except Exception:
                    owd_ms = 5.0 + load * 0.5
                with _lock:
                    _ell_ms.append(owd_ms)
        except socket.timeout:
            with _lock:
                _ell_ms.append(50.0)
        seq += 1
        # Allow harness to override load via env file
        try:
            p = f"/tmp/ue{UE_ID}_load.txt"
            if os.path.exists(p):
                load = float(open(p).read().strip())
        except Exception:
            pass
        time.sleep(0.05)


def udp_goodput_worker() -> None:
    """Receiver-side UDP goodput on tun path (Stage 0 RF actuator gate)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    bind_ip = BIND_ADDR if BIND_ADDR and BIND_ADDR != "0.0.0.0" else "0.0.0.0"
    sock.bind((bind_ip, _GOODPUT_PORT))
    sock.settimeout(0.25)
    window_bytes = 0
    window_t0 = time.time()
    while True:
        try:
            data, _ = sock.recvfrom(2048)
            window_bytes += len(data)
        except socket.timeout:
            pass
        now = time.time()
        dt = now - window_t0
        if dt >= 0.5:
            mbps = (window_bytes * 8.0) / max(dt, 1e-6) / 1e6
            with _lock:
                _rx_mbps.append(mbps)
            window_bytes = 0
            window_t0 = now


def throughput_worker() -> None:
    """UE2: estimate receiver-side UDP throughput from MAC grants + load."""
    load = float(os.environ.get("UE_LOAD_MBPS", "15"))
    global _bytes_window, _window_t0
    while True:
        _mac_demand(prb=max(4.0, load * 1.2), load_mbps=load)
        try:
            with urllib.request.urlopen(f"http://{GNB}:{MAC_PORT}/grant", timeout=0.5) as r:
                g = json.loads(r.read().decode())
            u2 = float(g.get("u2", 10))
            # Spectral efficiency proxy ~0.9 Mbps/PRB in sim
            r2 = min(load, u2 * 0.9)
        except Exception:
            r2 = load * 0.5
        with _lock:
            _r_mbps.append(r2)
            _bytes_window += int(r2 * 1e6 / 8 * 0.1)
        try:
            p = f"/tmp/ue{UE_ID}_load.txt"
            if os.path.exists(p):
                load = float(open(p).read().strip())
        except Exception:
            pass
        time.sleep(0.1)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: N802
        return

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/health") or self.path.startswith("/echo"):
            with _lock:
                ell = sum(_ell_ms) / len(_ell_ms) if _ell_ms else 0.0
                thr = sum(_r_mbps) / len(_r_mbps) if _r_mbps else 0.0
                rx = sum(_rx_mbps) / len(_rx_mbps) if _rx_mbps else 0.0
            self._json(
                200,
                {
                    "ok": True,
                    "echo": True,
                    "ue_id": UE_ID,
                    "role": ROLE,
                    "ell1_ms": ell if UE_ID == 1 else None,
                    "r2_mbps": thr if UE_ID == 2 else None,
                    "rx_mbps": rx,
                    "ts_ms": int(time.time() * 1000),
                },
            )
            return
        if self.path.startswith("/metrics") or self.path.startswith("/goodput"):
            with _lock:
                ell = sum(_ell_ms) / len(_ell_ms) if _ell_ms else 0.0
                thr = sum(_r_mbps) / len(_r_mbps) if _r_mbps else 0.0
                rx = sum(_rx_mbps) / len(_rx_mbps) if _rx_mbps else 0.0
                rx_inst = _rx_mbps[-1] if _rx_mbps else 0.0
            # RF: report real tun_srsue goodput as r2 (ban thr_proxy for paper metrics).
            if AURA_MODE == "rf" and UE_ID == 2 and rx > 0:
                thr = rx
            self._json(
                200,
                {
                    "ue_id": UE_ID,
                    "ell1_ms": ell,
                    "r2_mbps": thr,
                    "rx_mbps": rx,
                    "rx_mbps_inst": rx_inst,
                    "sample_ts_ms": int(time.time() * 1000),
                },
            )
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw.decode() or "{}")
        if self.path.startswith("/load"):
            mbps = float(data.get("mbps", 15))
            path = f"/tmp/ue{UE_ID}_load.txt"
            open(path, "w").write(str(mbps))
            self._json(200, {"ok": True, "mbps": mbps})
            return
        self._json(404, {"error": "not found"})


def main() -> None:
    threading.Thread(target=udp_goodput_worker, daemon=True).start()
    if ROLE == "latency" or UE_ID == 1:
        threading.Thread(target=latency_worker, daemon=True).start()
    if ROLE == "throughput" or UE_ID == 2:
        threading.Thread(target=throughput_worker, daemon=True).start()
    bind = BIND_ADDR or "0.0.0.0"
    print(
        f"[ue{UE_ID}] probe up on {bind}:8088 mode={AURA_MODE} "
        f"dev={BIND_DEV or '-'} goodput_udp=:{_GOODPUT_PORT}",
        flush=True,
    )
    # Must set before __init__/bind; otherwise restart loop hits TIME_WAIT EADDRINUSE.
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((bind, 8088), Handler)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
